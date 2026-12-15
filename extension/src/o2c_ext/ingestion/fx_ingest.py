"""Ingest ECB API exchange rates: fetch, validate, store the original JSON, record a manifest.

Storage, for every successful fetch:
  * document store (collection ``ecb_fx_api`` by default): one document holding the ORIGINAL
    response under ``response`` plus request/fetch metadata and the payload SHA-256;
  * blob store (optional): the raw response bytes at ``ecb_api/<doc_id>.json``;
  * manifest: one entry per attempt (stored / duplicate_skipped / new_version / failed) in the
    document store collection ``ingestion_manifest`` and in a local JSONL file.

Idempotency: the document id is ``exr-<request_key>-<content_sha[:12]>`` where content_sha hashes
the parsed rates (the response header differs on every call). Re-running the same request with
the same rates stores nothing new. Changed rates (an ECB revision) are stored as an additional
version; nothing is ever overwritten. The raw bytes' own hash (payload_sha256) is kept for
traceability and recorded on every attempt in the manifest.

This module does NOT feed Bronze/Silver/Gold, and FX_SOURCE stays ``csv`` by default.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from datetime import date, timedelta
from pathlib import Path

from config.settings import Settings, load_business_rules, load_settings, output_path
from o2c_ext.docstore.base import DocStore, DuplicateDocumentError
from o2c_ext.storage.base import BlobExistsError, BlobStore

from .ecb_api import (
    EcbApiError,
    EcbClient,
    ParsedRates,
    parse_exr_response,
    request_key,
)

MANIFEST_COLLECTION = "ingestion_manifest"
RAW_BLOB_PREFIX = "ecb_api/"
LOOKBACK_DAYS = 14        # extra history so weekend/holiday carry-forward has a prior rate


def default_currencies() -> list[str]:
    """Non-EUR currencies the O2C sales orgs map to (from config/business_rules.yaml)."""
    rules = load_business_rules()
    return sorted({c for c in rules["sales_org_currency"].values() if c != "EUR"})


def default_range() -> tuple[str, str]:
    cal = load_business_rules()["calendar"]
    start = date.fromisoformat(cal["start"]) - timedelta(days=LOOKBACK_DAYS)
    return start.isoformat(), str(cal["end"])


def default_manifest_path() -> Path:
    return output_path("local_cloud", "ingestion_manifest", "ecb_fx_manifest.jsonl")


def _append_manifest(entry: dict, docstore: DocStore, manifest_path: Path | None) -> None:
    docstore.insert_one(MANIFEST_COLLECTION, {**entry, "_id": entry["attempt_id"]})
    if manifest_path is not None:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with manifest_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def ingest_fx_rates(
    client: EcbClient,
    docstore: DocStore,
    currencies: list[str],
    start: str,
    end: str,
    blobstore: BlobStore | None = None,
    collection: str = "ecb_fx_api",
    manifest_path: Path | None = None,
    allow_partial: bool = False,
) -> dict:
    """Run one ingestion. Returns the manifest entry; re-raises EcbApiError after recording it."""
    rkey = request_key(currencies, start, end)            # also validates the request
    entry: dict = {
        "attempt_id": f"attempt-{uuid.uuid4().hex}",
        "source": "ECB data API",
        "dataflow": "EXR",
        "request_key": rkey,
        "currencies": sorted({c.upper() for c in currencies}),
        "start": start,
        "end": end,
        "collection": collection,
    }
    try:
        fetch = client.fetch_exr(currencies, start, end)
        entry.update(fetched_at=fetch.fetched_at, http_status=fetch.http_status,
                     payload_sha256=fetch.payload_sha256, payload_bytes=len(fetch.raw))
        parsed: ParsedRates = parse_exr_response(fetch.payload, currencies, start, end, allow_partial)
    except EcbApiError as e:
        entry.update(status="failed", error_type=type(e).__name__, error_message=str(e)[:300])
        _append_manifest(entry, docstore, manifest_path)
        raise

    # Identity of a response = its rates, not its bytes: the ECB header carries a per-response id
    # and 'prepared' timestamp, so byte hashes differ even when the data is identical.
    content_sha = hashlib.sha256(
        json.dumps([[r.rate_date, r.currency, r.units_per_eur] for r in parsed.rows]).encode()
    ).hexdigest()
    entry["content_sha256"] = content_sha
    doc_id = f"exr-{rkey}-{content_sha[:12]}"
    blob_name = f"{RAW_BLOB_PREFIX}{doc_id}.json"
    earlier = docstore.find(collection, {"request_key": rkey})
    document = {
        "_id": doc_id,
        "source": "ECB data API",
        "dataflow": "EXR",
        "request_key": rkey,
        "request": {"url": fetch.url, "params": fetch.params,
                    "currencies": entry["currencies"], "start": start, "end": end},
        "fetched_at": fetch.fetched_at,
        "http_status": fetch.http_status,
        "content_type": fetch.content_type,
        "payload_sha256": fetch.payload_sha256,
        "content_sha256": content_sha,
        "payload_bytes": len(fetch.raw),
        "summary": {"observations": parsed.observations,
                    "per_currency": parsed.per_currency,
                    "invalid_observations": parsed.invalid_observations,
                    "missing_currencies": parsed.missing_currencies},
        "response": fetch.payload,                       # the original JSON, untouched
    }
    if blobstore is not None:
        try:
            blobstore.upload_bytes(fetch.raw, blob_name)
        except BlobExistsError:
            pass                                          # identical response already archived
        document["raw_blob"] = blob_name

    try:
        docstore.insert_one(collection, document)
        status = "new_version" if earlier else "stored"
    except DuplicateDocumentError:
        status = "duplicate_skipped"
    entry.update(
        status=status, doc_id=doc_id, blob_name=document.get("raw_blob"),
        observations=parsed.observations, per_currency=parsed.per_currency,
        invalid_observations=parsed.invalid_observations,
        missing_currencies=parsed.missing_currencies,
        earlier_versions=sorted(d["_id"] for d in earlier if d["_id"] != doc_id),
    )
    _append_manifest(entry, docstore, manifest_path)
    return entry


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    s = settings or load_settings()
    d_start, d_end = default_range()
    ap = argparse.ArgumentParser(description="Ingest ECB exchange rates (JSON API) into the doc store")
    ap.add_argument("--start", default=d_start)
    ap.add_argument("--end", default=d_end)
    ap.add_argument("--currencies", nargs="+", default=default_currencies())
    ap.add_argument("--no-blob", action="store_true", help="skip the raw-response blob copy")
    ap.add_argument("--allow-partial", action="store_true")
    args = ap.parse_args(argv)

    from o2c_ext.docstore.factory import get_docstore
    from o2c_ext.storage.factory import get_blob_store

    blob = None if args.no_blob else get_blob_store(s)
    if blob is not None:
        blob.ensure_container()
    client = EcbClient(base_url=s.ecb_api_base_url)
    try:
        entry = ingest_fx_rates(
            client, get_docstore(s), args.currencies, args.start, args.end, blob,
            collection=s.mongodb_fx_collection, manifest_path=default_manifest_path(),
            allow_partial=args.allow_partial,
        )
    except EcbApiError as e:
        print(f"FAILED: {type(e).__name__}: {e}")
        return 1
    print(json.dumps({k: entry[k] for k in
                      ("status", "doc_id", "observations", "per_currency", "invalid_observations")},
                     indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
