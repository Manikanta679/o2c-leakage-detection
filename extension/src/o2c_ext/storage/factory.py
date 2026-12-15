"""Pick a blob store from settings (BLOB_BACKEND). Never connects."""

from __future__ import annotations

from config.settings import Settings, load_settings

from .azure_blob import AzureBlobStore
from .base import BlobStore
from .local_fs import LocalFsBlobStore


def get_blob_store(settings: Settings | None = None) -> BlobStore:
    s = settings or load_settings()
    if s.blob_backend == "local_fs":
        return LocalFsBlobStore(s.local_blob_root, s.azure_raw_container)
    if s.blob_backend == "azure":
        return AzureBlobStore(s.azure_raw_container, account_url=s.azure_account_url,
                              interactive_browser=s.azure_interactive_browser_login)
    raise ValueError(f"Unknown BLOB_BACKEND: {s.blob_backend}")
