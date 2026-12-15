"""Bronze loader tests on small synthetic sources (no real data, no network)."""

from __future__ import annotations

import hashlib
import json

import duckdb
import pytest

from o2c_ext.bronze import loader as bl
from o2c_ext.bronze.loader import (
    BatchIntegrityError,
    BronzeError,
    BronzeLoader,
    EmptySourceError,
    SourceFileError,
    SourceFormatError,
    connect,
)
from o2c_ext.docstore.local_json import LocalJsonDocStore
from o2c_ext.ingestion.ecb_api import EcbClient
from o2c_ext.ingestion.fx_ingest import ingest_fx_rates
from tests.unit.bronze_helpers import EV_ROWS, FX_TEXT, case_row, write_cases, write_events
from tests.unit.ecb_helpers import FakeSession, make_payload, ok, sample_payload


@pytest.fixture
def con(sandbox):
    c = connect(sandbox / "lake" / "t.duckdb")
    yield c
    c.close()


@pytest.fixture
def ds(sandbox):
    return LocalJsonDocStore(sandbox / "docs")


@pytest.fixture
def loader(con, ds):
    return BronzeLoader(con, ds)


def q1(con, sql, *p):
    return con.execute(sql, list(p)).fetchall()


def manifest(con):
    return q1(con, "SELECT source_name, status, source_rows, loaded_rows, error_type FROM bronze.batch_manifest ORDER BY started_at, batch_id")


# ------------------------------------------------------------------ success
def test_events_loaded_with_lineage_and_manifest(loader, con, ds, sandbox):
    f = write_events(sandbox / "events.csv", EV_ROWS)
    r = loader.load_csv_source("events", f)
    assert (r.status, r.source_rows, r.loaded_rows) == ("loaded", 3, 3)
    rows = q1(con, 'SELECT sales_order_id, activity, "timestamp", automation, created_by, _batch_id, _source_file, _row_number FROM bronze.events ORDER BY _row_number')
    assert rows[0][:5] == ("100", "Create Sales Order", "2024-01-01 08:00:00.000", "Manual", "User 1")
    assert [x[7] for x in rows] == [1, 2, 3]
    assert {x[5] for x in rows} == {r.batch_id}
    assert all(x[6].endswith("events.csv") for x in rows)
    loaded_at = q1(con, "SELECT DISTINCT _loaded_at FROM bronze.events")
    assert len(loaded_at) == 1 and loaded_at[0][0] is not None
    m = q1(con, "SELECT source_sha256, source_size_bytes, status FROM bronze.batch_manifest WHERE batch_id=?", r.batch_id)[0]
    assert m == (hashlib.sha256(f.read_bytes()).hexdigest(), f.stat().st_size, "loaded")
    mirror = ds.get("bronze_manifest", r.batch_id)
    assert mirror["loaded_rows"] == 3 and mirror["source_rows"] == 3 and mirror["status"] == "loaded"


def test_batch_id_carries_source_hash_prefix(loader, sandbox):
    f = write_events(sandbox / "events.csv", EV_ROWS)
    r = loader.load_csv_source("events", f)
    assert r.batch_id.startswith("events-") and hashlib.sha256(f.read_bytes()).hexdigest()[:8] in r.batch_id


def test_cases_loaded(loader, con, sandbox):
    f = write_cases(sandbox / "cases.csv", [case_row("100"), case_row("200", "55")])
    r = loader.load_csv_source("cases", f)
    assert r.loaded_rows == 2
    assert q1(con, "SELECT so_value, so_rownumber, kpi_paid_on_time FROM bronze.cases ORDER BY _row_number")[1] == ("55", "1", "Yes")


