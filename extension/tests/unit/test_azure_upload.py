"""Raw-file upload tests with fakes: nothing contacts Azure, source files are only read."""

from __future__ import annotations

import hashlib
import json

import pytest

from o2c_ext.storage import azure_upload as au
from o2c_ext.storage.azure_blob import AzureBlobStore
from o2c_ext.storage.local_fs import LocalFsBlobStore
from tests.unit.fakes import FakeContainerClient


@pytest.fixture
def raw(sandbox):
    d = sandbox / "raw"
    d.mkdir()
    for n, c in zip(au.FILES, (b"events;1\n" * 50, b"cases;1\n" * 20, b"Date,USD\n2024-01-02,1.1\n")):
        (d / n).write_bytes(c)
    return d


def files(raw):
    return au.local_files(raw)


def test_the_three_original_file_names():
    assert au.FILES == ("OTC_Events_900k.csv", "OTC_Cases_92k.csv", "eurofxref-hist.csv")


def test_local_facts_are_exact(raw):
    for f in files(raw):
        data = (raw / f["file"]).read_bytes()
        assert (f["size"], f["sha256"]) == (len(data), hashlib.sha256(data).hexdigest())
        assert f["blob_name"] == f["file"]                                  # original name kept


def test_missing_source_file_is_reported(raw):
    (raw / au.FILES[1]).unlink()
    with pytest.raises(au.StorageError, match="Source file not found"):
        files(raw)


def test_plan_contacts_nothing_and_changes_nothing(raw):
    before = {p.name: p.read_bytes() for p in raw.iterdir()}
    res = au.run_upload(None, files(raw), out=lambda *_: None)
    assert [r["status"] for r in res] == ["planned"] * 3
    assert {p.name: p.read_bytes() for p in raw.iterdir()} == before


def test_upload_copies_exact_bytes_and_verifies(raw):
    fake = FakeContainerClient()
    res = au.run_upload(AzureBlobStore("c", container_client=fake), files(raw), out=lambda *_: None)
    assert [r["status"] for r in res] == ["uploaded"] * 3
    for n in au.FILES:
        assert fake.blobs[n][0] == (raw / n).read_bytes()                   # same name, same bytes
        assert fake.blobs[n][1]["sha256"] == hashlib.sha256((raw / n).read_bytes()).hexdigest()


def test_identical_existing_blob_is_skipped_not_rewritten(raw):
    fake = FakeContainerClient()
    store = AzureBlobStore("c", container_client=fake)
    au.run_upload(store, files(raw), out=lambda *_: None)
    writes = []
    orig = fake.upload_blob
    fake.upload_blob = lambda *a, **k: (writes.append(a), orig(*a, **k))[1]
    res = au.run_upload(store, files(raw), out=lambda *_: None)
    assert [r["status"] for r in res] == ["skipped_identical"] * 3 and writes == []


def test_different_existing_blob_is_never_overwritten(raw):
    fake = FakeContainerClient()
    store = AzureBlobStore("c", container_client=fake)
    store.upload_bytes(b"someone else's data", au.FILES[0])
    res = au.run_upload(store, files(raw), out=lambda *_: None)
    assert [r["status"] for r in res] == ["conflict_not_overwritten", "uploaded", "uploaded"]
    assert fake.blobs[au.FILES[0]][0] == b"someone else's data"             # untouched


def test_existing_blob_without_stored_checksum_is_compared_by_content(raw):
    fake = FakeContainerClient()
    store = AzureBlobStore("c", container_client=fake)
    f = files(raw)
    fake.blobs[au.FILES[2]] = ((raw / au.FILES[2]).read_bytes(), {})        # same bytes, no sha256 metadata
    fake.blobs[au.FILES[1]] = (b"different", {})
    res = {r["file"]: r["status"] for r in au.run_upload(store, f, out=lambda *_: None)}
    assert res == {au.FILES[0]: "uploaded", au.FILES[1]: "conflict_not_overwritten", au.FILES[2]: "skipped_identical"}


def test_service_error_is_reported_per_file(raw):
    from azure.core.exceptions import ClientAuthenticationError
    fake = FakeContainerClient()
    store = AzureBlobStore("c", container_client=fake)
    store.upload_bytes(b"x", "other.txt")
    fake.fail_with = ClientAuthenticationError("no login")
    res = au.run_upload(store, files(raw), out=lambda *_: None)
    assert {r["status"] for r in res} == {"failed"} and "DefaultAzureCredential" in res[0]["detail"]


def test_corrupt_read_back_is_a_failure(raw):
    store = AzureBlobStore("c", container_client=FakeContainerClient())
    store.read_bytes = lambda name: b"corrupted"
    res = au.run_upload(store, files(raw), out=lambda *_: None)
    assert {r["status"] for r in res} == {"failed"}


