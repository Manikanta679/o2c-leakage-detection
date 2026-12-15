# Running the Pipeline

**Author:** Manikanta Engalligi

## 1. One command

```powershell
cd extension
$env:PYTHONPATH = "src;."
.\.venv\Scripts\python -m o2c_ext.run_pipeline
```

The runner calls the four existing stage commands in order and then compares the Gold KPIs with the verified figures. It adds no business logic.

| Step | Calls | What happens |
|---|---|---|
| 1. Bronze | `bronze.run --verify` | Loads events, cases, FX CSV and the local ECB documents into DuckDB unchanged, then verifies counts against expected figures and the legacy database |
| 2. Data quality | `quality.run` | Applies the 15 rules to the latest Bronze batches and copies failing records to quarantine |
| 3. Silver | `silver.run` | Builds typed tables from the valid records, then 27 checks |
| 4. Gold | `gold.run` | Rebuilds the original dimensions, facts, marts and view, then 77 checks against the legacy database |
| 5. Final check | built in | Compares orders, order value, DSO and the four leakage rows with the verified results |

Progress prints as `=== [n/5] <stage> ===` and `--- <stage>: OK`, ending with `PIPELINE COMPLETE`. A stage that reports a failed check or raises an error prints `PIPELINE STOPPED: stage '<name>' ...`, the later stages are skipped and the exit code is 1. Fix the cause and run the same command again.

## 2. Inputs

- `data/raw/OTC_Events_900k.csv`, `OTC_Cases_92k.csv`, `eurofxref-hist.csv` (read-only).
- The ECB documents of the Stage 2 ingestion in `local_cloud/docstore/ecb_fx_api` (one-time ECB fetch; see [05_ecb_to_atlas_demo.md](05_ecb_to_atlas_demo.md) section 4). The pipeline makes no network call.
- The legacy SQLite database, read-only, for the comparisons.

The pipeline contacts neither Azure nor MongoDB.

## 3. Rerunning

The pipeline is safe to rerun at any time (a rerun is quick because Bronze skips unchanged sources).

| Layer | On rerun |
|---|---|
| Bronze | A source whose content (SHA-256) is already loaded is recorded as `duplicate_skipped`: no rows are inserted. A changed source becomes a new batch; old batches stay |
| Data quality | Replaces the quarantine of the same Bronze batch |
| Silver, Gold | Rebuilt in one transaction, so a failed build keeps the previous result |

After repeated runs the data tables are identical (events 900,113 / cases 91,746 / FX CSV 291,551 / ECB API 6,408 in Bronze; 6,279 quarantined records; Silver 893,834 events; Gold 91,746 orders). Only the run-history tables grow: `bronze.batch_manifest`, `quality.dq_run` and `gold.build_log`.

## 4. Running one stage

Each stage can be run alone, in this order (each needs the previous one):

```powershell
.\.venv\Scripts\python -m o2c_ext.bronze.run --verify
.\.venv\Scripts\python -m o2c_ext.quality.run
.\.venv\Scripts\python -m o2c_ext.silver.run
.\.venv\Scripts\python -m o2c_ext.gold.run
```

Options: `--only events cases fx_csv fx_api` for Bronze; `--no-legacy` for Silver and Gold (skips the comparison with the legacy database); `--fx-source csv|api` for Gold (default from `FX_SOURCE`, which is `csv`).

## 5. Outputs

| Output | Location |
|---|---|
| DuckDB database (schemas `bronze`, `quality`, `silver`, `gold`) | `lakehouse/o2c_extension.duckdb` |
| Reports | `reports/stage3_bronze_verification.md`, `stage4_data_quality.md`, `stage5_silver_verification.md`, `stage6_gold_reconciliation.md` |
| Validation summary | `reports/stage7_final_validation.md` |

`lakehouse/`, `local_cloud/` and `quarantine_out/` are git-ignored; `reports/` is tracked.

## 6. Querying the results

```powershell
.\.venv\Scripts\python -c "import duckdb; c=duckdb.connect('lakehouse/o2c_extension.duckdb', read_only=True); print(c.execute('select * from gold.mart_leak_impact').fetchall())"
```

## 7. Troubleshooting

| Message | Cause and fix |
|---|---|
| `Quality views not found` / `No loaded Bronze batch` | An earlier stage has not run: use the full runner |
| `PIPELINE STOPPED: stage 'Bronze' ...` | A source file is missing or changed shape: the message names it |
| `Final check ... [FAIL]` | A KPI differs from the verified value: open `reports/stage6_gold_reconciliation.md` |
| The database file is locked | Another program (or a second run) has the DuckDB file open: close it |