def test_values_are_kept_verbatim(loader, con, sandbox):
    f = sandbox / "events.csv"
    f.write_text(
        '"Sales Order ID";"Activity";"Timestamp";"Automation";"CreatedBy"\n'
        '"  7 ";"Zürich; “x”";"2024-01-01 00:00:00.000";;""\n'
        '"8";"say ""hi""";"not-a-date";"";\n', encoding="utf-8-sig")        # BOM + odd values
    loader.load_csv_source("events", f)
    rows = q1(con, "SELECT sales_order_id, activity, \"timestamp\", automation, created_by FROM bronze.events ORDER BY _row_number")
    assert rows[0] == ("  7 ", "Zürich; “x”", "2024-01-01 00:00:00.000", "", "")      # spaces kept, '' not NULL
    assert rows[1] == ("8", 'say "hi"', "not-a-date", "", "")                      # no cleaning of bad values
    assert q1(con, "SELECT count(*) FROM bronze.events WHERE automation IS NULL OR created_by IS NULL")[0][0] == 0


def test_source_file_is_never_modified(loader, sandbox):
    f = write_events(sandbox / "events.csv", EV_ROWS)
    before = (f.read_bytes(), f.stat().st_mtime_ns)
    loader.load_csv_source("events", f)
    assert (f.read_bytes(), f.stat().st_mtime_ns) == before


def test_row_order_matches_file_order(loader, con, sandbox):
    rows = [(str(i), "A", "t", "", "") for i in range(1, 501)]
    loader.load_csv_source("events", write_events(sandbox / "e.csv", rows))
    ids = [x[0] for x in q1(con, "SELECT sales_order_id FROM bronze.events ORDER BY _row_number")]
    assert ids == [str(i) for i in range(1, 501)]


# ------------------------------------------------------------------ duplicates, versions
def test_identical_source_is_skipped_as_duplicate(loader, con, sandbox):
    f = write_events(sandbox / "events.csv", EV_ROWS)
    first = loader.load_csv_source("events", f)
    second = loader.load_csv_source("events", f)
    assert second.status == "duplicate_skipped" and second.duplicate_of == first.batch_id
    assert q1(con, "SELECT count(*) FROM bronze.events")[0][0] == 3
    assert [m[1] for m in manifest(con)] == ["loaded", "duplicate_skipped"]


def test_same_content_in_another_file_is_still_a_duplicate(loader, con, sandbox):
    loader.load_csv_source("events", write_events(sandbox / "a.csv", EV_ROWS))
    r = loader.load_csv_source("events", write_events(sandbox / "b.csv", EV_ROWS))
    assert r.status == "duplicate_skipped"
    assert q1(con, "SELECT count(*) FROM bronze.events")[0][0] == 3


def test_changed_source_becomes_new_batch_and_old_rows_stay(loader, con, sandbox):
    f = write_events(sandbox / "events.csv", EV_ROWS)
    first = loader.load_csv_source("events", f)
    write_events(f, EV_ROWS + [("300", "Create Sales Order", "t", "", "")])
    second = loader.load_csv_source("events", f)
    assert second.status == "loaded" and second.supersedes_batch_id == first.batch_id
    assert q1(con, "SELECT _batch_id, count(*) FROM bronze.events GROUP BY 1 ORDER BY 2") == [
        (first.batch_id, 3), (second.batch_id, 4)]


def test_same_content_for_different_sources_is_not_a_duplicate(loader, con, sandbox):
    # events and cases are tracked per source_name
    loader.load_csv_source("events", write_events(sandbox / "e.csv", EV_ROWS))
    r = loader.load_csv_source("cases", write_cases(sandbox / "c.csv", [case_row("100")]))
    assert r.status == "loaded"


# ------------------------------------------------------------------ failures
def test_missing_file(loader, con, sandbox):
    with pytest.raises(SourceFileError):
        loader.load_csv_source("events", sandbox / "nope.csv")
    assert manifest(con) == [("events", "failed", None, 0, "SourceFileError")]
    assert q1(con, "SELECT count(*) FROM bronze.events")[0][0] == 0


def test_directory_instead_of_file(loader, sandbox):
    (sandbox / "adir.csv").mkdir()
    with pytest.raises(SourceFileError):
        loader.load_csv_source("events", sandbox / "adir.csv")


def test_empty_zero_byte_file_and_header_only(loader, con, sandbox):
    (sandbox / "zero.csv").write_bytes(b"")
    with pytest.raises(EmptySourceError):
        loader.load_csv_source("events", sandbox / "zero.csv")
    with pytest.raises(EmptySourceError):
        loader.load_csv_source("events", write_events(sandbox / "h.csv", []))
    assert q1(con, "SELECT count(*) FROM bronze.events")[0][0] == 0
    assert [m[1] for m in manifest(con)] == ["failed", "failed"]


