"""Azure connection test: sign-in, container access, and one tiny temporary blob.

    python -m o2c_ext.storage.azure_check

Uses the settings in extension/.env (BLOB_BACKEND=azure, AZURE_STORAGE_ACCOUNT_URL, AZURE_RAW_CONTAINER)
and signs in with DefaultAzureCredential. Steps:
  1. sign in and list the container (proves sign-in, the container and read access)
  2. write one tiny test blob (_connection_test/<random>.txt, no project data)
  3. read it back and compare the SHA-256
  4. delete it and confirm it is gone
No project file is uploaded and no other blob is touched. The test blob is deleted even if a step fails.
"""

from __future__ import annotations

import hashlib
import sys
import uuid
from datetime import datetime, timezone

from config.settings import ConfigError, load_settings
from o2c_ext.storage.base import BlobStore, StorageError
from o2c_ext.storage.factory import get_blob_store

PREFIX = "_connection_test/"


def run_check(store: BlobStore, out=print) -> bool:
    """Run the four steps against ``store``. Returns True only if every step passed."""
    name = f"{PREFIX}{uuid.uuid4().hex}.txt"
    data = f"o2c connection test {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} {uuid.uuid4().hex}".encode()
    digest = hashlib.sha256(data).hexdigest()
    written, ok = False, True

    def step(label, fn):
        nonlocal ok
        try:
            detail = fn()
        except StorageError as e:
            out(f"  [FAIL] {label}: {e}")
            ok = False
            return False
        out(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return True

    def write():
        nonlocal written
        info = store.upload_bytes(data, name)
        written = True
        return f"{name} ({info.size} bytes)"

    def read_back():
        back = store.read_bytes(name)
        if hashlib.sha256(back).hexdigest() != digest:
            raise StorageError("downloaded bytes differ from what was written")
        return f"{len(back)} bytes, SHA-256 matches"

    try:
        if step("1. Sign in and list the container", lambda: f"{len(store.list(PREFIX))} existing test blob(s)"):
            if step("2. Write a tiny test blob", write):
                step("3. Read it back and verify", read_back)
    finally:
        if written:
            def delete():
                store.delete(name)
                if store.exists(name):
                    raise StorageError(f"still present: {name}. Delete it manually in the portal.")
                return f"{name} removed"
            step("4. Delete the test blob", delete)
        else:
            out("  [SKIP] 4. Delete the test blob: nothing was written")
    return ok


def main() -> int:
    try:
        s = load_settings()
    except ConfigError as e:
        print(f"CONFIG ERROR: {e}")
        return 1
    if s.blob_backend != "azure":
        print(f"STOPPED: BLOB_BACKEND is '{s.blob_backend}', not 'azure'. Set it in extension/.env. Nothing was contacted.")
        return 1
    print(f"Storage account : {s.azure_account_url}\nContainer       : {s.azure_raw_container}\n"
          f"Sign-in         : DefaultAzureCredential (browser sign-in "
          f"{'allowed' if s.azure_interactive_browser_login else 'not allowed'})\n")
    try:
        ok = run_check(get_blob_store(s))
    except StorageError as e:                       # e.g. azure-identity missing
        print(f"  [FAIL] {e}")
        ok = False
    print("\nAZURE CONNECTION TEST PASSED" if ok else "\nAZURE CONNECTION TEST FAILED (see the messages above)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
