"""MongoDB adapter (local mongod or Atlas; same code, only the URI differs).

Prepared but NOT yet run against any real server. Construction never connects: the client is
created lazily (and pymongo itself connects lazily). For tests, pass ``database``.
"""

from __future__ import annotations

from typing import Any

from .base import (
    DocStore,
    DocStoreError,
    DocumentNotFoundError,
    DuplicateDocumentError,
)


class MongoDocStore(DocStore):
    backend = "mongo"

    def __init__(
        self,
        uri: str | None = None,
        database_name: str = "o2c_db",
        database: Any | None = None,
        server_selection_timeout_ms: int = 5000,
    ):
        if database is None and not uri:
            raise DocStoreError("MongoDocStore needs a URI (or a database object)")
        self._uri = uri
        self._database_name = database_name
        self._timeout = server_selection_timeout_ms
        self._db = database
        self._client = None

    def _database(self):
        if self._db is None:
            from pymongo import MongoClient

            self._client = MongoClient(self._uri, serverSelectionTimeoutMS=self._timeout)
            self._db = self._client[self._database_name]
        return self._db

    def ping(self) -> None:
        """Round trip to the server (this is the first real network call). Raises DocStoreError on failure."""
        self._wrap(lambda: self._database().command("ping"))

    def _coll(self, collection: str):
        return self._database()[collection]

    @staticmethod
    def _wrap(fn):
        from pymongo.errors import PyMongoError

        try:
            return fn()
        except PyMongoError as e:
            raise DocStoreError(f"MongoDB error: {type(e).__name__}") from e

    def _insert(self, collection: str, doc: dict) -> None:
        from pymongo.errors import DuplicateKeyError

        try:
            self._wrap(lambda: self._coll(collection).insert_one(dict(doc)))
        except DocStoreError as e:
            if isinstance(e.__cause__, DuplicateKeyError):
                raise DuplicateDocumentError(f"{collection}/{doc['_id']} already exists") from e
            raise

    def _replace(self, collection: str, doc: dict) -> None:
        self._wrap(lambda: self._coll(collection).replace_one({"_id": doc["_id"]}, dict(doc), upsert=True))

    def _get(self, collection: str, doc_id: str) -> dict:
        doc = self._wrap(lambda: self._coll(collection).find_one({"_id": doc_id}))
        if doc is None:
            raise DocumentNotFoundError(f"{collection}/{doc_id} not found")
        return dict(doc)

    def _find(self, collection: str, flt: dict, limit: int | None) -> list[dict]:
        def run():
            cur = self._coll(collection).find(flt).sort("_id", 1)
            if limit:
                cur = cur.limit(limit)
            return [dict(d) for d in cur]

        return self._wrap(run)

    def _count(self, collection: str, flt: dict) -> int:
        return int(self._wrap(lambda: self._coll(collection).count_documents(flt)))

    def _delete(self, collection: str, doc_id: str) -> None:
        res = self._wrap(lambda: self._coll(collection).delete_one({"_id": doc_id}))
        if res.deleted_count == 0:
            raise DocumentNotFoundError(f"{collection}/{doc_id} not found")

    def _collections(self) -> list[str]:
        names = self._wrap(lambda: self._database().list_collection_names())
        return [n for n in names if not n.startswith("system.")]
