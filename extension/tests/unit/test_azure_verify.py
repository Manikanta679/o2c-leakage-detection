"""Azure storage verification tests with fakes (no sign-in, no network)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from o2c_ext.storage import azure_upload as au
from o2c_ext.storage import azure_verify as av
from o2c_ext.storage.azure_blob import AzureBlobStore
from tests.unit.fakes import FakeContainerClient


@pytest.fixture(autouse=True)
def reports_in_sandbox(monkeypatch, sandbox):
    """Never touch the real reports/ files (the upload manifest is the real upload record)."""
    monkeypatch.setattr(av, "output_path", lambda *parts: sandbox / parts[-1])


def manifest_for(files, mode="upload", status="uploaded"):
    return {"created_at": "2026-12-15T15:23:44Z", "mode": mode, "files": [
        {"file": n, "size": len(d), "sha256": __import__("hashlib").sha256(d).hexdigest(), "status": status} for n, d in files.items()]}


FILES = {au.FILES[0]: b"events;1\n" * 5, au.FILES[1]: b"cases;1\n" * 3, au.FILES[2]: b"Date,USD\n"}


def store_with(files):
    fake = FakeContainerClient()
    s = AzureBlobStore("c", container_client=fake)
    for n, d in files.items():
        s.upload_bytes(d, n)
    return s, fake


def run(store, manifest):
    lines = []
    checks, path = av.run_verification(store, manifest, "https://acct.blob.core.windows.net", "o2c-raw-data",
                                       now=lambda: datetime(2026, 12, 15, tzinfo=timezone.utc), out=lines.append)
    return checks, path, "\n".join(lines)


def failed(checks):
    return [c.name for c in checks if not c.passed]


def test_matching_container_passes_and_report_is_written():
    s, _ = store_with(FILES)
    checks, path, text = run(s, manifest_for(FILES))
    assert failed(checks) == [] and len(checks) == 1 + 3 * 4 + 1
    md = path.read_text(encoding="utf-8")
    assert "ALL CHECKS PASSED" in md and all(n in md for n in FILES) and "No blob was downloaded" in md


def test_verification_is_read_only_and_downloads_nothing():
    s, fake = store_with(FILES)
    before = dict(fake.blobs)
    calls = []
    fake_download, fake_upload, fake_delete = fake.download_blob, fake.upload_blob, fake.delete_blob
    fake.download_blob = lambda *a, **k: calls.append("download")
    fake.upload_blob = lambda *a, **k: calls.append("upload")
    fake.delete_blob = lambda *a, **k: calls.append("delete")
    run(s, manifest_for(FILES))
    assert calls == [] and fake.blobs == before


@pytest.mark.parametrize("breakage,failing", [
    (lambda f, m: f.pop(au.FILES[1]), f"{au.FILES[1]}: present in the container"),
    (lambda f, m: f.__setitem__(au.FILES[0], (b"short", {"sha256": "x"})), f"{au.FILES[0]}: size matches manifest"),
    (lambda f, m: f.__setitem__(au.FILES[2], (f[au.FILES[2]][0], {"sha256": "0" * 64})), f"{au.FILES[2]}: SHA-256 matches manifest"),
    (lambda f, m: f.__setitem__(au.FILES[2], (f[au.FILES[2]][0], {})), f"{au.FILES[2]}: SHA-256 matches manifest"),
    (lambda f, m: f.__setitem__("stray.txt", (b"x", {})), "no unexpected files in the container"),
])
def test_each_kind_of_difference_is_detected(breakage, failing):
    s, fake = store_with(FILES)
    m = manifest_for(FILES)
    breakage(fake.blobs, m)
    checks, path, _ = run(s, m)
    assert failing in failed(checks) and "FAILURES PRESENT" in path.read_text(encoding="utf-8")


def test_empty_folder_marker_is_listed_but_is_not_an_unexpected_file():
    s, fake = store_with(FILES)
    fake.blobs["_connection_test"] = (b"", {"hdi_isfolder": "true"})
    checks, path, _ = run(s, manifest_for(FILES))
    assert failed(checks) == []
    assert "_connection_test/ (empty folder marker)" in path.read_text(encoding="utf-8")


def test_missing_file_does_not_crash_the_checks():
    s, fake = store_with(FILES)
    fake.blobs.clear()
    checks, _, _ = run(s, manifest_for(FILES))
    assert len(failed(checks)) == 3


def test_manifest_must_be_an_upload_record(sandbox):
    (sandbox / au.MANIFEST).write_text(json.dumps(manifest_for(FILES, mode="plan", status="planned")), encoding="utf-8")
    with pytest.raises(av.StorageError, match="not an upload record"):
        av.load_manifest()
    (sandbox / au.MANIFEST).unlink()
    with pytest.raises(av.StorageError, match="not found"):
        av.load_manifest()


def test_failed_manifest_status_fails_the_check():
    s, _ = store_with(FILES)
    checks, _, _ = run(s, manifest_for(FILES, status="failed"))
    assert failed(checks) == [f"{n}: manifest status" for n in FILES]


def test_main_refuses_when_backend_is_not_azure(monkeypatch, capsys):
    monkeypatch.setenv("BLOB_BACKEND", "local_fs")
    assert av.main() == 1 and "not 'azure'" in capsys.readouterr().out


def test_main_end_to_end_with_fake_store(monkeypatch, sandbox, capsys):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_URL", "https://acct.blob.core.windows.net")
    s, _ = store_with(FILES)
    (sandbox / au.MANIFEST).write_text(json.dumps(manifest_for(FILES)), encoding="utf-8")
    monkeypatch.setattr(av, "get_blob_store", lambda st: s)
    assert av.main() == 0
    assert "AZURE STORAGE VERIFICATION PASSED" in capsys.readouterr().out and (sandbox / av.REPORT).exists()
