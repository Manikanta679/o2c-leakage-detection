"""ECB-to-Atlas demonstration tests: fake ECB client and fake MongoDB only. No ECB call, no Atlas."""

from __future__ import annotations

import hashlib
import json
import socket
from datetime import datetime, timezone

import pytest
from pymongo.errors import ServerSelectionTimeoutError

from config.settings import load_settings
from o2c_ext.docstore.mongo import MongoDocStore
from o2c_ext.ingestion import ecb_atlas_demo as demo
from o2c_ext.ingestion.ecb_api import EcbEmptyResultError, FetchResult
from tests.unit.ecb_helpers import make_payload
from tests.unit.fakes import FakeMongoDatabase

NOW = datetime(2026, 12, 15, 10, 30, 0, tzinfo=timezone.utc)      # end 2026-12-15, start 2026-12-08
SECRET = "mongodb+srv://someuser:S3cretPassw0rd@cluster0.example.mongodb.net/"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("a unit test tried to open a network connection")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr("pymongo.MongoClient", blocked)


class FakeClient:
    def __init__(self, payload=None, error=None):
        self.payload = payload or make_payload({"USD": {"2026-12-08": 1.05, "2026-12-09": 1.06, "2026-12-10": 1.07},
                                                "GBP": {"2026-12-08": 0.84, "2026-12-09": 0.85, "2026-12-10": 0.86}})
        self.error, self.calls = error, []

    def fetch_exr(self, currencies, start, end):
        self.calls.append((sorted(currencies), start, end))
        if self.error:
            raise self.error
        raw = json.dumps(self.payload).encode()
        return FetchResult("https://ecb.test/EXR/D.GBP+USD.EUR.SP00.A", {"startPeriod": start, "endPeriod": end},
                           200, "application/vnd.sdmx.data+json", raw, self.payload, "2026-12-15T10:30:00+00:00",
                           hashlib.sha256(raw).hexdigest())


def run(client=None, db=None, now=NOW):
    db = db or FakeMongoDatabase()
    lines = []
    ok = demo.run_demo(client or FakeClient(), MongoDocStore(database=db), now=lambda: now, out=lines.append)
    return ok, db, "\n".join(lines)


def test_stores_one_document_with_metadata_and_the_original_response():
    client = FakeClient()
    ok, db, text = run(client)
    assert ok and "[FAIL]" not in text and text.count("[PASS]") == 3
    assert client.calls == [(["GBP", "USD"], "2026-12-08", "2026-12-15")]       # small window, two currencies only
    docs = list(db[demo.COLLECTION].docs.values())
    assert len(docs) == 1
    d = docs[0]
    assert d["document_type"] == "ecb_exchange_rate_response" and d["source"] == "ECB data API" and d["dataflow"] == "EXR"
    assert d["stored_at"] == "2026-12-15T10:30:00Z" and d["fetched_at"] == "2026-12-15T10:30:00+00:00" and d["http_status"] == 200
    assert d["response"] == client.payload and d["summary"]["observations"] == 6
    assert d["_id"].startswith("ecbdemo-") and d["request"]["currencies"] == ["GBP", "USD"]


def test_only_the_demo_collection_is_written_and_nothing_is_deleted():
    db = FakeMongoDatabase()
    db["other"].docs["keep"] = {"_id": "keep", "x": 1}
    db[demo.COLLECTION].docs["old"] = {"_id": "old", "document_type": "earlier run"}
    deletes = []
    for c in (db["other"], db[demo.COLLECTION]):
        c.delete_one = lambda f, _d=deletes: _d.append(f)
    ok, _, _ = run(db=db)
    assert ok and deletes == []
    assert db["other"].docs == {"keep": {"_id": "keep", "x": 1}} and "old" in db[demo.COLLECTION].docs
    assert len(db[demo.COLLECTION].docs) == 2


def test_every_run_gets_a_unique_id_and_never_overwrites():
    db = FakeMongoDatabase()
    for _ in range(3):
        assert run(db=db)[0]                                                   # same second, same request
    docs = db[demo.COLLECTION].docs
    assert len(docs) == 3 and len({d["_id"] for d in docs.values()}) == 3
    assert all(d["content_sha256"] == next(iter(docs.values()))["content_sha256"] for d in docs.values())


def test_insert_only_never_replaces(monkeypatch):
    db = FakeMongoDatabase()
    coll = db[demo.COLLECTION]
    coll.replace_one = lambda *a, **k: pytest.fail("replace/upsert must not be used")
    assert run(db=db)[0]