def test_manifest_records_names_sizes_checksums_and_status(raw):
    res = au.run_upload(None, files(raw), out=lambda *_: None)
    path = au.write_manifest(res, "plan", "https://acct.blob.core.windows.net", "o2c-raw-data")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    finally:
        path.unlink()
    assert doc["mode"] == "plan" and doc["container"] == "o2c-raw-data"
    assert [(f["file"], f["size"], f["sha256"], f["status"]) for f in doc["files"]] == [
        (f["file"], f["size"], f["sha256"], "planned") for f in files(raw)]
    assert "path" not in doc["files"][0]


@pytest.fixture(autouse=True)
def manifest_in_sandbox(monkeypatch, sandbox):
    """Tests must never write the real reports/azure_upload_manifest.json (it is the upload record)."""
    monkeypatch.setattr(au, "output_path", lambda *parts: sandbox / parts[-1])


def test_main_default_is_plan_only_and_never_builds_a_store(monkeypatch, capsys):
    monkeypatch.setattr(au, "get_blob_store", lambda s: pytest.fail("plan mode must not build a store"))
    assert au.main([]) == 0
    out = capsys.readouterr().out
    assert "nothing is contacted" in out and out.count("[PLANNED") == 3


REAL_RECORD = '{"mode": "upload", "files": "the real upload record"}\n'


def test_plan_file_and_manifest_have_different_names():
    assert au.PLAN_FILE == "azure_upload_plan.json" and au.MANIFEST == "azure_upload_manifest.json"
    assert au.PLAN_FILE != au.MANIFEST


def test_plan_run_never_modifies_an_existing_upload_manifest(sandbox, capsys):
    manifest = sandbox / au.MANIFEST
    manifest.write_text(REAL_RECORD, encoding="utf-8")
    before = (manifest.read_bytes(), manifest.stat().st_mtime_ns)
    assert au.main([]) == 0                                              # plan mode, default
    assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == before
    plan = json.loads((sandbox / au.PLAN_FILE).read_text(encoding="utf-8"))
    assert plan["mode"] == "plan" and {f["status"] for f in plan["files"]} == {"planned"}
    assert "Plan file: reports/azure_upload_plan.json" in capsys.readouterr().out


def test_plan_run_does_not_create_an_upload_manifest(sandbox):
    assert au.main([]) == 0
    assert (sandbox / au.PLAN_FILE).exists() and not (sandbox / au.MANIFEST).exists()


def test_write_manifest_routes_by_mode(sandbox):
    res = []
    assert au.write_manifest(res, "plan", "https://a", "c").name == au.PLAN_FILE
    assert au.write_manifest(res, "upload", "https://a", "c").name == au.MANIFEST


def test_upload_run_writes_the_real_manifest_and_replaces_only_that_file(monkeypatch, sandbox, raw):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_URL", "https://acct.blob.core.windows.net")
    (sandbox / au.PLAN_FILE).write_text("older plan", encoding="utf-8")
    store = AzureBlobStore("c", container_client=FakeContainerClient())
    monkeypatch.setattr(au, "get_blob_store", lambda s: store)
    real = au.local_files
    monkeypatch.setattr(au, "local_files", lambda: real(raw))
    assert au.main(["--upload"]) == 0
    doc = json.loads((sandbox / au.MANIFEST).read_text(encoding="utf-8"))
    assert doc["mode"] == "upload" and {f["status"] for f in doc["files"]} == {"uploaded"}
    assert (sandbox / au.PLAN_FILE).read_text(encoding="utf-8") == "older plan"      # plan file untouched by an upload run


def test_verification_reads_only_the_upload_manifest(monkeypatch, sandbox):
    from o2c_ext.storage import azure_verify as av
    from o2c_ext.storage.base import StorageError
    assert av.MANIFEST == au.MANIFEST
    (sandbox / au.PLAN_FILE).write_text(json.dumps({"mode": "plan", "files": []}), encoding="utf-8")
    monkeypatch.setattr(av, "output_path", lambda *parts: sandbox / parts[-1])
    with pytest.raises(StorageError, match="not found"):                       # a plan file next to it is never used
        av.load_manifest()


def test_main_upload_refuses_a_non_azure_backend(monkeypatch, capsys, sandbox):
    monkeypatch.setenv("BLOB_BACKEND", "local_fs")
    assert au.main(["--upload"]) == 1
    assert "not 'azure'" in capsys.readouterr().out and not (sandbox / au.MANIFEST).exists()


def test_main_upload_exit_code_reflects_conflicts(monkeypatch, sandbox, raw):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_URL", "https://acct.blob.core.windows.net")
    fake = FakeContainerClient()
    store = AzureBlobStore("c", container_client=fake)
    store.upload_bytes(b"other", au.FILES[1])
    monkeypatch.setattr(au, "get_blob_store", lambda s: store)
    real = au.local_files
    monkeypatch.setattr(au, "local_files", lambda: real(raw))
    assert au.main(["--upload"]) == 1
    assert fake.blobs[au.FILES[1]][0] == b"other"