@pytest.mark.parametrize("header", [
    ("Sales Order ID", "Activity", "Timestamp", "Automation"),                       # column missing
    ("Sales Order ID", "Activity", "Timestamp", "Automation", "CreatedBy", "Extra"),  # extra
    ("Activity", "Sales Order ID", "Timestamp", "Automation", "CreatedBy"),           # reordered
    ("sales order id", "Activity", "Timestamp", "Automation", "CreatedBy"),           # renamed
])
def test_wrong_header_rejected(loader, con, sandbox, header):
    f = write_events(sandbox / "e.csv", [], header=header)
    f.write_text(f.read_text() + ";".join(['"x"'] * len(header)) + "\n")
    with pytest.raises(SourceFormatError):
        loader.load_csv_source("events", f)
    assert q1(con, "SELECT count(*) FROM bronze.events")[0][0] == 0


def test_wrong_delimiter_rejected(loader, sandbox):
    f = sandbox / "e.csv"
    f.write_text('"Sales Order ID","Activity","Timestamp","Automation","CreatedBy"\n"1","a","t","m","u"\n')
    with pytest.raises(SourceFormatError):
        loader.load_csv_source("events", f)


def test_ragged_row_rejected_and_nothing_loaded(loader, con, sandbox):
    f = write_events(sandbox / "e.csv", EV_ROWS)
    f.write_text(f.read_text() + '"400";"only two"\n')
    with pytest.raises(SourceFormatError) as ei:
        loader.load_csv_source("events", f)
    assert "line 5" in str(ei.value)
    assert q1(con, "SELECT count(*) FROM bronze.events")[0][0] == 0


def test_blank_line_rejected(loader, sandbox):
    f = write_events(sandbox / "e.csv", EV_ROWS)
    f.write_text(f.read_text() + "\n")
    with pytest.raises(SourceFormatError):
        loader.load_csv_source("events", f)


def test_bad_quoting_and_bad_encoding_rejected(loader, sandbox):
    f = sandbox / "q.csv"
    f.write_text('"Sales Order ID";"Activity";"Timestamp";"Automation";"CreatedBy"\n"1";"a"b";"t";"m";"u"\n')
    with pytest.raises(SourceFormatError):
        loader.load_csv_source("events", f)
    g = sandbox / "enc.csv"
    g.write_bytes(b'"Sales Order ID";"Activity";"Timestamp";"Automation";"CreatedBy"\n"1";"\xff\xfe";"t";"m";"u"\n')
    with pytest.raises(SourceFormatError):
        loader.load_csv_source("events", g)


def test_count_mismatch_rolls_back_the_whole_batch(loader, con, sandbox, monkeypatch):
    f = write_events(sandbox / "e.csv", EV_ROWS)
    monkeypatch.setattr(BronzeLoader, "_count", lambda self, t, b: 999)
    with pytest.raises(BatchIntegrityError):
        loader.load_csv_source("events", f)
    monkeypatch.undo()
    assert q1(con, "SELECT count(*) FROM bronze.events")[0][0] == 0       # rows rolled back
    assert manifest(con) == [("events", "failed", 3, 0, "BatchIntegrityError")]
    # the same file loads fine afterwards (a failed batch does not block it)
    assert loader.load_csv_source("events", f).status == "loaded"


def test_failure_does_not_touch_earlier_batches(loader, con, sandbox):
    loader.load_csv_source("events", write_events(sandbox / "ok.csv", EV_ROWS))
    with pytest.raises(BronzeError):
        loader.load_csv_source("events", sandbox / "missing.csv")
    assert q1(con, "SELECT count(*) FROM bronze.events")[0][0] == 3


def test_failed_attempts_are_mirrored_to_docstore(loader, ds, sandbox):
    with pytest.raises(SourceFileError):
        loader.load_csv_source("cases", sandbox / "missing.csv")
    docs = ds.find("bronze_manifest")
    assert len(docs) == 1 and docs[0]["status"] == "failed" and docs[0]["error_type"] == "SourceFileError"


