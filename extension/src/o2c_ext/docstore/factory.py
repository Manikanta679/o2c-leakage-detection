"""Pick a document store from settings (DOCSTORE_BACKEND). Never connects."""

from __future__ import annotations

from config.settings import Settings, load_settings

from .base import DocStore
from .local_json import LocalJsonDocStore
from .mongo import MongoDocStore


def get_docstore(settings: Settings | None = None) -> DocStore:
    s = settings or load_settings()
    if s.docstore_backend == "local_json":
        return LocalJsonDocStore(s.local_docstore_root)
    if s.docstore_backend in ("local_mongo", "atlas"):
        store = MongoDocStore(uri=s.mongodb_uri, database_name=s.mongodb_database)
        store.backend = s.docstore_backend
        return store
    raise ValueError(f"Unknown DOCSTORE_BACKEND: {s.docstore_backend}")