def test_read_back_difference_is_reported():
    db = FakeMongoDatabase()
    store = MongoDocStore(database=db)
    real_get = store.get
    def tampered(c, i):
        d = real_get(c, i)
        d["response"]["dataSets"][0]["series"]["0:0:0:0:0"]["observations"]["0"] = [9.99]
        return d
    store.get = tampered
    lines = []
    assert demo.run_demo(FakeClient(), store, now=lambda: NOW, out=lines.append) is False
    text = "\n".join(lines)
    assert "[FAIL] stored document differs" in text and "[FAIL] stored response differs" in text and "checksum" in text


def test_ecb_failure_writes_nothing():
    db = FakeMongoDatabase()
    with pytest.raises(EcbEmptyResultError):
        demo.run_demo(FakeClient(error=EcbEmptyResultError("no data")), MongoDocStore(database=db), now=lambda: NOW, out=lambda *_: None)
    assert db[demo.COLLECTION].docs == {}


def test_invalid_ecb_payload_is_rejected_before_any_write():
    db = FakeMongoDatabase()
    with pytest.raises(Exception):
        demo.run_demo(FakeClient(payload={"dataSets": []}), MongoDocStore(database=db), now=lambda: NOW, out=lambda *_: None)
    assert db[demo.COLLECTION].docs == {}


def test_atlas_failure_is_a_docstore_error_without_details():
    from o2c_ext.docstore.base import DocStoreError
    db = FakeMongoDatabase()
    db.fail_with = ServerSelectionTimeoutError(SECRET)
    with pytest.raises(DocStoreError) as e:
        demo.run_demo(FakeClient(), MongoDocStore(database=db), now=lambda: NOW, out=lambda *_: None)
    assert "S3cretPassw0rd" not in str(e.value)


# ---------------------------------------------------------------- main(): wiring and secrecy
def patch_main(monkeypatch, uri=SECRET, client=None, db=None):
    monkeypatch.setattr(demo, "load_settings", lambda: load_settings("no_such.env"))
    if uri:
        monkeypatch.setenv("MONGODB_URI", uri)
    else:
        monkeypatch.delenv("MONGODB_URI", raising=False)
    monkeypatch.setenv("MONGODB_DATABASE", "o2c_db")
    built = {}
    def fake_store(uri, database_name, server_selection_timeout_ms):
        built.update(uri=uri, db=database_name)
        return MongoDocStore(database=db if db is not None else FakeMongoDatabase())
    monkeypatch.setattr(demo, "MongoDocStore", fake_store)
    monkeypatch.setattr(demo, "EcbClient", lambda base_url: client or FakeClient())
    return built


def test_main_passes_and_never_prints_the_uri(monkeypatch, capsys):
    built = patch_main(monkeypatch)
    monkeypatch.setattr(demo, "datetime", type("D", (datetime,), {"now": classmethod(lambda cls, tz=None: NOW)}))
    assert demo.main() == 0
    out = capsys.readouterr().out
    assert built == {"uri": SECRET, "db": "o2c_db"} and "DEMONSTRATION PASSED" in out and "o2c_db" in out and "hidden" in out
    for secret in ("S3cretPassw0rd", "someuser", "cluster0"):
        assert secret not in out


def test_main_without_uri_contacts_nothing(monkeypatch, capsys):
    patch_main(monkeypatch, uri=None)
    monkeypatch.setattr(demo, "MongoDocStore", lambda **k: pytest.fail("must not build a store"))
    monkeypatch.setattr(demo, "EcbClient", lambda **k: pytest.fail("must not call the ECB"))
    assert demo.main() == 1 and "not set" in capsys.readouterr().out


def test_main_reports_ecb_failure_and_atlas_failure(monkeypatch, capsys):
    patch_main(monkeypatch, client=FakeClient(error=EcbEmptyResultError("no data")))
    assert demo.main() == 1 and "Nothing was written to Atlas" in capsys.readouterr().out
    db = FakeMongoDatabase()
    db.fail_with = ServerSelectionTimeoutError(SECRET)
    patch_main(monkeypatch, db=db)
    assert demo.main() == 1
    out = capsys.readouterr().out
    assert "Network Access list" in out and "S3cretPassw0rd" not in out


def test_uses_the_agreed_collection_and_existing_components():
    assert demo.COLLECTION == "ecb_exchange_rates"
    from o2c_ext.ingestion.ecb_api import EcbClient, parse_exr_response
    assert demo.EcbClient is EcbClient and demo.parse_exr_response is parse_exr_response and demo.MongoDocStore is MongoDocStore
