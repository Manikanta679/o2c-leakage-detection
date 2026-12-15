"""MongoDB Atlas connection test: one temporary JSON document, inserted, read back, deleted.

    python -m o2c_ext.docstore.atlas_check

Reads MONGODB_URI and MONGODB_DATABASE (o2c_db) from extension/.env. The URI holds credentials and is
never printed. Steps:
  1. ping the server (sign-in and network access)
  2. insert ONE small document into collection ``connection_test`` (_id = conn-test-<random>)
  3. read it back and compare it with what was written
  4. delete that one document by its _id, and confirm the other documents in the collection are untouched
No project data is sent and nothing is bulk-loaded. The test document is deleted even if step 3 fails.
DOCSTORE_BACKEND is not changed: the pipeline keeps using the local document store.
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone

from config.settings import ConfigError, load_settings, validate_mongo_uri
from o2c_ext.docstore.base import DocStore, DocStoreError
from o2c_ext.docstore.mongo import MongoDocStore

COLLECTION = "connection_test"


def hint(message: str) -> str:
    if "ServerSelectionTimeoutError" in message:
        return " Cannot reach the cluster: check your internet connection and that your IP address is on the Atlas Network Access list."
    if "OperationFailure" in message:
        return " The server refused the request: check the database user's password and its read/write permission on this database."
    if "Configuration" in message or "InvalidURI" in message:
        return " The MONGODB_URI value is not usable (value hidden): re-copy it from Atlas."
    return ""


def run_check(store: DocStore, out=print) -> bool:
    """Run the four steps against ``store`` (must offer ping()). Returns True only if every step passed."""
    doc_id = f"conn-test-{uuid.uuid4().hex[:12]}"
    doc = {"_id": doc_id, "purpose": "o2c connection test", "nonce": uuid.uuid4().hex,
           "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    state = {"ok": True, "written": False, "before": None}

    def step(label, fn):
        try:
            detail = fn()
        except DocStoreError as e:
            out(f"  [FAIL] {label}: {e}{hint(str(e))}")
            state["ok"] = False
            return False
        out(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return True

    def write():
        state["before"] = store.count(COLLECTION)
        store.insert_one(COLLECTION, doc)
        state["written"] = True
        return f"{COLLECTION}/{doc_id}"

    def read_back():
        if store.get(COLLECTION, doc_id) != doc:
            raise DocStoreError("document read back differs from the one written")
        return "identical to what was written"

    def delete():
        store.delete(COLLECTION, doc_id)
        if store.count(COLLECTION, {"_id": doc_id}) != 0:
            raise DocStoreError(f"still present: {COLLECTION}/{doc_id}. Delete it manually in Atlas.")
        after = store.count(COLLECTION)
        if after != state["before"]:
            raise DocStoreError(f"collection count changed ({state['before']} before, {after} after)")
        return f"removed; {after} other document(s) untouched"

    try:
        if step("1. Ping the server", lambda: store.ping()):
            if step("2. Insert one temporary test document", write):
                step("3. Read it back and verify", read_back)
    finally:
        if state["written"]:
            step("4. Delete only that test document", delete)
        else:
            out("  [SKIP] 4. Delete the test document: nothing was written")
    return state["ok"]


def main() -> int:
    try:
        s = load_settings()
        if not s.mongodb_uri:
            print("STOPPED: MONGODB_URI is not set in extension/.env. Nothing was contacted.")
            return 1
        validate_mongo_uri(s.mongodb_uri)
    except ConfigError as e:
        print(f"CONFIG ERROR: {e}")
        return 1
    print(f"Database: {s.mongodb_database}\nCollection: {COLLECTION}\nMONGODB_URI: set (value hidden)\n")
    ok = run_check(MongoDocStore(uri=s.mongodb_uri, database_name=s.mongodb_database, server_selection_timeout_ms=10_000))
    print("\nATLAS CONNECTION TEST PASSED" if ok else "\nATLAS CONNECTION TEST FAILED (see the messages above)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
