"""Local JSON document store: ``<root>/<collection>/<_id>.json``. Root must be in extension/."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from config.settings import is_inside_extension

from .base import (
    DocStore,
    DocStoreError,
    DocumentNotFoundError,
    DuplicateDocumentError,
    matches,
)


class LocalJsonDocStore(DocStore):
    backend = "local_json"

    def __init__(self, root: Path | str):
        root = Path(root).resolve()
        if not is_inside_extension(root):
            raise DocStoreError(f"Local docstore root must be inside extension/: {root}")
        self._root = root

    def _file(self, collection: str, doc_id: str) -> Path:
        return self._root / collection / f"{doc_id}.json"

    def _write(self, path: Path, doc: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
        try:
            tmp.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def _read(self, path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise DocStoreError(f"Cannot read document file {path.name}: {e}") from e

    def _insert(self, collection: str, doc: dict) -> None:
        path = self._file(collection, doc["_id"])
        if path.exists():
            raise DuplicateDocumentError(f"{collection}/{doc['_id']} already exists")
        self._write(path, doc)

    def _replace(self, collection: str, doc: dict) -> None:
        self._write(self._file(collection, doc["_id"]), doc)

    def _get(self, collection: str, doc_id: str) -> dict:
        path = self._file(collection, doc_id)
        if not path.is_file():
            raise DocumentNotFoundError(f"{collection}/{doc_id} not found")
        return self._read(path)

    def _all(self, collection: str) -> list[dict]:
        folder = self._root / collection
        if not folder.is_dir():
            return []
        docs = [self._read(p) for p in folder.glob("*.json")]
        return sorted(docs, key=lambda d: d["_id"])

    def _find(self, collection: str, flt: dict, limit: int | None) -> list[dict]:
        out = [d for d in self._all(collection) if matches(d, flt)]
        return out[:limit] if limit else out

    def _count(self, collection: str, flt: dict) -> int:
        return sum(1 for d in self._all(collection) if matches(d, flt))

    def _delete(self, collection: str, doc_id: str) -> None:
        path = self._file(collection, doc_id)
        if not path.is_file():
            raise DocumentNotFoundError(f"{collection}/{doc_id} not found")
        path.unlink()

    def _collections(self) -> list[str]:
        if not self._root.is_dir():
            return []
        return [p.name for p in self._root.iterdir() if p.is_dir()]
