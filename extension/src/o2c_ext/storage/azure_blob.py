"""Azure Blob Storage adapter. Signs in with DefaultAzureCredential only (no keys, no connection string).

Prepared but NOT yet run against a real service. Construction never connects and never signs in:
the credential and the SDK client are built lazily on first use. For tests, pass ``credential``
and/or ``container_client``.

DefaultAzureCredential tries, in order: environment variables, managed identity, the shared token
cache, Visual Studio Code, Azure CLI, Azure PowerShell and Azure Developer CLI. With
``interactive_browser=True`` it also allows a browser sign-in window, for machines where none of
the others is set up. The signed-in identity needs a data role on the account (for example
"Storage Blob Data Contributor").
"""

from __future__ import annotations

from typing import Any, BinaryIO

from .base import (
    BlobExistsError,
    BlobInfo,
    BlobNotFoundError,
    BlobStore,
    StorageError,
)

IDENTITY_HINT = ("Azure sign-in failed. DefaultAzureCredential found no usable login, or the signed-in identity "
                 "has no blob data role on the storage account. Nothing was changed.")


def _azure_exceptions():
    from azure.core.exceptions import (
        AzureError, ClientAuthenticationError, ResourceExistsError, ResourceNotFoundError,
    )

    return AzureError, ResourceExistsError, ResourceNotFoundError, ClientAuthenticationError


def default_credential(interactive_browser: bool = False):
    """Build DefaultAzureCredential (imported lazily; no network until a token is requested)."""
    try:
        from azure.identity import DefaultAzureCredential
    except ImportError as e:
        raise StorageError("azure-identity is not installed. Install the packages in requirements.txt.") from e
    return DefaultAzureCredential(exclude_interactive_browser_credential=not interactive_browser)


class AzureBlobStore(BlobStore):
    backend = "azure"

    def __init__(
        self,
        container: str,
        account_url: str | None = None,
        credential: Any | None = None,
        container_client: Any | None = None,
        interactive_browser: bool = False,
    ):
        super().__init__(container)
        if container_client is None and not account_url:
            raise StorageError("AzureBlobStore needs an account URL (or a container client)")
        self._account_url = account_url
        self._credential = credential
        self._interactive_browser = interactive_browser
        self._cc = container_client

    # lazy: first real use creates the SDK client (still no network until a call is made)
    def _client(self):
        if self._cc is None:
            from azure.storage.blob import BlobServiceClient

            if self._credential is None:
                self._credential = default_credential(self._interactive_browser)
            service = BlobServiceClient(account_url=self._account_url, credential=self._credential)
            self._cc = service.get_container_client(self.container)
        return self._cc

    def _call(self, fn, name: str | None = None):
        azure_error, exists_err, missing_err, auth_err = _azure_exceptions()
        try:
            return fn()
        except auth_err as e:
            raise StorageError(IDENTITY_HINT) from e
        except missing_err as e:
            raise BlobNotFoundError(f"Not found: {name or self.container}") from e
        except exists_err as e:
            raise BlobExistsError(f"Already exists: {name or self.container}") from e
        except azure_error as e:
            raise StorageError(f"Azure storage error: {type(e).__name__}") from e

    def ensure_container(self) -> None:
        azure_error, exists_err, _, auth_err = _azure_exceptions()
        try:
            self._client().create_container()
        except exists_err:
            pass
        except auth_err as e:
            raise StorageError(IDENTITY_HINT) from e
        except azure_error as e:
            raise StorageError(f"Azure storage error: {type(e).__name__}") from e

    def _put(self, name: str, fp: BinaryIO, size: int, sha256: str, overwrite: bool) -> None:
        self._call(
            lambda: self._client().upload_blob(
                name=name, data=fp, length=size, overwrite=overwrite,
                metadata={"sha256": sha256},
            ),
            name,
        )

    def _get_to(self, name: str, fp: BinaryIO) -> None:
        stream = self._call(lambda: self._client().download_blob(name), name)
        self._call(lambda: stream.readinto(fp), name)

    def _exists(self, name: str) -> bool:
        return bool(self._call(lambda: self._client().get_blob_client(name).exists(), name))

    def _info(self, name: str) -> BlobInfo:
        props = self._call(lambda: self._client().get_blob_client(name).get_blob_properties(), name)
        return BlobInfo(name, int(props.size), (props.metadata or {}).get("sha256"))

    def _list(self, prefix: str) -> list[BlobInfo]:
        items = self._call(
            lambda: list(self._client().list_blobs(name_starts_with=prefix or None,
                                                   include=["metadata"]))
        )
        return [BlobInfo(b.name, int(b.size), (b.metadata or {}).get("sha256"),
                         (b.metadata or {}).get("hdi_isfolder") == "true") for b in items]

    def _delete(self, name: str) -> None:
        self._call(lambda: self._client().delete_blob(name), name)
