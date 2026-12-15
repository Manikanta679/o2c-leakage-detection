# Testing and Known Limitations

**Author:** Manikanta Engalligi

## 1. Test results

Latest full run: **581 passed, 0 failed** (about 80 seconds), from `extension/`:

```powershell
$env:PYTHONPATH = "src;."
.\.venv\Scripts\python -m pytest -q
```

| Area | Tests | What is covered |
|---|---|---|
| Safety (`tests/safety`) | 24 | Read-only legacy access, no change outside `extension/`, `.env` Git-ignored, `.env.example` placeholders, defaults connect nowhere |
| Blob and document stores | 61 + 110 | Local and Azure/Mongo adapters against the same behaviour tests (fakes for the cloud ones) |
| Factories and settings | 19 | Defaults, validation, backend selection, tests ignore the real `.env` |
| Azure commands | 7 + 20 + 13 | Connection test, upload (skip, conflict, no overwrite, plan file separate from manifest), verification |
| Atlas commands | 19 + 12 | Connection test and ECB demonstration, including failures and secrecy |
| ECB ingestion | 37 + 37 + 25 | Client, parser, ingestion, comparison with the CSV |
| Bronze / DQ / Silver / Gold | 43 + 8 / 50 / 30 / 42 | Loading, rules, builds, checks |
| Pipeline runner | 7 | Order, stop on failure, final check |
| Real-data integration | 5 + 4 + 3 + 5 | Bronze, quality, Silver and Gold on the real files against the legacy database |

Tests write only to temporary folders under `local_cloud/_test_runs/`, removed afterwards. They never read `.env` and never contact Azure, Atlas or the ECB.

Reports of the verified runs are in `reports/`: `stage3_bronze_verification.md`, `stage4_data_quality.md`, `stage5_silver_verification.md`, `stage6_gold_reconciliation.md`, `stage7_final_validation.md` (with a dated update for the cloud checks) and `azure_storage_verification.md`.

## 2. Real services versus mocks

| Item | Tested against the real service | Tested with fakes only |
|---|---|---|
| Azure sign-in, container access | Yes: connection test, once | Wrong role, no sign-in, missing container, errors |
| Azure upload of the 3 CSVs | Yes: uploaded and read back, once | Skip, conflict, race and failure cases |
| Azure verification | Yes: 14 of 14, once | Missing, wrong size or checksum, extra file |
| Atlas connection test | Yes: once (console output only) | Timeouts, bad password, changed document, bad URI |
| ECB response stored in Atlas | Yes: once (console output only) | Tampered read-back, invalid ECB data, duplicate ids |
| ECB API ingestion (full range) | Yes (Stage 2: 6,408 observations equal to the CSV) | Error handling, retries, partial data |
| Pipeline Bronze to Gold | Local real data, reconciled with the legacy database | n/a |
| `DOCSTORE_BACKEND=atlas` or `local_mongo` running the pipeline | **Never** | Adapter only |
| `BLOB_BACKEND=azure` used by the ECB ingestion | **Never** | Adapter only |
| Reading Bronze input from Azure | **Not built** | n/a |

## 3. Known limitations

1. **The cloud is not part of the data flow.** Bronze reads local files. Azure holds a verified archive; Atlas holds one demonstration document type.
2. **Azure verification trusts blob metadata** for the SHA-256. Content was proven once, at upload.
3. **Real Azure and Atlas runs are single, interactive runs.** The Atlas runs left no report file.
4. **Atlas M0 free tier** is shared with limited storage and no guaranteed performance; the demonstration documents accumulate (one per run) and are never deleted by the code.
5. **Leftover cloud entries:** an empty folder entry `_connection_test` in the container and an empty `connection_test` collection in Atlas, both harmless.
6. **Azure sign-in needs a browser.** `AZURE_INTERACTIVE_BROWSER_LOGIN=true` asks for a login on every run; it is not suitable for unattended jobs (use a managed identity or a service principal for that).
7. **Gold uses the CSV exchange rates.** `FX_SOURCE=api` works but is not reconciled against the original project (the API covers 6,408 observations).
8. **The duplicate events** (6,279) make `fact_event` and two count columns differ from the original and from the existing Power BI file. No KPI differs.
9. **Power BI is not connected** to the pipeline; it still uses its own exported CSV files.
10. **Exchange rates on weekends and holidays:** the ECB publishes no rate on those days. The original rule is kept (latest ECB rate on or before the date), so a weekend or holiday date uses the previous business day's rate.
11. **Single machine, DuckDB file:** one writer at a time; there is no scheduler.
12. **Stage 2 ECB documents are local only** (`local_cloud/docstore/ecb_fx_api`, git-ignored). A fresh clone must run the ECB ingestion once before the pipeline's `fx_api` step.
