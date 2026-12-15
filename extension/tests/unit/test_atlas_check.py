"""MongoDB Atlas connection-test tests: fakes/mocks only, no network, no real URI."""

from __future__ import annotations

import pytest
from pymongo.errors import OperationFailure, ServerSelectionTimeoutError

from config.settings import ConfigError, Settings, load_settings, validate_mongo_uri
from o2c_ext.docstore import atlas_check as ac
from o2c_ext.docstore.mongo import MongoDocStore
from tests.unit.fakes import FakeMongoDatabase

SECRET = "mongodb+srv://someuser:S3cretPassw0rd@cluster0.example.mongodb.net/?retryWrites=true"
NO_ENV = "no_such.env"


def run(store):
    lines = []
    return ac.run_check(store, out=lines.append), "\n".join(lines)


def test_passes_and_leaves_the_collection_as_it_was():
    db = FakeMongoDatabase()
    store = MongoDocStore(database=db)
    store.insert_one(ac.COLLECTION, {"_id": "keep-me", "x": 1})              # someone else's document
    ok, text = run(store)
    assert ok and text.count("[PASS]") == 4 and "[FAIL]" not in text
    assert list(db[ac.COLLECTION].docs) == ["keep-me"]                        # only the test document was removed


def test_only_one_small_document_is_written_and_deleted_by_id():
    db = FakeMongoDatabase()
    store = MongoDocStore(database=db)
    inserted, deleted = [], []
    coll = db[ac.COLLECTION]
    ins, dele = coll.insert_one, coll.delete_one
    coll.insert_one = lambda d: (inserted.append(d), ins(d))[1]
    coll.delete_one = lambda f: (deleted.append(f), dele(f))[1]
    assert run(store)[0]
    assert len(inserted) == 1 and inserted[0]["_id"].startswith("conn-test-") and len(str(inserted[0])) < 300
    assert deleted == [{"_id": inserted[0]["_id"]}]


def test_ping_failure_stops_before_writing_and_gives_a_hint():
    db = FakeMongoDatabase()
    db.fail_with = ServerSelectionTimeoutError("timed out: host details")
    ok, text = run(MongoDocStore(database=db))
    assert not ok and "[FAIL] 1." in text and "Network Access list" in text and "[SKIP] 4." in text and "2. Insert" not in text
    assert "host details" not in text                                         # only the error type is shown


def test_authentication_failure_hint_hides_details():
    db = FakeMongoDatabase()
    db.fail_with = OperationFailure("bad auth: Authentication failed for user someuser")
    ok, text = run(MongoDocStore(database=db))
    assert not ok and "password" in text and "someuser" not in text


def test_changed_document_fails_but_is_still_deleted():
    db = FakeMongoDatabase()
    store = MongoDocStore(database=db)
    real_get = store.get
    store.get = lambda c, i: {**real_get(c, i), "nonce": "tampered"}
    ok, text = run(store)
    assert not ok and "[FAIL] 3." in text and "differs" in text and "[PASS] 4." in text and db[ac.COLLECTION].docs == {}


def test_leftover_document_is_reported_with_its_id():
    db = FakeMongoDatabase()
    store = MongoDocStore(database=db)
    store._delete = lambda c, i: None                                         # delete silently does nothing
    ok, text = run(store)
    assert not ok and "[FAIL] 4." in text and "Delete it manually" in text and ac.COLLECTION + "/conn-test-" in text


def test_ping_wraps_driver_errors_without_details():
    from o2c_ext.docstore.base import DocStoreError
    db = FakeMongoDatabase()
    db.fail_with = ServerSelectionTimeoutError(SECRET)
    with pytest.raises(DocStoreError) as e:
        MongoDocStore(database=db).ping()
    assert "S3cretPassw0rd" not in str(e.value) and "ServerSelectionTimeoutError" in str(e.value)


# ---------------------------------------------------------------- settings and credentials
@pytest.mark.parametrize("bad", ["http://x", "cluster0.example.net", "mongodb+srv:/x", "mongodb://a b", ""])
def test_uri_scheme_validation_never_echoes_the_value(bad):
    with pytest.raises(ConfigError) as e:
        validate_mongo_uri(bad)
    assert bad not in str(e.value) or bad == ""


def test_valid_uris_pass():
    assert validate_mongo_uri(SECRET) == SECRET
    assert validate_mongo_uri("mongodb://localhost:27017") == "mongodb://localhost:27017"


def test_malformed_uri_for_atlas_backend_is_rejected_without_leaking(monkeypatch):
    monkeypatch.setenv("DOCSTORE_BACKEND", "atlas")
    monkeypatch.setenv("MONGODB_URI", "postgres://user:S3cretPassw0rd@host/db")
    with pytest.raises(ConfigError) as e:
        load_settings(NO_ENV)
    assert "S3cretPassw0rd" not in str(e.value)


def test_settings_repr_hides_the_uri(monkeypatch):
    monkeypatch.setenv("MONGODB_URI", SECRET)
    s = load_settings(NO_ENV)
    assert s.mongodb_uri == SECRET and "S3cretPassw0rd" not in repr(s) and "someuser" not in str(s)


def test_main_without_uri_contacts_nothing(monkeypatch, capsys):
    monkeypatch.delenv("MONGODB_URI", raising=False)
    monkeypatch.setattr(ac, "load_settings", lambda: load_settings(NO_ENV))
    monkeypatch.setattr(ac, "MongoDocStore", lambda **k: pytest.fail("must not build a store"))
    assert ac.main() == 1 and "not set" in capsys.readouterr().out


def test_main_runs_check_and_never_prints_the_uri(monkeypatch, capsys):
    monkeypatch.setenv("MONGODB_URI", SECRET)
    monkeypatch.setenv("MONGODB_DATABASE", "o2c_db")
    monkeypatch.setattr(ac, "load_settings", lambda: load_settings(NO_ENV))
    built = {}
    def fake_store(uri, database_name, server_selection_timeout_ms):
        built.update(uri=uri, db=database_name, timeout=server_selection_timeout_ms)
        return MongoDocStore(database=FakeMongoDatabase())
    monkeypatch.setattr(ac, "MongoDocStore", fake_store)
    assert ac.main() == 0
    out = capsys.readouterr().out
    assert built == {"uri": SECRET, "db": "o2c_db", "timeout": 10_000}
    assert "ATLAS CONNECTION TEST PASSED" in out and "o2c_db" in out and "hidden" in out
    assert "S3cretPassw0rd" not in out and "someuser" not in out and "cluster0" not in out


def test_main_rejects_a_bad_uri_without_printing_it(monkeypatch, capsys):
    monkeypatch.setenv("MONGODB_URI", "postgres://user:S3cretPassw0rd@host/db")
    monkeypatch.setattr(ac, "load_settings", lambda: load_settings(NO_ENV))
    assert ac.main() == 1
    assert "S3cretPassw0rd" not in capsys.readouterr().out


def test_dot_env_is_git_ignored_and_example_has_no_real_uri():
    import subprocess
    from config.settings import EXTENSION_ROOT, PROJECT_ROOT
    assert subprocess.run(["git", "check-ignore", "-q", "extension/.env"], cwd=PROJECT_ROOT).returncode == 0
    text = (EXTENSION_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "MONGODB_URI=<" in text and "MONGODB_DATABASE=o2c_db" in text
