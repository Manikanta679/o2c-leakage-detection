"""In-memory stand-ins for the Azure container client and a pymongo database.

They mimic only the calls the adapters use, so the cloud adapters' logic can be tested without
any account, emulator or network. They are NOT proof the adapters work against the real services.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from pymongo.errors import DuplicateKeyError

from o2c_ext.docstore.base import matches


# ------------------------------------------------------------------ Azure
class _FakeDownload:
    def __init__(self, data: bytes):
        self._data = data

    def readinto(self, fp):
        fp.write(self._data)
        return len(self._data)


class _FakeBlobClient:
    def __init__(self, cc, name):
        self._cc, self._name = cc, name

    def exists(self):
        return self._name in self._cc.blobs

    def get_blob_properties(self):
        if self._name not in self._cc.blobs:
            raise ResourceNotFoundError("missing")
        data, meta = self._cc.blobs[self._name]
        return SimpleNamespace(size=len(data), metadata=dict(meta))


class FakeContainerClient:
    def __init__(self):
        self.blobs: dict[str, tuple[bytes, dict]] = {}
        self.created = False
        self.fail_with: Exception | None = None     # set to simulate a service error

    def _maybe_fail(self):
        if self.fail_with is not None:
            raise self.fail_with

    def create_container(self):
        self._maybe_fail()
        if self.created:
            raise ResourceExistsError("container exists")
        self.created = True

    def upload_blob(self, name, data, length=None, overwrite=False, metadata=None):
        self._maybe_fail()
        if name in self.blobs and not overwrite:
            raise ResourceExistsError("blob exists")
        payload = data.read()
        assert length is None or length == len(payload)
        self.blobs[name] = (payload, dict(metadata or {}))

    def download_blob(self, name):
        self._maybe_fail()
        if name not in self.blobs:
            raise ResourceNotFoundError("missing")
        return _FakeDownload(self.blobs[name][0])

    def get_blob_client(self, name):
        return _FakeBlobClient(self, name)

    def list_blobs(self, name_starts_with=None, include=None):
        self._maybe_fail()
        for name, (data, meta) in self.blobs.items():
            if not name_starts_with or name.startswith(name_starts_with):
                yield SimpleNamespace(name=name, size=len(data), metadata=dict(meta))

    def delete_blob(self, name):
        self._maybe_fail()
        if name not in self.blobs:
            raise ResourceNotFoundError("missing")
        del self.blobs[name]


# ------------------------------------------------------------------ Mongo
class _FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    def sort(self, key, direction):
        self._docs = sorted(self._docs, key=lambda d: d[key], reverse=direction < 0)
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    def __iter__(self):
        return iter(copy.deepcopy(self._docs))


class _FakeCollection:
    def __init__(self, db):
        self._db = db
        self.docs: dict[str, dict] = {}

    def _maybe_fail(self):
        if self._db.fail_with is not None:
            raise self._db.fail_with

    def insert_one(self, doc):
        self._maybe_fail()
        if doc["_id"] in self.docs:
            raise DuplicateKeyError("dup")
        self.docs[doc["_id"]] = copy.deepcopy(doc)

    def find_one(self, flt):
        self._maybe_fail()
        d = self.docs.get(flt["_id"])
        return copy.deepcopy(d) if d else None

    def find(self, flt):
        self._maybe_fail()
        return _FakeCursor([d for d in self.docs.values() if matches(d, flt)])

    def replace_one(self, flt, doc, upsert=False):
        self._maybe_fail()
        self.docs[flt["_id"]] = copy.deepcopy(doc)

    def count_documents(self, flt):
        self._maybe_fail()
        return sum(1 for d in self.docs.values() if matches(d, flt))

    def delete_one(self, flt):
        self._maybe_fail()
        existed = self.docs.pop(flt["_id"], None) is not None
        return SimpleNamespace(deleted_count=1 if existed else 0)


class FakeMongoDatabase:
    def __init__(self):
        self._colls: dict[str, _FakeCollection] = {}
        self.fail_with: Exception | None = None

    def __getitem__(self, name):
        return self._colls.setdefault(name, _FakeCollection(self))

    def command(self, name):
        if self.fail_with is not None:
            raise self.fail_with
        return {"ok": 1.0}

    def list_collection_names(self):
        if self.fail_with is not None:
            raise self.fail_with
        return [n for n, c in self._colls.items() if c.docs] + ["system.views"]
