"""End-to-end ingestion with a mocked API, local doc store and local blob store."""

from __future__ import annotations

import json

import pytest
import requests

from config.settings import load_settings
from o2c_ext.docstore.local_json import LocalJsonDocStore
from o2c_ext.ingestion import fx_ingest
from o2c_ext.ingestion.ecb_api import (
    EcbClient,
    EcbEmptyResultError,
    EcbMissingDataError,
    EcbNetworkError,
    EcbResponseError,
    parse_exr_response,
    request_key,
)
from o2c_ext.ingestion.fx_compare import compare_rates, load_csv_rates
from o2c_ext.ingestion.fx_ingest import MANIFEST_COLLECTION, ingest_fx_rates
from o2c_ext.storage.local_fs import LocalFsBlobStore
from tests.unit.ecb_helpers import (
    CONN, FakeResponse, FakeSession, make_payload, ok, sample_payload,
)

CCYS, S, E = ["USD", "GBP"], "2024-01-02", "2024-01-05"
COLL = "ecb_fx_api"


@pytest.fixture(autouse=True)
def no_live_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("A test tried to use the real network")
    monkeypatch.setattr(requests.Session, "request", boom)


@pytest.fixture
def env(sandbox):
    ds = LocalJsonDocStore(sandbox / "docs")
    blob = LocalFsBlobStore(sandbox / "blob", "o2c-raw")
    blob.ensure_container()
    return ds, blob, sandbox / "manifest" / "m.jsonl"


def run(env, session, **kw):
    ds, blob, manifest = env
    client = EcbClient(session=session, sleep=lambda s: None)
    return ingest_fx_rates(client, ds, CCYS, S, E, kw.pop("blob", blob), collection=COLL,
                           manifest_path=manifest, **kw)


def manifest_lines(env):
    p = env[2]
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


# ------------------------------------------------------------------- happy path
def test_first_ingestion_stores_original_json_blob_and_manifest(env):
    ds, blob, _ = env
    entry = run(env, FakeSession(ok(sample_payload())))
    assert entry["status"] == "stored" and entry["observations"] == 8

    doc = ds.get(COLL, entry["doc_id"])
    assert doc["response"] == sample_payload()                      # original JSON, untouched
    assert doc["request_key"] == request_key(CCYS, S, E)
    assert doc["request"]["url"].endswith("/EXR/D.GBP+USD.EUR.SP00.A")
    assert doc["http_status"] == 200 and doc["summary"]["observations"] == 8

    raw = blob.read_bytes(doc["raw_blob"])
    import hashlib
    assert hashlib.sha256(raw).hexdigest() == doc["payload_sha256"]
    assert json.loads(raw) == sample_payload()

    m = ds.find(MANIFEST_COLLECTION)
    assert len(m) == 1 and m[0]["status"] == "stored"
    assert [l["status"] for l in manifest_lines(env)] == ["stored"]


def test_stored_response_reparses_to_same_rows(env):
    ds, _, _ = env
    entry = run(env, FakeSession(ok(sample_payload())))
    stored = ds.get(COLL, entry["doc_id"])["response"]
    assert parse_exr_response(stored, CCYS, S, E).observations == 8


def test_works_without_blob_store(env):
    entry = run(env, FakeSession(ok(sample_payload())), blob=None)
    assert entry["status"] == "stored" and entry["blob_name"] is None
    assert "raw_blob" not in env[0].get(COLL, entry["doc_id"])


# ------------------------------------------------------------------- duplicate ingestion
def test_duplicate_ingestion_is_skipped_and_logged(env):
    ds, blob, _ = env
    sess = FakeSession(ok(sample_payload()))
    first = run(env, sess)
    second = run(env, sess)
    assert second["status"] == "duplicate_skipped" and second["doc_id"] == first["doc_id"]
    assert ds.count(COLL) == 1
    assert len(blob.list("ecb_api/")) == 1
    assert [l["status"] for l in manifest_lines(env)] == ["stored", "duplicate_skipped"]
    assert ds.count(MANIFEST_COLLECTION) == 2


def test_duplicate_does_not_alter_stored_document(env):
    ds, _, _ = env
    first = run(env, FakeSession(ok(sample_payload())))
    before = ds.get(COLL, first["doc_id"])
    run(env, FakeSession(ok(sample_payload())))
    assert ds.get(COLL, first["doc_id"]) == before


def test_same_rates_with_different_response_header_is_still_a_duplicate(env):
    ds, _, _ = env
    first = run(env, FakeSession(ok(sample_payload())))
    again = sample_payload()
    again["header"]["id"] = "a-different-response-id"
    again["header"]["prepared"] = "2030-01-01T00:00:00.000+00:00"
    again["dataSets"][0]["validFrom"] = "2030-01-01T00:00:00.000+00:00"
    second = run(env, FakeSession(ok(again)))
    assert second["status"] == "duplicate_skipped" and second["doc_id"] == first["doc_id"]
    assert second["payload_sha256"] != first["payload_sha256"]       # raw bytes did differ
    assert second["content_sha256"] == first["content_sha256"]
    assert ds.count(COLL) == 1
    lines = manifest_lines(env)
    assert lines[0]["payload_sha256"] != lines[1]["payload_sha256"]  # both attempts traceable


