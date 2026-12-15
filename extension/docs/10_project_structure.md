# Project Structure

**Author:** Manikanta Engalligi

The extension lives in `extension/`, next to the original project. Nothing outside `extension/` is changed.

```text
O2C Leakage/                      (original project: not modified)
├── data/  sql/  docs/  powerbi/  README.md ...
└── extension/
    ├── README.md                 short entry page
    ├── requirements.txt          pinned dependencies
    ├── pytest.ini
    ├── .env                      your settings and secrets (Git-ignored, never share)
    ├── .env.example              the same settings with placeholders
    ├── .gitignore                ignores .venv, .env, lakehouse, local_cloud, quarantine_out
    ├── config/
    │   ├── settings.py           reads .env, validates, keeps paths inside extension/
    │   ├── business_rules.yaml   snapshot date, cost of capital, regions, currencies, terms
    │   └── dq_rules.yaml         the 15 data-quality rules
    ├── docs/                     this documentation (01 to 10)
    ├── src/o2c_ext/
    │   ├── run_pipeline.py       one-command runner
    │   ├── common/               read-only access to the legacy SQLite
    │   ├── storage/              blob stores and Azure commands
    │   │   ├── base.py  factory.py  local_fs.py  azure_blob.py
    │   │   └── azure_check.py  azure_upload.py  azure_verify.py
    │   ├── docstore/             document stores and the Atlas command
    │   │   ├── base.py  factory.py  local_json.py  mongo.py
    │   │   └── atlas_check.py
    │   ├── ingestion/            ECB client, ingestion, CSV comparison, Atlas demonstration
    │   │   ├── ecb_api.py  fx_ingest.py  fx_compare.py (helpers)
    │   │   └── ecb_atlas_demo.py
    │   ├── bronze/               loader.py  schema.py  verify.py  run.py
    │   ├── quality/              dq.py  report.py  run.py
    │   ├── silver/               build.py  verify.py  run.py
    │   ├── gold/                 build.py  verify.py  run.py
    │   │   └── sql/              01_dimensions  02_facts  03_marts  04_views (.sql)
    │   └── reconcile/            (reserved)
    ├── tests/
    │   ├── conftest.py           temporary folders; ignores the real .env
    │   ├── safety/               original-project and secret-safety tests
    │   ├── unit/                 adapters, commands, stages, runner (fakes)
    │   ├── integration/          real-data tests against the legacy database
    │   └── fixtures/             ECB sample and legacy baseline
    ├── reports/                  generated, tracked reports
    │   ├── stage2_fx_api_vs_csv.md  stage3_bronze_verification.md  stage4_data_quality.md
    │   ├── stage5_silver_verification.md  stage6_gold_reconciliation.md  stage7_final_validation.md
    │   ├── azure_upload_manifest.json     the real upload record (written only by --upload)
    │   ├── azure_upload_plan.json         plan runs only (not present until a plan run)
    │   └── azure_storage_verification.md
    ├── lakehouse/                o2c_extension.duckdb (Git-ignored, rebuilt by the pipeline)
    ├── local_cloud/              Git-ignored local stand-ins and test scratch
    │   ├── blob/                 local blob store
    │   ├── docstore/             local JSON documents (ecb_fx_api, bronze_manifest, ingestion_manifest)
    │   └── ingestion_manifest/   JSONL log of ECB ingestion runs
    ├── quarantine_out/           reserved for exported quarantine files (Git-ignored)
    └── pipeline/                 reserved
```

## Generated versus tracked

| Kind | Where | Git |
|---|---|---|
| Source, config, tests, docs, reports | `src/`, `config/`, `tests/`, `docs/`, `reports/` | tracked |
| Secrets and local settings | `.env`, `.venv/` | ignored |
| Generated data | `lakehouse/`, `local_cloud/`, `quarantine_out/` | ignored |

## Commands at a glance

| Task | Command (`python -m ...`, from `extension/`, with `$env:PYTHONPATH = "src;."`) |
|---|---|
| Run everything | `o2c_ext.run_pipeline` |
| Single stages | `o2c_ext.bronze.run --verify`, `quality.run`, `silver.run`, `gold.run` (prefix `o2c_ext.`) |
| Fetch ECB data locally | `o2c_ext.ingestion.fx_ingest --no-blob` |
| Compare ECB with CSV | helper functions in `ingestion/fx_compare.py` (no command; result in `reports/stage2_fx_api_vs_csv.md`) |
| Azure test, plan, upload, verify | `o2c_ext.storage.azure_check`, `azure_upload`, `azure_upload --upload`, `azure_verify` (needs `BLOB_BACKEND=azure`) |
| Atlas test | `o2c_ext.docstore.atlas_check` |
| ECB to Atlas demonstration | `o2c_ext.ingestion.ecb_atlas_demo` |
| Tests | `python -m pytest -q` |
