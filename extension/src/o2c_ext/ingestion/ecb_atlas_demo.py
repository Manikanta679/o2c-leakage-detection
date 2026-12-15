"""Demonstration: store ONE real ECB exchange-rate JSON response in MongoDB Atlas.

    python -m o2c_ext.ingestion.ecb_atlas_demo

Reuses the existing ECB client (``EcbClient`` / ``parse_exr_response``) and the existing MongoDB
adapter (``MongoDocStore``). Steps:
  1. fetch one small response from the public ECB API: USD and GBP, the last 7 days (about 10 rates)
  2. validate it with the existing parser
  3. insert it as ONE document into collection ``ecb_exchange_rates`` of database ``o2c_db``
     (``_id`` = ecbdemo-<request>-<UTC time>-<random>, so every run adds a new document)
  4. read it back and compare it with what was fetched
Nothing is overwritten or deleted, no bulk or historical data is loaded, and the document stays in
Atlas afterwards. ``MONGODB_URI`` comes from extension/.env and is never printed. DOCSTORE_BACKEND is
not changed: the pipeline keeps using the local document store.
"""

from __future__ import annotations

import hashlib
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone

from config.settings import ConfigError, load_settings, validate_mongo_uri
from o2c_ext.docstore.atlas_check import hint
from o2c_ext.docstore.base import DocStore, DocStoreError
from o2c_ext.docstore.mongo import MongoDocStore
from o2c_ext.ingestion.ecb_api import EcbApiError, EcbClient, parse_exr_response, request_key

COLLECTION = "ecb_exchange_rates"
DOCUMENT_TYPE = "ecb_exchange_rate_response"
CURRENCIES = ["USD", "GBP"]
WINDOW_DAYS = 7


def content_sha256(parsed) -> str:
    """Same identity rule as the Stage 2 ingestion: a hash of the parsed rates, not of the response header."""
    return hashlib.sha256(json.dumps([[r.rate_date, r.currency, r.units_per_eur] for r in parsed.rows]).encode()).hexdigest()


def build_document(fetch, parsed, rkey: str, currencies, start: str, end: str, stored_at: datetime) -> dict:
    return {
        "_id": f"ecbdemo-{rkey}-{stored_at:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}",
        "document_type": DOCUMENT_TYPE,
        "purpose": "demonstration (one response)",
        "source": "ECB data API",
        "dataflow": "EXR",
        "request_key": rkey,
        "request": {"url": fetch.url, "params": fetch.params, "currencies": sorted(currencies), "start": start, "end": end},
        "fetched_at": fetch.fetched_at,
        "stored_at": stored_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "http_status": fetch.http_status,
        "content_type": fetch.content_type,
        "payload_sha256": fetch.payload_sha256,
        "content_sha256": content_sha256(parsed),
        "payload_bytes": len(fetch.raw),
        "summary": {"observations": parsed.observations, "per_currency": parsed.per_currency,
                    "invalid_observations": parsed.invalid_observations, "missing_currencies": parsed.missing_currencies},
        "response": fetch.payload,                      # the original ECB JSON, untouched
    }


def run_demo(client, store: DocStore, now=lambda: datetime.now(timezone.utc), out=print,
             currencies=CURRENCIES, window_days=WINDOW_DAYS) -> bool:
    end = now().date()
    start = end - timedelta(days=window_days)
    start_s, end_s = start.isoformat(), end.isoformat()
    rkey = request_key(currencies, start_s, end_s)

    out(f"  1. Fetching one ECB response: {', '.join(sorted(currencies))}, {start_s} to {end_s}")
    fetch = client.fetch_exr(currencies, start_s, end_s)
    parsed = parse_exr_response(fetch.payload, currencies, start_s, end_s)
    out(f"     [PASS] HTTP {fetch.http_status}, {len(fetch.raw):,} bytes, "
        f"{parsed.observations} valid rates " + ", ".join(f"{c}: {e['first']}..{e['last']}" for c, e in parsed.per_currency.items()))

    doc = build_document(fetch, parsed, rkey, currencies, start_s, end_s, now())
    out(f"  2. Inserting ONE document into {COLLECTION}: {doc['_id']}")
    store.insert_one(COLLECTION, doc)                  # insert only: a duplicate id would raise, never overwrite
    out("     [PASS] inserted")

    out("  3. Reading it back and verifying")
    back = store.get(COLLECTION, doc["_id"])
    problems = []
    if back != json.loads(json.dumps(doc)):
        problems.append("stored document differs from the one inserted")
    if back.get("response") != fetch.payload:
        problems.append("stored response differs from the fetched ECB JSON")
    if back.get("document_type") != DOCUMENT_TYPE or back.get("source") != "ECB data API":
        problems.append("metadata missing or wrong")
    again = parse_exr_response(back.get("response", {}), currencies, start_s, end_s)
    if content_sha256(again) != back.get("content_sha256"):
        problems.append("rates parsed from the stored response do not match the stored checksum")
    for p in problems:
        out(f"     [FAIL] {p}")
    if not problems:
        out("     [PASS] stored document equals the inserted one; response equals the fetched ECB JSON; "
            "rates re-parsed from Atlas match the checksum")
    return not problems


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
    print(f"Database: {s.mongodb_database}\nCollection: {COLLECTION}\nMONGODB_URI: set (value hidden)\n"
          f"ECB API: {s.ecb_api_base_url}\n")
    try:
        ok = run_demo(EcbClient(base_url=s.ecb_api_base_url),
                      MongoDocStore(uri=s.mongodb_uri, database_name=s.mongodb_database, server_selection_timeout_ms=10_000))
    except EcbApiError as e:
        print(f"  [FAIL] ECB API: {type(e).__name__}: {e}\n  Nothing was written to Atlas.")
        ok = False
    except DocStoreError as e:
        print(f"  [FAIL] {e}{hint(str(e))}")
        ok = False
    print("\nECB TO ATLAS DEMONSTRATION PASSED" if ok else "\nECB TO ATLAS DEMONSTRATION FAILED (see the messages above)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
