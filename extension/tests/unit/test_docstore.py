"""Document store tests: one contract run against local_json and the Mongo adapter (with a fake
database), plus backend-specific tests."""

from __future__ import annotations

import math
from datetime import datetime

import pytest
from pymongo.errors import ServerSelectionTimeoutError

from config.settings import PROJECT_ROOT
from o2c_ext.docstore.base import (
    DocStoreError,
    DocumentNotFoundError,
    DuplicateDocumentError,
    InvalidCollectionNameError,
    InvalidDocumentError,
)
from o2c_ext.docstore.local_json import LocalJsonDocStore
from o2c_ext.docstore.mongo import MongoDocStore
from tests.unit.fakes import FakeMongoDatabase


@pytest.fixture(params=["local_json", "mongo_fake"])
def ds(request, sandbox):
    if request.param == "local_json":
        return LocalJsonDocStore(sandbox / "docs")
    return MongoDocStore(database=FakeMongoDatabase())


FX = {"_id": "USD-2024-01-02", "currency": "USD", "date": "2024-01-02", "rate": 1.0956}


# ------------------------------------------------------------- contract (both backends)
def test_insert_and_get(ds):
    assert ds.insert_one("fx", FX) == "USD-2024-01-02"
    assert ds.get("fx", "USD-2024-01-02") == FX


def test_insert_generates_id_when_missing(ds):
    doc_id = ds.insert_one("fx", {"currency": "GBP"})
    assert len(doc_id) == 32
    assert ds.get("fx", doc_id) == {"_id": doc_id, "currency": "GBP"}


def test_insert_does_not_mutate_input_or_alias_stored_data(ds):
    doc = {"currency": "USD", "nested": {"a": [1, 2]}}
    doc_id = ds.insert_one("fx", doc)
    assert "_id" not in doc
    got = ds.get("fx", doc_id)
    got["nested"]["a"].append(99)
    assert ds.get("fx", doc_id)["nested"]["a"] == [1, 2]


def test_duplicate_id_rejected_and_original_kept(ds):
    ds.insert_one("fx", FX)
    with pytest.raises(DuplicateDocumentError):
        ds.insert_one("fx", {**FX, "rate": 9.9})
    assert ds.get("fx", FX["_id"])["rate"] == 1.0956


def test_insert_many_and_find_sorted(ds):
    ids = ds.insert_many("fx", [{"_id": "c", "n": 3}, {"_id": "a", "n": 1}, {"_id": "b", "n": 2}])
    assert ids == ["c", "a", "b"]
    assert [d["_id"] for d in ds.find("fx")] == ["a", "b", "c"]


def test_insert_many_validates_before_writing(ds):
    with pytest.raises(InvalidDocumentError):
        ds.insert_many("fx", [{"_id": "ok"}, {"bad": float("nan")}])
    assert ds.count("fx") == 0
    with pytest.raises(DuplicateDocumentError):
        ds.insert_many("fx", [{"_id": "x"}, {"_id": "x"}])
    assert ds.count("fx") == 0


def test_find_filters_and_limit(ds):
    ds.insert_many("fx", [
        {"_id": "1", "currency": "USD", "ok": True, "n": 1},
        {"_id": "2", "currency": "USD", "ok": False, "n": 2},
        {"_id": "3", "currency": "GBP", "ok": True, "n": 3},
    ])
    assert [d["_id"] for d in ds.find("fx", {"currency": "USD"})] == ["1", "2"]
    assert [d["_id"] for d in ds.find("fx", {"currency": "USD", "ok": True})] == ["1"]
    assert [d["_id"] for d in ds.find("fx", {"n": 3.0})] == ["3"]       # 3 == 3.0
    assert [d["_id"] for d in ds.find("fx", limit=2)] == ["1", "2"]
    assert ds.find("fx", {"currency": "JPY"}) == []
    assert ds.count("fx") == 3
    assert ds.count("fx", {"ok": True}) == 2


def test_filter_is_type_strict_for_bool(ds):
    ds.insert_one("fx", {"_id": "1", "flag": 1})
    assert ds.find("fx", {"flag": True}) == []
    assert len(ds.find("fx", {"flag": 1})) == 1


def test_upsert_creates_then_replaces(ds):
    ds.upsert("fx", "k1", {"rate": 1})
    ds.upsert("fx", "k1", {"rate": 2})
    assert ds.get("fx", "k1") == {"_id": "k1", "rate": 2}
    assert ds.count("fx") == 1


def test_upsert_id_mismatch_rejected(ds):
    with pytest.raises(InvalidDocumentError):
        ds.upsert("fx", "k1", {"_id": "other", "rate": 1})


