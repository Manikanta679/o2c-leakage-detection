"""Local filesystem blob store: ``<root>/<container>/<blob name>``. Root must be in extension/."""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import BinaryIO

from config.settings import is_inside_extension

from .base import (
    BlobExistsError,
    BlobInfo,
    BlobNotFoundError,
    BlobStore,
    StorageError,
    sha256_of_file,
)


class LocalFsBlobStore(BlobStore):
    backend = "local_fs"

    def __init__(self, root: Path | str, container: str):
        super().__init__(container)
        root = Path(root).resolve()
        if not is_inside_extension(root):
            raise StorageError(f"Local blob root must be inside extension/: {root}")
        if not container or "/" in container or "\\" in container or container in (".", ".."):
            raise StorageError(f"Invalid container name: {container!r}")
        self._base = root / container

    def _path(self, name: str) -> Path:
        p = (self._base / name).resolve()
        try:
            p.relative_to(self._base.resolve())
        except ValueError:
            raise StorageError(f"Blob path escapes container: {name!r}") from None
        return p

    def ensure_container(self) -> None:
        self._base.mkdir(parents=True, exist_ok=True)

    def _put(self, name: str, fp: BinaryIO, size: int, sha256: str, overwrite: bool) -> None:
        dest = self._path(name)
        if dest.exists() and not overwrite:
            raise BlobExistsError(f"Blob already exists: {name}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.part")
        try:
            with tmp.open("wb") as out:
                shutil.copyfileobj(fp, out, 1 << 20)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    def _get_to(self, name: str, fp: BinaryIO) -> None:
        p = self._path(name)
        if not p.is_file():
            raise BlobNotFoundError(f"Blob not found: {name}")
        with p.open("rb") as src:
            shutil.copyfileobj(src, fp, 1 << 20)

    def _exists(self, name: str) -> bool:
        return self._path(name).is_file()

    def _info(self, name: str) -> BlobInfo:
        p = self._path(name)
        if not p.is_file():
            raise BlobNotFoundError(f"Blob not found: {name}")
        digest, size = sha256_of_file(p)
        return BlobInfo(name, size, digest)

    def _list(self, prefix: str) -> list[BlobInfo]:
        if not self._base.is_dir():
            return []
        base = self._base.resolve()
        out = []
        for p in base.rglob("*"):
            if p.is_file() and not p.name.endswith(".part"):
                name = p.relative_to(base).as_posix()
                if name.startswith(prefix):
                    out.append(BlobInfo(name, p.stat().st_size, None))
        return out

    def _delete(self, name: str) -> None:
        p = self._path(name)
        if not p.is_file():
            raise BlobNotFoundError(f"Blob not found: {name}")
        p.unlink()
