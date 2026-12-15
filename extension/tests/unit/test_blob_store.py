"""Blob store tests: one contract run against local_fs and the Azure adapter (with a fake client),
plus backend-specific tests."""

from __future__ import annotations

import hashlib

import pytest
from azure.core.exceptions import HttpResponseError

from config.settings import PROJECT_ROOT
from o2c_ext.storage.azure_blob import AzureBlobStore
from o2c_ext.storage.base import (
    BlobExistsError,
    BlobNotFoundError,
    InvalidBlobNameError,
    StorageError,
)
from o2c_ext.storage.local_fs import LocalFsBlobStore
from tests.unit.fakes import FakeContainerClient


@pytest.fixture(params=["local_fs", "azure_fake"])
def store(request, sandbox):
    if request.param == "local_fs":
        s = LocalFsBlobStore(sandbox / "blob", "o2c-raw")
    else:
        s = AzureBlobStore("o2c-raw", container_client=FakeContainerClient())
    s.ensure_container()
    return s


# ------------------------------------------------------------- contract (both backends)
def test_upload_bytes_read_back_and_info(store):
    data = b"order;value\n1;10.5\n"
    info = store.upload_bytes(data, "raw/orders.csv")
    assert info.size == len(data)
    assert info.sha256 == hashlib.sha256(data).hexdigest()
    assert store.read_bytes("raw/orders.csv") == data
    assert store.info("raw/orders.csv") == info
    assert store.exists("raw/orders.csv")


def test_upload_file_and_download_file(store, sandbox):
    src = sandbox / "src.csv"
    src.write_bytes(b"a,b\n1,2\n" * 1000)
    info = store.upload_file(src, "data/src.csv")
    assert info.sha256 == hashlib.sha256(src.read_bytes()).hexdigest()
    dest = store.download_file("data/src.csv", sandbox / "out" / "copy.csv")
    assert dest.read_bytes() == src.read_bytes()


def test_overwrite_protection(store):
    store.upload_bytes(b"one", "x.txt")
    with pytest.raises(BlobExistsError):
        store.upload_bytes(b"two", "x.txt")
    assert store.read_bytes("x.txt") == b"one"          # unchanged
    store.upload_bytes(b"two", "x.txt", overwrite=True)
    assert store.read_bytes("x.txt") == b"two"


def test_list_with_prefix_sorted(store):
    for n in ("b/2.txt", "a/1.txt", "a/3.txt", "c.txt"):
        store.upload_bytes(n.encode(), n)
    assert [b.name for b in store.list()] == ["a/1.txt", "a/3.txt", "b/2.txt", "c.txt"]
    assert [b.name for b in store.list("a/")] == ["a/1.txt", "a/3.txt"]
    assert store.list("zzz") == []


def test_delete(store):
    store.upload_bytes(b"x", "gone.txt")
    store.delete("gone.txt")
    assert not store.exists("gone.txt")
    with pytest.raises(BlobNotFoundError):
        store.delete("gone.txt")


def test_missing_blob_errors(store, sandbox):
    assert not store.exists("nope.txt")
    with pytest.raises(BlobNotFoundError):
        store.read_bytes("nope.txt")
    with pytest.raises(BlobNotFoundError):
        store.info("nope.txt")
    dest = sandbox / "never.txt"
    with pytest.raises(BlobNotFoundError):
        store.download_file("nope.txt", dest)
    assert not dest.exists()                              # no partial/empty file left behind
    assert not list(sandbox.glob("*.part"))


@pytest.mark.parametrize(
    "bad",
    ["", "/abs.txt", "dir/", "a//b.txt", "../escape.txt", "a/../b.txt", "a\\b.txt",
     "./x.txt", "bad\x00name", "file.part", "x" * 1025],
)
def test_invalid_blob_names_rejected(store, bad):
    with pytest.raises(InvalidBlobNameError):
        store.upload_bytes(b"x", bad)
    with pytest.raises(InvalidBlobNameError):
        store.read_bytes(bad)


def test_invalid_prefix_rejected(store):
    with pytest.raises(InvalidBlobNameError):
        store.list("../")


def test_upload_missing_source_file(store, sandbox):
    with pytest.raises(StorageError):
        store.upload_file(sandbox / "does_not_exist.csv", "x.csv")


def test_upload_bytes_requires_bytes(store):
    with pytest.raises(StorageError):
        store.upload_bytes("text", "x.txt")  # type: ignore[arg-type]


def test_download_refuses_destination_outside_extension(store, tmp_path):
    store.upload_bytes(b"x", "x.txt")
    with pytest.raises(StorageError):
        store.download_file("x.txt", tmp_path / "outside.txt")
    with pytest.raises(StorageError):
        store.download_file("x.txt", PROJECT_ROOT / "docs" / "should_not_exist.txt")
    assert not (PROJECT_ROOT / "docs" / "should_not_exist.txt").exists()


def test_download_refuses_existing_destination_unless_overwrite(store, sandbox):
    store.upload_bytes(b"new", "x.txt")
    dest = sandbox / "dest.txt"
    dest.write_bytes(b"old")
    with pytest.raises(StorageError):
        store.download_file("x.txt", dest)
    assert dest.read_bytes() == b"old"
    store.download_file("x.txt", dest, overwrite=True)
    assert dest.read_bytes() == b"new"


