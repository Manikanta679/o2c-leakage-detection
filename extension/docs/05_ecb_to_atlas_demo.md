# ECB-to-Atlas Demonstration

**Author:** Manikanta Engalligi

A small, safe demonstration that one real response from the public ECB API can be stored in MongoDB Atlas and read back unchanged. It is not part of the pipeline and loads no bulk or historical data.

## 1. Command

```powershell
cd extension
$env:PYTHONPATH = "src;."
.\.venv\Scripts\python -m o2c_ext.ingestion.ecb_atlas_demo
```

Needs internet access to the ECB API and to Atlas, and the Atlas setup from [04_mongodb_atlas.md](04_mongodb_atlas.md). It does not depend on `BLOB_BACKEND`.

## 2. What it does

1. **Fetch** one response with the existing `EcbClient`: dataflow `EXR`, currencies USD and GBP, the 7 days ending today (roughly 10 valid rates). The API needs no key.
2. **Validate** it with the existing `parse_exr_response` (structure, currencies, dates, numeric positive rates).
3. **Insert** ONE document into `o2c_db.ecb_exchange_rates` with `insert_one` (insert only, never replace).
4. **Read back and verify**: the stored document equals the inserted one; the stored `response` equals the fetched ECB JSON; and the rates re-parsed from the stored copy reproduce the stored checksum.

It prints `ECB TO ATLAS DEMONSTRATION PASSED` or `FAILED`. If the ECB fails or returns invalid data, nothing is written.

## 3. The document

| Field | Content |
|---|---|
| `_id` | `ecbdemo-<request key>-<UTC yyyymmddThhmmss>-<random 8 hex>`: unique on every run, so reruns never overwrite earlier records |
| `document_type` | `ecb_exchange_rate_response` |
| `purpose` | `demonstration (one response)` |
| `source`, `dataflow` | `ECB data API`, `EXR` |
| `request_key`, `request` | Stable id of the request; URL, parameters, currencies, start and end |
| `fetched_at`, `stored_at` | Retrieval time and storage time (UTC) |
| `http_status`, `content_type` | From the ECB response |
| `payload_sha256`, `content_sha256`, `payload_bytes` | Hash of the raw bytes, hash of the parsed rates (same rule as the Stage 2 ingestion), size |
| `summary` | Number of observations, first and last date per currency, invalid and missing counts |
| `response` | The original ECB JSON, untouched |

The document is a few kilobytes. It stays in Atlas afterwards: each run adds one more document. Delete extra documents in the Atlas data browser if you wish; the code never deletes anything in this collection.

## 4. How it relates to the Stage 2 ingestion

| | Stage 2 ingestion (`ingestion/fx_ingest.py`) | This demonstration |
|---|---|---|
| Range | 2021-11-17 to 2024-12-31, 8 currencies (6,408 observations) | Last 7 days, USD and GBP |
| Destination | Local document store, collection `ecb_fx_api` | Atlas, `o2c_db.ecb_exchange_rates` |
| Document id | From the request and the rates: a rerun with the same rates stores nothing new | New unique id every run |
| Used by Bronze | Yes (`bronze.fx_api`) | No |
| Matched the legacy CSV | Yes, 6,408 of 6,408 | Not compared (different, recent range) |

Both reuse the same ECB client and parser. Because the demonstration writes to a different collection, it cannot affect the pipeline.

## 5. Evidence and limits

- The real run stored and verified one real ECB document. No report file was written for it; the evidence is the command's console output.
- Tests use a fake ECB client and a fake MongoDB only, and block all network connections. They cover metadata, unique ids, insert-only behaviour, a tampered read-back, ECB failures, Atlas failures and credential secrecy.
