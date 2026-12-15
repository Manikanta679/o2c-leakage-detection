"""Cloud-storage verification: compare what is in the Azure container with the upload manifest.

    python -m o2c_ext.storage.azure_verify

Read-only. Signs in with DefaultAzureCredential, LISTS the container (names, sizes and the SHA-256
stored in each blob's metadata at upload time) and compares the three expected files with
reports/azure_upload_manifest.json. No blob is downloaded, written, overwritten or deleted, and the
manifest is not changed. Writes reports/azure_storage_verification.md.

The stored SHA-256 was computed from the local file before upload, and the upload step already
re-downloaded each blob and compared it. This step re-checks the container now without the data transfer.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from config.settings import load_settings, output_path
from o2c_ext.bronze.verify import Check
from o2c_ext.storage.azure_upload import FILES, MANIFEST
from o2c_ext.storage.base import BlobStore, StorageError
from o2c_ext.storage.factory import get_blob_store

REPORT = "azure_storage_verification.md"


def load_manifest() -> dict:
    path = output_path("reports", MANIFEST)
    if not path.is_file():
        raise StorageError(f"Upload manifest not found: reports/{MANIFEST}")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("mode") != "upload":
        raise StorageError(f"reports/{MANIFEST} is a '{doc.get('mode')}' record, not an upload record")
    return doc


def verify_container(blobs, manifest: dict) -> list[Check]:
    """``blobs`` = BlobInfo list of the whole container. Compares the expected files with the manifest."""
    by_name = {b.name: b for b in blobs}
    expected = {f["file"]: f for f in manifest["files"]}
    out: list[Check] = []

    def add(name, exp, act, detail=""):
        out.append(Check(name, exp, act, exp == act, detail))

    add("manifest lists exactly the three expected files", sorted(FILES), sorted(expected))
    for n in FILES:
        e, b = expected.get(n), by_name.get(n)
        add(f"{n}: present in the container", True, b is not None)
        if b is None or e is None:
            continue
        add(f"{n}: size matches manifest", e["size"], b.size, f"{b.size:,} bytes")
        add(f"{n}: SHA-256 matches manifest", e["sha256"], b.sha256,
            "from blob metadata" if b.sha256 else "no checksum stored on the blob")
        add(f"{n}: manifest status", True, e["status"] in ("uploaded", "skipped_identical"), e["status"])
    extra = sorted(n for n, b in by_name.items() if n not in FILES and not b.is_folder)
    add("no unexpected files in the container", [], extra, "none" if not extra else "unexpected: " + ", ".join(extra))
    return out


def render_report(blobs, checks, manifest, account_url, container, now) -> str:
    ok = all(c.passed for c in checks)
    L = ["# Azure storage verification", "", f"Result: **{'ALL CHECKS PASSED' if ok else 'FAILURES PRESENT'}** "
         f"({sum(c.passed for c in checks)} of {len(checks)})", "",
         f"- Checked at: {now:%Y-%m-%d %H:%M:%SZ}", f"- Account: {account_url}", f"- Container: `{container}`",
         f"- Compared with: `reports/{MANIFEST}` (mode `{manifest['mode']}`, written {manifest['created_at']})",
         "- Method: container listing and blob properties only (name, size, stored SHA-256). No blob was downloaded, "
         "written, overwritten or deleted.", "", "## Blobs in the container", "",
         "| blob | size (bytes) | SHA-256 (stored at upload) |", "|---|---|---|"]
    L += [f"| {b.name}{'/ (empty folder marker)' if b.is_folder else ''} | {b.size:,} | {b.sha256 or '(none)'} |"
          for b in blobs] or ["| (empty) | | |"]
    if any(b.is_folder for b in blobs):
        L += ["", "Folder markers are zero-byte directory entries that Azure keeps when the account has a hierarchical namespace; "
              "they are not files. `_connection_test` is what is left of the connection test's temporary blob "
              "(the test file itself was deleted, no file remains under it)."]
    L += ["", "## Checks", "", "| check | expected | actual | result | detail |", "|---|---|---|---|---|"]
    L += [f"| {c.name} | {c.expected} | {c.actual} | {'PASS' if c.passed else '**FAIL**'} | {c.detail} |" for c in checks]
    L += ["", "## Limits", "",
          "- The SHA-256 compared here is the one stored with each blob at upload time; Azure does not recompute it. "
          "Each blob's content was verified once, by download and hash, during the upload step.",
          "- Bronze still reads the local `data/raw` files. Nothing reads from Azure yet."]
    return "\n".join(L) + "\n"


def run_verification(store: BlobStore, manifest: dict, account_url: str, container: str,
                     now=lambda: datetime.now(timezone.utc), out=print):
    blobs = store.list("")
    checks = verify_container(blobs, manifest)
    for b in blobs:
        out(f"  blob: {b.name}{'/ (folder marker)' if b.is_folder else ''}  {b.size:,} bytes  sha256={(b.sha256 or '(none)')[:16]}...")
    for c in checks:
        out(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}" + ("" if c.passed else f": expected={c.expected} actual={c.actual}"))
    path = output_path("reports", REPORT)
    path.write_text(render_report(blobs, checks, manifest, account_url, container, now()), encoding="utf-8")
    return checks, path


def main() -> int:
    s = load_settings()
    if s.blob_backend != "azure":
        print(f"STOPPED: BLOB_BACKEND is '{s.blob_backend}', not 'azure'. Nothing was contacted.")
        return 1
    try:
        manifest = load_manifest()
        print(f"Account  : {s.azure_account_url}\nContainer: {s.azure_raw_container}\nMode     : read-only listing\n")
        checks, path = run_verification(get_blob_store(s), manifest, s.azure_account_url, s.azure_raw_container)
    except StorageError as e:
        print(f"STOPPED: {e}")
        return 1
    print(f"\nReport: reports/{path.name}")
    ok = all(c.passed for c in checks)
    print("AZURE STORAGE VERIFICATION PASSED" if ok else "AZURE STORAGE VERIFICATION FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
