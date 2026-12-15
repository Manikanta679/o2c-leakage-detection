# O2C Leakage: data-platform extension

**Author:** Manikanta Engalligi

A repeatable Bronze → Data Quality → Silver → Gold pipeline (DuckDB) that rebuilds the results of the original O2C Leakage project, plus verified Azure Blob Storage and MongoDB Atlas integrations. It sits **next to** the original project and never changes it.

**Status:** complete and verified. 581 tests pass. Gold matches the original SQLite marts (77 of 77 checks; the only difference is 6,279 duplicate events removed, with no KPI change). Azure upload and verification and the Atlas connection test and ECB demonstration were run against the real services. **Azure and Atlas do not feed the pipeline**; Bronze reads local files.

## Quick start (PowerShell)

```powershell
cd extension
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env
$env:PYTHONPATH = "src;."
.\.venv\Scripts\python -m o2c_ext.run_pipeline
.\.venv\Scripts\python -m pytest -q
```

The defaults are local-first: no account, key or network is needed to run the pipeline. Keep `BLOB_BACKEND=local_fs` and `DOCSTORE_BACKEND=local_json` in `.env`; `.env` is Git-ignored and holds secrets, so never share it.

## Documentation

Start with [docs/README.md](docs/README.md).

| Topic | Document |
|---|---|
| Business problem and purpose | [docs/01_overview.md](docs/01_overview.md) |
| Architecture diagram | [docs/02_architecture.md](docs/02_architecture.md) |
| Azure Blob Storage | [docs/03_azure_blob_storage.md](docs/03_azure_blob_storage.md) |
| MongoDB Atlas | [docs/04_mongodb_atlas.md](docs/04_mongodb_atlas.md) |
| ECB to Atlas demonstration | [docs/05_ecb_to_atlas_demo.md](docs/05_ecb_to_atlas_demo.md) |
| Configuration and security | [docs/06_configuration_and_security.md](docs/06_configuration_and_security.md) |
| Running the pipeline | [docs/07_running_the_pipeline.md](docs/07_running_the_pipeline.md) |
| Data quality and validation | [docs/08_data_quality_and_validation.md](docs/08_data_quality_and_validation.md) |
| Tests and limitations | [docs/09_testing_and_limitations.md](docs/09_testing_and_limitations.md) |
| Folder structure | [docs/10_project_structure.md](docs/10_project_structure.md) |

## Ground rules

- Only files inside `extension/` are created or changed. The original database is opened read-only.
- Credentials live only in `.env`; no command prints them.
- Cloud commands write only when you start them, and never overwrite or bulk-load.