def test_delete(ds):
    ds.insert_one("fx", FX)
    ds.delete("fx", FX["_id"])
    with pytest.raises(DocumentNotFoundError):
        ds.get("fx", FX["_id"])
    with pytest.raises(DocumentNotFoundError):
        ds.delete("fx", FX["_id"])


def test_get_missing(ds):
    with pytest.raises(DocumentNotFoundError):
        ds.get("fx", "nope")
    with pytest.raises(DocumentNotFoundError):
        ds.get("never_created", "nope")


def test_list_collections(ds):
    assert ds.list_collections() == []
    ds.insert_one("b_coll", {"x": 1})
    ds.insert_one("a_coll", {"x": 1})
    assert ds.list_collections() == ["a_coll", "b_coll"]


def test_queries_on_empty_collection(ds):
    assert ds.find("empty") == []
    assert ds.count("empty") == 0


def test_unicode_roundtrip(ds):
    ds.insert_one("fx", {"_id": "u", "name": "Zürich – €"})
    assert ds.get("fx", "u")["name"] == "Zürich – €"


@pytest.mark.parametrize("bad", ["", "1abc", "a-b", "a b", "../x", "a/b", "x" * 65, None, 5])
def test_invalid_collection_names(ds, bad):
    with pytest.raises(InvalidCollectionNameError):
        ds.insert_one(bad, {"a": 1})
    with pytest.raises(InvalidCollectionNameError):
        ds.find(bad)


@pytest.mark.parametrize("bad", ["", ".hidden", "../x", "a/b", "a\\b", "a b", "x" * 129, None, 5])
def test_invalid_document_ids(ds, bad):
    with pytest.raises(InvalidDocumentError):
        ds.get("fx", bad)
    with pytest.raises(InvalidDocumentError):
        ds.insert_one("fx", {"_id": bad})


@pytest.mark.parametrize(
    "bad",
    ["string", [1], None, {"d": datetime(2024, 1, 1)}, {"n": float("nan")},
     {"n": math.inf}, {"o": object()}, {"s": {1, 2}}],
)
def test_invalid_documents_rejected(ds, bad):
    with pytest.raises(InvalidDocumentError):
        ds.insert_one("fx", bad)
    assert ds.count("fx") == 0


@pytest.mark.parametrize(
    "bad",
    [{"$where": "1"}, {"a.b": 1}, {"": 1}, {"a": None}, {"a": [1]}, {"a": {"b": 1}}, "text"],
)
def test_invalid_filters_rejected(ds, bad):
    with pytest.raises(InvalidDocumentError):
        ds.find("fx", bad)
    with pytest.raises(InvalidDocumentError):
        ds.count("fx", bad)


@pytest.mark.parametrize("bad", [0, -1, True, "5"])
def test_invalid_limit_rejected(ds, bad):
    with pytest.raises(InvalidDocumentError):
        ds.find("fx", limit=bad)


# ------------------------------------------------------------- local_json specific
def test_local_json_rejects_root_outside_extension(tmp_path):
    with pytest.raises(DocStoreError):
        LocalJsonDocStore(tmp_path)
    with pytest.raises(DocStoreError):
        LocalJsonDocStore(PROJECT_ROOT / "data")


def test_local_json_file_layout_and_no_leftovers(sandbox):
    s = LocalJsonDocStore(sandbox)
    s.insert_one("fx", FX)
    assert (sandbox / "fx" / "USD-2024-01-02.json").is_file()
    assert not list(sandbox.rglob("*.part"))


def test_local_json_corrupt_file_gives_clear_error(sandbox):
    s = LocalJsonDocStore(sandbox)
    s.insert_one("fx", {"_id": "ok"})
    (sandbox / "fx" / "broken.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(DocStoreError):
        s.get("fx", "broken")
    with pytest.raises(DocStoreError):
        s.find("fx")


# ------------------------------------------------------------- mongo adapter specific (fake)
def test_mongo_requires_uri():
    with pytest.raises(DocStoreError):
        MongoDocStore()


def test_mongo_construction_creates_no_client():
    s = MongoDocStore(uri="mongodb://localhost:27017")
    assert s._client is None and s._db is None


def test_mongo_driver_errors_become_docstore_error():
    db = FakeMongoDatabase()
    s = MongoDocStore(database=db)
    db.fail_with = ServerSelectionTimeoutError("mongodb://user:secret@host timed out")
    for call in (
        lambda: s.insert_one("fx", {"a": 1}),
        lambda: s.get("fx", "x"),
        lambda: s.find("fx"),
        lambda: s.count("fx"),
        lambda: s.delete("fx", "x"),
        lambda: s.upsert("fx", "x", {}),
        lambda: s.list_collections(),
    ):
        with pytest.raises(DocStoreError) as ei:
            call()
        assert "secret" not in str(ei.value)             # URI/credentials never leaked in message
