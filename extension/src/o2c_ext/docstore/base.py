"""Document-store interface shared by the local JSON and MongoDB (local / Atlas) backends.

Documents are plain JSON objects with a string ``_id``. Both backends restrict themselves to
the same semantics: top-level equality filters, results sorted by ``_id``.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from abc import ABC, abstractmethod
from typing import Any

_COLLECTION = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_DOC_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SCALARS = (str, int, float, bool)


class DocStoreError(Exception):
    """Any document-store failure."""


class InvalidCollectionNameError(DocStoreError):
    pass


class InvalidDocumentError(DocStoreError):
    pass


class DocumentNotFoundError(DocStoreError):
    pass


class DuplicateDocumentError(DocStoreError):
    pass


def validate_collection(name: str) -> str:
    if not isinstance(name, str) or not _COLLECTION.match(name):
        raise InvalidCollectionNameError(f"Invalid collection name: {name!r}")
    return name


def validate_doc_id(doc_id: str) -> str:
    if not isinstance(doc_id, str) or not _DOC_ID.match(doc_id):
        raise InvalidDocumentError(f"Invalid document id: {doc_id!r}")
    return doc_id


def normalize_doc(doc: Any) -> dict:
    """Validate and deep-copy a document through JSON (rejects NaN, datetimes, custom types)."""
    if not isinstance(doc, dict):
        raise InvalidDocumentError("Document must be a dict")
    try:
        clean = json.loads(json.dumps(doc, allow_nan=False))
    except (TypeError, ValueError) as e:
        raise InvalidDocumentError(f"Document is not JSON-serialisable: {e}") from e
    if "_id" in clean:
        validate_doc_id(clean["_id"])
    return clean


def validate_filter(flt: dict | None) -> dict:
    flt = flt or {}
    if not isinstance(flt, dict):
        raise InvalidDocumentError("Filter must be a dict")
    for k, v in flt.items():
        if not isinstance(k, str) or not k or k.startswith("$") or "." in k:
            raise InvalidDocumentError(f"Unsupported filter key: {k!r}")
        if v is None or not isinstance(v, _SCALARS):
            raise InvalidDocumentError(f"Filter values must be str/int/float/bool: {k}={v!r}")
    return flt


def values_equal(a: Any, b: Any) -> bool:
    """Type-strict equality: True != 1, but 1 == 1.0."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


def matches(doc: dict, flt: dict) -> bool:
    return all(k in doc and values_equal(doc[k], v) for k, v in flt.items())


class DocStore(ABC):
    backend: str = "abstract"

    # ---- public API -------------------------------------------------------------
    def insert_one(self, collection: str, doc: dict) -> str:
        """Insert; a missing ``_id`` is generated. Raises DuplicateDocumentError if it exists."""
        validate_collection(collection)
        clean = normalize_doc(doc)
        clean.setdefault("_id", uuid.uuid4().hex)
        self._insert(collection, clean)
        return clean["_id"]

    def insert_many(self, collection: str, docs: list[dict]) -> list[str]:
        """Validate every document and check ids are unique within the batch before writing."""
        validate_collection(collection)
        cleaned = [normalize_doc(d) for d in docs]
        for c in cleaned:
            c.setdefault("_id", uuid.uuid4().hex)
        ids = [c["_id"] for c in cleaned]
        if len(ids) != len(set(ids)):
            raise DuplicateDocumentError("Duplicate _id within the batch")
        for c in cleaned:
            self._insert(collection, c)
        return ids

    def upsert(self, collection: str, doc_id: str, doc: dict) -> None:
        validate_collection(collection)
        validate_doc_id(doc_id)
        clean = normalize_doc(doc)
        if clean.get("_id", doc_id) != doc_id:
            raise InvalidDocumentError("Document _id does not match doc_id")
        clean["_id"] = doc_id
        self._replace(collection, clean)

    def get(self, collection: str, doc_id: str) -> dict:
        validate_collection(collection)
        validate_doc_id(doc_id)
        return copy.deepcopy(self._get(collection, doc_id))

    def find(self, collection: str, flt: dict | None = None, limit: int | None = None) -> list[dict]:
        validate_collection(collection)
        flt = validate_filter(flt)
        if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
            raise InvalidDocumentError("limit must be a positive integer")
        return self._find(collection, flt, limit)

    def count(self, collection: str, flt: dict | None = None) -> int:
        validate_collection(collection)
        return self._count(collection, validate_filter(flt))

    def delete(self, collection: str, doc_id: str) -> None:
        validate_collection(collection)
        validate_doc_id(doc_id)
        self._delete(collection, doc_id)

    def list_collections(self) -> list[str]:
        return sorted(self._collections())

    # ---- backend primitives -----------------------------------------------------
    @abstractmethod
    def _insert(self, collection: str, doc: dict) -> None: ...

    @abstractmethod
    def _replace(self, collection: str, doc: dict) -> None: ...

    @abstractmethod
    def _get(self, collection: str, doc_id: str) -> dict: ...

    @abstractmethod
    def _find(self, collection: str, flt: dict, limit: int | None) -> list[dict]: ...

    @abstractmethod
    def _count(self, collection: str, flt: dict) -> int: ...

    @abstractmethod
    def _delete(self, collection: str, doc_id: str) -> None: ...

    @abstractmethod
    def _collections(self) -> list[str]: ...