def test_error_message_is_bounded(loader, con, sandbox):
    with pytest.raises(SourceFileError):
        loader.load_csv_source("events", sandbox / ("x" * 400 + ".csv"))
    assert len(q1(con, "SELECT error_message FROM bronze.batch_manifest")[0][0]) <= 300


# ------------------------------------------------------------------ fx csv
def test_fx_csv_long_form_keeps_every_cell(loader, con, sandbox):
    f = sandbox / "fx.csv"
    f.write_text("Date,USD,JPY,BGN,\n2024-01-03,1.09,160.5,N/A,\n2024-01-02,1.10,,1.95,\n", encoding="utf-8")
    r = loader.load_fx_csv(f)
    assert (r.source_rows, r.loaded_rows) == (6, 6)                          # 2 dates x 3 currencies
    cells = {(d, c): v for d, c, v in q1(con, "SELECT rate_date, currency, raw_value FROM bronze.fx_csv")}
    assert cells[("2024-01-03", "BGN")] == "N/A"                             # kept, not dropped
    assert cells[("2024-01-02", "JPY")] == ""                                # blank kept as ''
    assert cells[("2024-01-02", "USD")] == "1.10"                            # text exactly as in file
    assert q1(con, "SELECT count(*) FROM bronze.fx_csv WHERE try_cast(raw_value AS DOUBLE) > 0")[0][0] == 4
    assert sorted({x[0] for x in q1(con, "SELECT _row_number FROM bronze.fx_csv")}) == [1, 2]
    assert q1(con, "SELECT notes FROM bronze.batch_manifest")[0][0].startswith("2 dates x 3 currencies")


def test_fx_csv_duplicate_skipped(loader, con, sandbox):
    f = sandbox / "fx.csv"
    f.write_text(FX_TEXT)
    loader.load_fx_csv(f)
    assert loader.load_fx_csv(f).status == "duplicate_skipped"
    assert q1(con, "SELECT count(*) FROM bronze.fx_csv")[0][0] == 8


@pytest.mark.parametrize("text", [
    "Day,USD,\n2024-01-02,1.1,\n",                  # first column not Date
    "Date,usd,\n2024-01-02,1.1,\n",                 # invalid currency code
    "Date,USD,USD,\n2024-01-02,1.1,1.1,\n",         # duplicate currency
    "Date,\n2024-01-02,\n",                         # no currencies
    "Date,USD,GBP,\n2024-01-02,1.1,\n",             # ragged row
    "Date,USD,\n",                                  # header only
])
def test_fx_csv_malformed_rejected(loader, con, sandbox, text):
    f = sandbox / "fx.csv"
    f.write_text(text)
    with pytest.raises(BronzeError):
        loader.load_fx_csv(f)
    assert q1(con, "SELECT count(*) FROM bronze.fx_csv")[0][0] == 0
    assert manifest(con)[-1][1] == "failed"


# ------------------------------------------------------------------ fx api (documents from Stage 2)
def ingest(ds, payload, when="2024-06-01T00:00:00+00:00", ccys=("USD", "GBP"), s="2024-01-02", e="2024-01-05"):
    from datetime import datetime
    client = EcbClient(session=FakeSession(ok(payload)), sleep=lambda x: None,
                       now=lambda: datetime.fromisoformat(when))
    return ingest_fx_rates(client, ds, list(ccys), s, e, None, collection="ecb_fx_api", allow_partial=True)


def test_fx_api_loaded_from_docstore(loader, con, ds):
    ing = ingest(ds, sample_payload())
    [r] = loader.load_fx_api()
    assert (r.status, r.source_rows, r.loaded_rows) == ("loaded", 8, 8)
    rows = {(d, c): (raw, v) for d, c, raw, v in q1(con, "SELECT rate_date, currency, raw_value, units_per_eur FROM bronze.fx_api")}
    assert rows[("2024-01-02", "USD")] == ("1.0956", 1.0956)
    assert rows[("2024-01-02", "GBP")] == ("0.86645", 0.86645)
    meta = q1(con, "SELECT DISTINCT _doc_id, _request_key, _source_file FROM bronze.fx_api")
    assert meta == [(ing["doc_id"], ing["request_key"], f"docstore:ecb_fx_api/{ing['doc_id']}")]
    assert q1(con, "SELECT min(_row_number), max(_row_number) FROM bronze.fx_api") == [(1, 8)]


