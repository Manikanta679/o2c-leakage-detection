"""Blob-store interface shared by the local and Azure backends."""

from __future__ import annotations

import hashlib
import io
import os
import re
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from config.settings import is_inside_extension

_CHUNK = 1 << 20
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class StorageError(Exception):
    """Any blob-store failure."""


class InvalidBlobNameError(StorageError):
    pass


class BlobNotFoundError(StorageError):
    pass


class BlobExistsError(StorageError):
    pass


@dataclass(frozen=True)
class BlobInfo:
    name: str
    size: int
    sha256: str | None = None   # may be None when listing (not computed to keep listing cheap)
    is_folder: bool = False     # a zero-byte directory marker (Azure accounts with a hierarchical namespace)


def validate_blob_name(name: str) -> str:
    if not isinstance(name, str) or not name or len(name) > 1024:
        raise InvalidBlobNameError(f"Invalid blob name: {name!r}")
    if "\\" in name or _CONTROL.search(name) or name.startswith("/") or name.endswith("/"):
        raise InvalidBlobNameError(f"Invalid blob name: {name!r}")
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise InvalidBlobNameError(f"Invalid blob name: {name!r}")
    if name.endswith(".part"):
        raise InvalidBlobNameError(f"Blob names may not end with '.part': {name!r}")
    return name


def sha256_of_file(path: Path) -> tuple[str, int]:
    h, size = hashlib.sha256(), 0
    with path.open("rb") as f:
        while block := f.read(_CHUNK):
            h.update(block)
            size += len(block)
    return h.hexdigest(), size


class BlobStore(ABC):
    """One container of named blobs.

    Public methods validate input and give every backend identical behaviour; subclasses
    implement the small ``_`` primitives. Constructing a store never touches the network.
    """

    backend: str = "abstract"

    def __init__(self, container: str):
        self.container = container

    # ---- public API -------------------------------------------------------------
    def upload_file(self, source: Path | str, blob_name: str, overwrite: bool = False) -> BlobInfo:
        """Upload a local file (read-only access to the source). Returns name, size, sha256."""
        validate_blob_name(blob_name)
        src = Path(source)
        if not src.is_file():
            raise StorageError(f"Source file not found: {src}")
        digest, size = sha256_of_file(src)
        with src.open("rb") as fp:
            self._put(blob_name, fp, size, digest, overwrite)
        return BlobInfo(blob_name, size, digest)

    def upload_bytes(self, data: bytes, blob_name: str, overwrite: bool = False) -> BlobInfo:
        validate_blob_name(blob_name)
        if not isinstance(data, (bytes, bytearray)):
            raise StorageError("upload_bytes needs bytes")
        digest = hashlib.sha256(data).hexdigest()
        self._put(blob_name, io.BytesIO(bytes(data)), len(data), digest, overwrite)
        return BlobInfo(blob_name, len(data), digest)

    def read_bytes(self, blob_name: str) -> bytes:
        validate_blob_name(blob_name)
        buf = io.BytesIO()
        self._get_to(blob_name, buf)
        return buf.getvalue()

    def download_file(self, blob_name: str, dest: Path | str, overwrite: bool = False) -> Path:
        """Download to ``dest``, which must be inside extension/."""
        validate_blob_name(blob_name)
        dest = Path(dest)
        if not is_inside_extension(dest):
            raise StorageError(f"Refusing to write outside extension/: {dest}")
        if dest.exists() and not overwrite:
            raise StorageError(f"Destination exists: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.part")
        try:
            with tmp.open("wb") as fp:
                self._get_to(blob_name, fp)
            for attempt in range(5):                       # Windows: a scanner may briefly hold the old file
                try:
                    os.replace(tmp, dest)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.1 * (attempt + 1))
        finally:
            tmp.unlink(missing_ok=True)
        return dest

    def exists(self, blob_name: str) -> bool:
        validate_blob_name(blob_name)
        return self._exists(blob_name)

    def info(self, blob_name: str) -> BlobInfo:
        validate_blob_name(blob_name)
        return self._info(blob_name)

    def list(self, prefix: str = "") -> list[BlobInfo]:
        """Blobs whose name starts with ``prefix``, sorted by name."""
        if not isinstance(prefix, str) or _CONTROL.search(prefix) or "\\" in prefix:
            raise InvalidBlobNameError(f"Invalid prefix: {prefix!r}")
        if any(p == ".." for p in prefix.split("/")):
            raise InvalidBlobNameError(f"Invalid prefix: {prefix!r}")
        return sorted(self._list(prefix), key=lambda b: b.name)

    def delete(self, blob_name: str) -> None:
        validate_blob_name(blob_name)
        self._delete(blob_name)

    # ---- backend primitives -----------------------------------------------------
    @abstractmethod
    def ensure_container(self) -> None: ...

    @abstractmethod
    def _put(self, name: str, fp: BinaryIO, size: int, sha256: str, overwrite: bool) -> None: ...

    @abstractmethod
    def _get_to(self, name: str, fp: BinaryIO) -> None: ...

    @abstractmethod
    def _exists(self, name: str) -> bool: ...

    @abstractmethod
    def _info(self, name: str) -> BlobInfo: ...

    @abstractmethod
    def _list(self, prefix: str) -> list[BlobInfo]: ...

    @abstractmethod
    def _delete(self, name: str) -> None: ...