def test_binary_roundtrip_empty_and_large(store):
    store.upload_bytes(b"", "empty.bin")
    assert store.read_bytes("empty.bin") == b""
    big = bytes(range(256)) * 20000                      # ~5 MB
    store.upload_bytes(big, "big.bin")
    assert store.read_bytes("big.bin") == big


# ------------------------------------------------------------- local_fs specific
def test_local_fs_rejects_root_outside_extension(tmp_path):
    with pytest.raises(StorageError):
        LocalFsBlobStore(tmp_path, "c")
    with pytest.raises(StorageError):
        LocalFsBlobStore(PROJECT_ROOT / "data", "c")


def test_local_fs_rejects_bad_container(sandbox):
    for bad in ("", "a/b", "..", "a\\b"):
        with pytest.raises(StorageError):
            LocalFsBlobStore(sandbox, bad)


def test_local_fs_layout_and_no_leftover_part_files(sandbox):
    s = LocalFsBlobStore(sandbox, "c")
    s.upload_bytes(b"x", "dir/file.txt")
    assert (sandbox / "c" / "dir" / "file.txt").read_bytes() == b"x"
    assert not list(sandbox.rglob("*.part"))


def test_local_fs_list_on_missing_container_is_empty(sandbox):
    assert LocalFsBlobStore(sandbox, "never_created").list() == []


def test_local_fs_upload_does_not_modify_source(sandbox):
    src = sandbox / "s.csv"
    src.write_bytes(b"abc")
    before = (src.read_bytes(), src.stat().st_mtime_ns)
    LocalFsBlobStore(sandbox / "b", "c").upload_file(src, "s.csv")
    assert (src.read_bytes(), src.stat().st_mtime_ns) == before


# ------------------------------------------------------------- azure adapter specific (fake)
def test_azure_requires_account_url():
    with pytest.raises(StorageError):
        AzureBlobStore("c")


def test_azure_has_no_connection_string_option():
    with pytest.raises(TypeError):
        AzureBlobStore("c", connection_string="UseDevelopmentStorage=true")


def test_azure_construction_makes_no_client_credential_or_network():
    s = AzureBlobStore("c", account_url="https://acct.blob.core.windows.net")
    assert s._cc is None and s._credential is None


class FakeCredential:
    def get_token(self, *scopes, **kwargs):           # never called: no request is made in these tests
        raise AssertionError("no token must be requested")


def test_azure_builds_client_from_account_url_and_credential_without_network():
    cred = FakeCredential()
    s = AzureBlobStore("o2c-raw-data", account_url="https://acct.blob.core.windows.net", credential=cred)
    cc = s._client()
    assert cc.container_name == "o2c-raw-data" and cc.account_name == "acct"
    assert cc.url == "https://acct.blob.core.windows.net/o2c-raw-data"
    assert s._client() is cc


def test_azure_uses_default_azure_credential_lazily(monkeypatch):
    import sys, types
    made = []

    class FakeDefault(FakeCredential):
        def __init__(self, **kw):
            made.append(kw)

    mod = types.ModuleType("azure.identity")
    mod.DefaultAzureCredential = FakeDefault
    monkeypatch.setitem(sys.modules, "azure.identity", mod)
    s = AzureBlobStore("c", account_url="https://acct.blob.core.windows.net")
    assert made == []                                   # nothing built at construction
    s._client()
    assert made == [{"exclude_interactive_browser_credential": True}]       # browser sign-in off by default
    s2 = AzureBlobStore("c", account_url="https://acct.blob.core.windows.net", interactive_browser=True)
    s2._client()
    assert made[-1] == {"exclude_interactive_browser_credential": False}


def test_azure_missing_identity_package_gives_clear_error(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "azure.identity", None)            # makes the import fail
    s = AzureBlobStore("c", account_url="https://acct.blob.core.windows.net")
    with pytest.raises(StorageError, match="azure-identity is not installed"):
        s.exists("a.txt")


def test_azure_sign_in_failure_is_a_clear_storage_error():
    from azure.core.exceptions import ClientAuthenticationError
    fake = FakeContainerClient()
    fake.fail_with = ClientAuthenticationError("no login")
    s = AzureBlobStore("c", container_client=fake)
    for call in (s.list, s.ensure_container, lambda: s.upload_bytes(b"x", "a.txt"), lambda: s.read_bytes("a.txt")):
        with pytest.raises(StorageError, match="DefaultAzureCredential"):
            call()


def test_azure_stores_sha256_in_metadata():
    fake = FakeContainerClient()
    s = AzureBlobStore("c", container_client=fake)
    info = s.upload_bytes(b"hello", "h.txt")
    assert fake.blobs["h.txt"][1] == {"sha256": info.sha256}


def test_azure_ensure_container_is_idempotent():
    s = AzureBlobStore("c", container_client=FakeContainerClient())
    s.ensure_container()
    s.ensure_container()


def test_azure_service_errors_become_storage_error():
    fake = FakeContainerClient()
    s = AzureBlobStore("c", container_client=fake)
    fake.fail_with = HttpResponseError("boom")
    for call in (
        lambda: s.upload_bytes(b"x", "a.txt"),
        lambda: s.read_bytes("a.txt"),
        lambda: s.list(),
        lambda: s.delete("a.txt"),
        lambda: s.ensure_container(),
    ):
        with pytest.raises(StorageError) as ei:
            call()
        assert "boom" not in str(ei.value)               # SDK message (may hold URLs) not leaked