def test_fx_api_invalid_observations_are_kept_raw(loader, con, ds):
    pl = make_payload({"USD": {"2024-01-02": 1.1, "2024-01-03": None, "2024-01-05": 1.2},
                       "GBP": {"2024-01-02": 0.8, "2024-01-05": 0.9}})
    ingest(ds, pl)
    [r] = loader.load_fx_api()
    assert r.loaded_rows == 5
    assert q1(con, "SELECT raw_value, units_per_eur FROM bronze.fx_api WHERE rate_date='2024-01-03'") == [("null", None)]


def test_fx_api_second_load_is_duplicate(loader, con, ds):
    ingest(ds, sample_payload())
    loader.load_fx_api()
    [r] = loader.load_fx_api()
    assert r.status == "duplicate_skipped"
    assert q1(con, "SELECT count(*) FROM bronze.fx_api")[0][0] == 8


def test_fx_api_loads_latest_version_per_request(loader, con, ds):
    old = ingest(ds, sample_payload(), when="2024-06-01T00:00:00+00:00")
    revised = sample_payload()
    revised["dataSets"][0]["series"]["0:1:0:0:0"]["observations"]["0"] = [1.5]
    new = ingest(ds, revised, when="2024-07-01T00:00:00+00:00")
    assert new["status"] == "new_version"
    [r] = loader.load_fx_api()
    assert q1(con, "SELECT DISTINCT _doc_id FROM bronze.fx_api") == [(new["doc_id"],)]
    assert q1(con, "SELECT units_per_eur FROM bronze.fx_api WHERE rate_date='2024-01-02' AND currency='USD'") == [(1.5,)]


def test_fx_api_empty_collection(loader, con):
    with pytest.raises(SourceFileError):
        loader.load_fx_api()


def test_fx_api_requires_docstore(con):
    with pytest.raises(BronzeError):
        BronzeLoader(con).load_fx_api()


def test_fx_api_malformed_document(loader, con, ds):
    ds.insert_one("ecb_fx_api", {"_id": "bad1", "request_key": "k", "fetched_at": "x",
                                 "request": {"currencies": ["USD"], "start": "2024-01-02", "end": "2024-01-05"},
                                 "response": {"nope": 1}})
    with pytest.raises(SourceFormatError):
        loader.load_fx_api()
    assert q1(con, "SELECT count(*) FROM bronze.fx_api")[0][0] == 0
    assert manifest(con)[-1][1] == "failed"


# ------------------------------------------------------------------ connection / schema
def test_connect_rejects_paths_outside_extension_data_dirs(tmp_path):
    from config.settings import PROJECT_ROOT
    for bad in (tmp_path / "x.duckdb", PROJECT_ROOT / "data" / "clean" / "x.duckdb",
                PROJECT_ROOT / "extension" / "config" / "x.duckdb"):
        with pytest.raises(BronzeError):
            connect(bad)
        assert not bad.exists()


def test_connect_is_idempotent_and_keeps_data(sandbox):
    p = sandbox / "lake" / "x.duckdb"
    c1 = connect(p)
    BronzeLoader(c1).load_csv_source("events", write_events(sandbox / "e.csv", EV_ROWS))
    c1.close()
    c2 = connect(p)
    assert c2.execute("SELECT count(*) FROM bronze.events").fetchone()[0] == 3
    c2.close()


def test_tables_and_lineage_columns_exist(con):
    cols = {(t, c) for t, c in q1(con, "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema='bronze'")}
    for t in ("events", "cases", "fx_csv", "fx_api"):
        for c in ("_batch_id", "_source_file", "_row_number", "_loaded_at"):
            assert (t, c) in cols
    assert ("cases", "so_rownumber") in cols and ("events", "timestamp") in cols