def test_changed_response_is_stored_as_new_version_not_overwritten(env):
    ds, blob, _ = env
    first = run(env, FakeSession(ok(sample_payload())))
    revised = sample_payload()
    revised["dataSets"][0]["series"]["0:1:0:0:0"]["observations"]["0"] = [1.0999]
    second = run(env, FakeSession(ok(revised)))
    assert second["status"] == "new_version"
    assert second["doc_id"] != first["doc_id"]
    assert second["earlier_versions"] == [first["doc_id"]]
    assert ds.count(COLL) == 2 and len(blob.list("ecb_api/")) == 2
    assert ds.get(COLL, first["doc_id"])["response"] == sample_payload()     # original intact


def test_different_request_is_not_a_duplicate(env):
    ds, blob, manifest = env
    run(env, FakeSession(ok(sample_payload())))
    client = EcbClient(session=FakeSession(ok(sample_payload())), sleep=lambda s: None)
    e2 = ingest_fx_rates(client, ds, ["GBP", "USD"], S, "2024-01-06", blob, collection=COLL,
                         manifest_path=manifest)
    assert e2["status"] == "stored" and ds.count(COLL) == 2


# ------------------------------------------------------------------- failures: nothing stored
@pytest.mark.parametrize(
    "script,exc",
    [
        (CONN, EcbNetworkError),
        (FakeResponse(503), EcbNetworkError),
        (FakeResponse(404, b"none"), EcbEmptyResultError),
        (FakeResponse(500 - 100, b"x"), EcbResponseError),
        (FakeResponse(200, b"{broken"), EcbResponseError),
        (FakeResponse(200, b""), EcbEmptyResultError),
        (ok({"dataSets": []}), EcbResponseError),
        (ok(make_payload({"USD": {}})), EcbEmptyResultError),
        (ok(make_payload({"USD": {S: 1.1, E: 1.2}})), EcbMissingDataError),   # GBP missing
    ],
)
def test_failures_raise_store_nothing_and_are_recorded(env, script, exc):
    ds, blob, _ = env
    with pytest.raises(exc):
        run(env, FakeSession(script))
    assert ds.count(COLL) == 0
    assert blob.list() == []
    lines = manifest_lines(env)
    assert len(lines) == 1 and lines[0]["status"] == "failed"
    assert lines[0]["error_type"] == exc.__name__
    assert ds.count(MANIFEST_COLLECTION) == 1


def test_partial_data_stored_only_when_allowed(env):
    ds, _, _ = env
    partial = make_payload({"USD": {S: 1.1, E: 1.2}})
    with pytest.raises(EcbMissingDataError):
        run(env, FakeSession(ok(partial)))
    assert ds.count(COLL) == 0
    entry = run(env, FakeSession(ok(partial)), allow_partial=True)
    assert entry["status"] == "stored" and entry["missing_currencies"] == ["GBP"]


def test_invalid_observations_are_reported_in_manifest(env):
    pl = make_payload({"USD": {S: 1.1, "2024-01-03": None, E: 1.2},
                       "GBP": {S: 0.8, E: 0.9}})
    entry = run(env, FakeSession(ok(pl)))
    assert entry["invalid_observations"] == 1 and entry["observations"] == 4


def test_invalid_request_raises_before_any_io(env):
    ds, blob, manifest = env
    sess = FakeSession(ok(sample_payload()))
    with pytest.raises(ValueError):
        ingest_fx_rates(EcbClient(session=sess), ds, ["EUR"], S, E, blob, collection=COLL,
                        manifest_path=manifest)
    assert sess.calls == [] and ds.count(MANIFEST_COLLECTION) == 0


def test_error_messages_in_manifest_are_bounded(env):
    long_body = b"x" * 10
    with pytest.raises(EcbResponseError):
        run(env, FakeSession(FakeResponse(400, long_body)))
    assert len(manifest_lines(env)[0]["error_message"]) <= 300


# ------------------------------------------------------------------- defaults and safety
def test_csv_remains_the_default_fx_source():
    assert load_settings().fx_source == "csv"


def test_default_currencies_and_range():
    assert fx_ingest.default_currencies() == ["AUD", "GBP", "INR", "KRW", "MXN", "MYR", "NOK", "USD"]
    assert fx_ingest.default_range() == ("2021-11-17", "2024-12-31")


def test_default_manifest_path_is_inside_extension():
    from config.settings import is_inside_extension
    assert is_inside_extension(fx_ingest.default_manifest_path())


# ------------------------------------------------------------------- comparison helper
def test_compare_with_csv_reports_matches_and_differences(sandbox):
    csv_path = sandbox / "fx.csv"
    csv_path.write_text(
        "Date,USD,GBP,JPY,\n"
        "2024-01-05,1.0921,0.8621,160.0,\n"
        "2024-01-04,1.0953,0.86278,N/A,\n"
        "2024-01-03,1.0900,0.8647,159.0,\n"       # USD differs from the API (1.0919)
        "2023-12-29,1.1050,0.8665,157.0,\n",      # outside the compared window
        encoding="utf-8",
    )
    before = csv_path.read_bytes()
    api = parse_exr_response(sample_payload(), CCYS, S, E).rows
    csv_rates = load_csv_rates(csv_path, CCYS, S, E)
    rep = compare_rates(api, csv_rates)
    assert csv_path.read_bytes() == before
    assert rep["csv_rows"] == 6 and rep["api_rows"] == 8 and rep["compared"] == 6
    assert rep["exact_matches"] == 5
    assert rep["mismatches"] == [(("2024-01-03", "USD"), 1.0919, 1.09)]
    assert rep["only_in_csv"] == []
    assert sorted(rep["only_in_api"]) == [("2024-01-02", "GBP"), ("2024-01-02", "USD")]
