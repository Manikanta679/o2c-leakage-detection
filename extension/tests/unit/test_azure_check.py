"""Azure connection-test command, tested with fakes only (no sign-in, no network)."""

from __future__ import annotations

import pytest
from azure.core.exceptions import ClientAuthenticationError

from o2c_ext.storage import azure_check as ac
from o2c_ext.storage.azure_blob import AzureBlobStore
from o2c_ext.storage.local_fs import LocalFsBlobStore
from tests.unit.fakes import FakeContainerClient


def run(store):
    lines = []
    return ac.run_check(store, out=lines.append), "\n".join(lines)


def test_passes_and_leaves_nothing_behind():
    fake = FakeContainerClient()
    ok, text = run(AzureBlobStore("c", container_client=fake))
    assert ok and fake.blobs == {}
    assert text.count("[PASS]") == 4 and "[FAIL]" not in text and "SHA-256 matches" in text


def test_only_a_tiny_blob_under_the_test_prefix_is_written(sandbox):
    store = LocalFsBlobStore(sandbox / "blob", "c")
    written = []
    real = store.upload_bytes
    store.upload_bytes = lambda data, name, overwrite=False: (written.append((name, len(data))), real(data, name, overwrite))[1]
    ok, _ = run(store)
    assert ok and len(written) == 1
    assert written[0][0].startswith(ac.PREFIX) and written[0][1] < 200


def test_sign_in_failure_stops_before_writing():
    fake = FakeContainerClient()
    fake.fail_with = ClientAuthenticationError("no login")
    ok, text = run(AzureBlobStore("c", container_client=fake))
    assert not ok and fake.blobs == {}
    assert "[FAIL] 1." in text and "DefaultAzureCredential" in text and "[SKIP] 4." in text and "2. Write" not in text


def test_corrupt_read_back_fails_but_test_blob_is_still_deleted():
    fake = FakeContainerClient()
    store = AzureBlobStore("c", container_client=fake)
    store.read_bytes = lambda name: b"something else"
    ok, text = run(store)
    assert not ok and fake.blobs == {}
    assert "[FAIL] 3." in text and "differ" in text and "[PASS] 4." in text


def test_delete_failure_is_reported_with_the_blob_name():
    class Sticky(AzureBlobStore):
        def _delete(self, name):
            pass                                            # delete silently does nothing
    ok, text = run(Sticky("c", container_client=FakeContainerClient()))
    assert not ok and "[FAIL] 4." in text and "Delete it manually" in text and ac.PREFIX in text


def test_main_refuses_when_backend_is_not_azure(monkeypatch, capsys):
    monkeypatch.setenv("BLOB_BACKEND", "local_fs")
    assert ac.main() == 1
    assert "not 'azure'" in capsys.readouterr().out


def test_main_runs_the_check_with_settings_and_prints_no_secret(monkeypatch, capsys):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_URL", "https://acct.blob.core.windows.net")
    monkeypatch.setenv("AZURE_RAW_CONTAINER", "o2c-raw-data")
    monkeypatch.setattr(ac, "get_blob_store", lambda s: AzureBlobStore(s.azure_raw_container, container_client=FakeContainerClient()))
    assert ac.main() == 0
    out = capsys.readouterr().out
    assert "https://acct.blob.core.windows.net" in out and "o2c-raw-data" in out and "AZURE CONNECTION TEST PASSED" in out
