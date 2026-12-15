"""Copy the three original raw CSV files to the Azure container, safely.

    python -m o2c_ext.storage.azure_upload             # PLAN only: reads the local files, contacts nothing
    python -m o2c_ext.storage.azure_upload --upload    # really uploads (signs in with DefaultAzureCredential)

Files (read-only, names and contents unchanged): OTC_Events_900k.csv, OTC_Cases_92k.csv, eurofxref-hist.csv
from the legacy ``data/raw`` folder. Blob name = file name, at the container root.

Per file when uploading:
  - no blob with that name        -> upload, then download it again and compare size and SHA-256
  - blob exists, same SHA-256     -> skipped (nothing is written)
  - blob exists, different SHA-256 -> NOT overwritten; reported as a conflict (exit code 1)
An --upload run writes reports/azure_upload_manifest.json (file names, sizes, checksums, status). A plan run writes
reports/azure_upload_plan.json instead and never touches the upload manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from config.settings import LEGACY_RAW_DIR, PROJECT_ROOT, load_settings, output_path
from o2c_ext.bronze.schema import CSV_SPECS, FX_CSV_FILENAME
from o2c_ext.storage.base import BlobStore, StorageError, sha256_of_file
from o2c_ext.storage.factory import get_blob_store

FILES = (CSV_SPECS["events"].filename, CSV_SPECS["cases"].filename, FX_CSV_FILENAME)
MANIFEST = "azure_upload_manifest.json"      # the real upload record: written ONLY by --upload runs
PLAN_FILE = "azure_upload_plan.json"            # plan-only runs write here, never to the upload record


def local_files(raw_dir: Path = LEGACY_RAW_DIR, names=FILES) -> list[dict]:
    """Path, size and SHA-256 of each source file (read-only)."""
    out = []
    for n in names:
        p = Path(raw_dir) / n
        if not p.is_file():
            raise StorageError(f"Source file not found: {p}")
        digest, size = sha256_of_file(p)
        try:
            shown = p.resolve().relative_to(PROJECT_ROOT).as_posix()
        except ValueError:
            shown = str(p)
        out.append({"file": n, "blob_name": n, "source": shown, "path": p, "size": size, "sha256": digest})
    return out


def _remote_sha(store: BlobStore, name: str) -> tuple[int, str]:
    info = store.info(name)
    if info.sha256:
        return info.size, info.sha256
    data = store.read_bytes(name)                      # blob without a stored checksum: hash its content
    return len(data), hashlib.sha256(data).hexdigest()


def upload_one(store: BlobStore, f: dict) -> tuple[str, str]:
    """Returns (status, detail). Never overwrites an existing blob."""
    name = f["blob_name"]
    if store.exists(name):
        size, sha = _remote_sha(store, name)
        if (size, sha) == (f["size"], f["sha256"]):
            return "skipped_identical", "blob already present with the same SHA-256"
        return "conflict_not_overwritten", f"blob exists with different content (size {size:,}, SHA-256 {sha[:12]}...); left untouched"
    store.upload_file(f["path"], name, overwrite=False)
    back = store.read_bytes(name)
    if (len(back), hashlib.sha256(back).hexdigest()) != (f["size"], f["sha256"]):
        return "failed", "uploaded blob does not match the source file when read back"
    return "uploaded", "uploaded and verified by reading it back"


def run_upload(store: BlobStore | None, files: list[dict], out=print) -> list[dict]:
    """store=None means plan only (nothing is contacted)."""
    results = []
    for f in files:
        if store is None:
            status, detail = "planned", "not uploaded (plan only)"
        else:
            try:
                status, detail = upload_one(store, f)
            except StorageError as e:
                status, detail = "failed", str(e)
        out(f"  [{status.upper():24s}] {f['file']}  {f['size']:,} bytes  sha256={f['sha256'][:16]}...  {detail}")
        results.append({**{k: v for k, v in f.items() if k != "path"}, "status": status, "detail": detail})
    return results


def write_manifest(results, mode, account_url, container, now=lambda: datetime.now(timezone.utc)) -> Path:
    path = output_path("reports", MANIFEST if mode == "upload" else PLAN_FILE)
    doc = {"created_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": mode, "account_url": account_url,
           "container": container, "files": results}
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Plan or run the raw CSV upload to Azure Blob Storage")
    ap.add_argument("--upload", action="store_true", help="really upload (default: plan only, nothing contacted)")
    args = ap.parse_args(argv)
    s = load_settings()
    try:
        files = local_files()
    except StorageError as e:
        print(f"STOPPED: {e}")
        return 1
    mode = "upload" if args.upload else "plan"
    print(f"Mode: {mode.upper()}{'' if args.upload else ' (nothing is contacted or uploaded)'}\n"
          f"Source folder : data/raw (read-only)\nAccount       : {s.azure_account_url}\nContainer     : {s.azure_raw_container}\n")
    store = None
    if args.upload:
        if s.blob_backend != "azure":
            print(f"STOPPED: BLOB_BACKEND is '{s.blob_backend}', not 'azure'. Nothing was contacted.")
            return 1
        store = get_blob_store(s)
    try:
        results = run_upload(store, files)
    except StorageError as e:
        print(f"STOPPED: {e}")
        return 1
    path = write_manifest(results, mode, s.azure_account_url, s.azure_raw_container)
    print(f"\n{'Manifest' if args.upload else 'Plan file'}: reports/{path.name}")
    bad = [r for r in results if r["status"] in ("failed", "conflict_not_overwritten")]
    if bad:
        print("UPLOAD INCOMPLETE: " + ", ".join(f"{r['file']} ({r['status']})" for r in bad))
    elif args.upload:
        print("UPLOAD COMPLETE: all files are in the container with matching checksums.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
