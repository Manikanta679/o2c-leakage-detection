# Stage 7: Final end-to-end validation

**Result: PASSED.** Pipeline Bronze → Data Quality → Silver → Gold ran cleanly (from scratch and as a rerun), Gold reconciles with the legacy SQLite database, 581 of 581 tests pass, and nothing outside `extension/` changed.

## 1. Pipeline execution

| Stage | Command (`python -m ...`) | Result |
|---|---|---|
| Bronze | `o2c_ext.bronze.run --verify` | 4 sources loaded, 20 of 20 checks pass |
| Data quality | `o2c_ext.quality.run` | 15 rules, 6,279 records quarantined (all DQ03) |
| Silver | `o2c_ext.silver.run` | 27 of 27 checks pass |
| Gold | `o2c_ext.gold.run` | 77 of 77 checks pass |

Two kinds of run were made:
- **From scratch** (fresh empty DuckDB file, same code): events 900,113, cases 91,746, FX CSV 291,551 and ECB API 6,408 loaded. Quality 6,279 rejected. Silver 893,834 / 91,746 / 221,267 / 6,408. Gold `fact_order` 91,746. Silver 27 of 27 and Gold 77 of 77 checks pass. The temporary file was deleted afterwards.
- **Reruns on the real DuckDB file** (twice, all four stages, exit code 0, no failed check).

## 2. Rerun creates no duplicate records

| Table | Before reruns | After 2 reruns |
|---|---|---|
| bronze.events / cases / fx_csv / fx_api | 900,113 / 91,746 / 291,551 / 6,408 | same |
| quality.quarantine | 6,279 | 6,279 (6,279 distinct source rows) |
| silver.events / cases / fx_rates_csv / fx_rates_api | 893,834 / 91,746 / 221,267 / 6,408 | same |
| gold.fact_event / fact_order / mart_order_kpi / dim_fx_rate | 893,834 / 91,746 / 91,746 / 221,267 | same |

Bronze recorded each rerun as `duplicate_skipped` (0 rows inserted, still one `loaded` batch per source). Quality, Silver and Gold replace their output. Only the run-history tables grow (`bronze.batch_manifest`, `quality.dq_run`, `gold.build_log`); they are logs, not data.

## 3. Business figures: Gold vs legacy (read-only)

| Figure | Required | Legacy | Gold | Match |
|---|---|---|---|---|
| Orders | 91,746 | 91,746 | 91,746 | yes |
| Order value | about EUR 652.9 m | 652,887,949.61 | 652,887,949.61 | yes |
| Orders with cash (paid invoices) | n/a | 66,106 | 66,106 | yes |
| Actual DSO (days) | 44.14 | 44.14 | 44.14 | yes |
| Best possible DSO (days) | 54.48 | 54.48 | 54.48 | yes |

| Leakage category | Orders flagged | Cash locked EUR | Interest @6% EUR | Legacy = Gold |
|---|---|---|---|---|
| Billing lag | 18,915 | 1,067,276.00 | 64,036.56 | yes |
| Dispute / rework loops | 22,474 | 4,471,867.73 | 268,312.06 | yes |
| Holds | 6,482 | 1,929,989.82 | 115,799.39 | yes |
| Collection lag after terms | 56,046 | 96,879,846.53 | 5,812,790.79 | yes |

Table-by-table comparison (every legacy column, every row; details in `stage6_gold_reconciliation.md`): all 16 dimension, fact and mart tables plus the timeline view have 0 missing rows and 0 differing values (`fact_order` 91,746 rows x 37 columns, `mart_order_kpi` 91,746 x 28, `dim_fx_rate` 221,267 x 4, `mart_segment_region` 47 rows, `mart_headline` 1 row).

## 4. Impact of the 6,279 quarantined duplicate events

The legacy project keeps 900,113 events; the pipeline keeps 893,834 distinct events. A duplicate is a row identical in all five columns to an earlier row (the first stays). Removed by activity:

| Activity | Duplicates | Orders |
|---|---|---|
| Invoice Due Date | 6,076 | 5,208 |
| Create Invoice | 135 | 81 |
| Change Material in Sales Order | 50 | 49 |
| Clear Invoice | 9 | 9 |
| Issue Goods | 7 | 7 |
| Create Delivery | 2 | 2 |

What differs from legacy (verified for every order):
- `fact_event`: 6,279 fewer rows, exactly the quarantined ids; all other events identical.
- `invoice_event_count`: 135 lower in total (81 orders).
- `rework_event_count`: 50 lower in total (49 orders).

What does not differ: every timestamp (first/last per activity), days-between value, flag, EUR value, cash figure, mart total and the headline. `invoice_event_count` is displayed in `mart_order_kpi` but feeds no KPI. The existing Power BI file still contains the legacy counts.

## 5. Automated tests

**581 passed, 0 failed, 0 skipped** (about 80 s): Stage 0 safety, storage and docstore adapters, Azure and Atlas commands, ECB ingestion, Bronze, data quality, Silver, Gold (42 unit tests), the pipeline runner and the real-data reconciliation tests (Silver, Gold, DQ, Bronze). The count was 488 when this validation was first written and has grown with the cloud work (see the update at the end).

## 6. Legacy project unchanged

SHA-256 fingerprints of all 43 files outside `extension/` (excluding `.git`) were taken before the pipeline ran and again after the reruns and the full test run: **identical**. This covers `data/clean/o2c_leakage.db`, the raw CSVs in `data/raw/` (including `_inspected_not_used/`), `powerbi/O2C_Leakage.pbix` and `powerbi/model/`, `sql/`, `docs/` and `README.md`. The Stage 0 safety tests also pass (read-only SQLite access, no tracked file modified). `git status` shows only `?? extension/`; no tracked file is modified. No legacy build script was run. This validation itself made no Azure or MongoDB connection (local backends only). Nothing was committed or pushed.

## 7. Known limits

- The Azure Blob and MongoDB adapters are covered by unit tests with in-memory fakes. Their real-service checks (Azure connection test, upload and verification; Atlas connection test and ECB demonstration) are single interactive runs, recorded in the update below.
- `FX_SOURCE=api` is supported by Gold but only the CSV path is reconciled with legacy (the API covers 6,408 observations).
- Duplicate removal is the only intended difference from legacy.

## 8. Update, 2026-12-15

Since this validation was written:
- **Real-service checks were run once each:** Azure Blob Storage connection test, upload of the three raw CSV files and verification (14 of 14 checks passed, `azure_storage_verification.md`, `azure_upload_manifest.json`); MongoDB Atlas connection test and storage of one real ECB response (console output only, no report file). Azure and Atlas are verified integrations; they do not feed the pipeline, which still reads local files with `BLOB_BACKEND=local_fs` and `DOCSTORE_BACKEND=local_json`.
- **Test count is now 581 passed, 0 failed.** The pipeline was rerun (30 seconds, all 5 steps passed) and all KPI figures in sections 3 and 4 are unchanged. Sections 1 to 4 and 6 above still describe the validated results; only this section and the corrected test count and cloud statements above were edited.
- See `docs/09_testing_and_limitations.md` for what was tested against real services and what only with fakes.
