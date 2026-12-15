# Configuration and Credential Safety

**Author:** Manikanta Engalligi

## 1. Where settings come from

`config/settings.py` reads `extension/.env` (through `python-dotenv`) and the process environment. An environment variable overrides `.env`. Nothing is read from the original project. All generated output paths are forced to stay under `extension/` (`lakehouse/`, `local_cloud/`, `quarantine_out/`, `reports/`).

Setup (PowerShell, from the project root):

```powershell
cd extension
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env      # then edit .env
```

Dependencies are pinned in `requirements.txt` to the versions used for the verified test run.

## 2. Variables

| Variable | Default (no `.env`) | Allowed values | Used by |
|---|---|---|---|
| `BLOB_BACKEND` | `local_fs` | `local_fs`, `azure` | Blob store factory; the ECB ingestion's raw copy; the three Azure commands (they need `azure`) |
| `DOCSTORE_BACKEND` | `local_json` | `local_json`, `local_mongo`, `atlas` | Document store factory (Bronze manifest mirror, Bronze `fx_api` input, ECB ingestion) |
| `FX_SOURCE` | `csv` | `csv`, `api` | Gold: which rate table converts order values (csv matches the original project) |
| `AZURE_STORAGE_ACCOUNT_URL` | none | plain `https://...` URL | Azure adapter (required when `BLOB_BACKEND=azure`) |
| `AZURE_RAW_CONTAINER` | `o2c-raw-data` | container name | Azure container, and the folder name under `local_cloud/blob/` for `local_fs` |
| `AZURE_INTERACTIVE_BROWSER_LOGIN` | `false` | `true`, `false` | Lets `DefaultAzureCredential` open a browser sign-in |
| `MONGODB_URI` | none | `mongodb://` or `mongodb+srv://` | Atlas commands; required when `DOCSTORE_BACKEND` is `local_mongo` or `atlas` |
| `MONGODB_DATABASE` | `o2c_db` | database name | MongoDB adapter |
| `MONGODB_FX_COLLECTION` | `ecb_fx_api` | collection name | The ECB ingestion and Bronze `fx_api` (not the demonstration) |
| `ECB_API_BASE_URL` | `https://data-api.ecb.europa.eu/service/data` | URL | ECB client |

Defaults are local-first: with no `.env` at all, everything runs on one machine and connects nowhere. `.env.example` has the same values plus placeholders. The working `.env` of this project sets `BLOB_BACKEND=local_fs` and `DOCSTORE_BACKEND=local_json` for day-to-day use, and holds the Azure account URL and container, the browser-login switch, the MongoDB database name and `MONGODB_URI`.

The two cloud services are configured independently: Azure uses only the `AZURE_*` variables and `BLOB_BACKEND`; MongoDB uses only the `MONGODB_*` variables and `DOCSTORE_BACKEND`. Neither reads the other's settings.

## 3. Credential rules

| Rule | How it is enforced |
|---|---|
| No secrets in Git | `.env` is listed in `extension/.gitignore`; a test runs `git check-ignore` on it |
| `.env.example` holds placeholders | A test checks the MongoDB URI is a `<placeholder>` and that there is no connection string, account key or SAS token. The Azure account URL and container name are public identifiers, not secrets |
| Azure uses no key | `DefaultAzureCredential` only; account URLs with keys, SAS tokens or connection strings are rejected; `AZURE_STORAGE_CONNECTION_STRING` is ignored |
| `MONGODB_URI` is never shown | It is hidden from the settings object's printed form; scheme errors say "value hidden"; driver errors are reduced to the error type; commands print only "set (value hidden)" |
| No secrets in reports | Azure reports contain the account URL, container, file names, sizes and SHA-256 only |
| Tests never read `.env` | `tests/conftest.py` disables `.env` loading and clears cloud variables, so a test cannot reach a real service through your settings |

## 4. Safe working habits

- Keep `BLOB_BACKEND=local_fs` in `.env`. Set `azure` for one session only when running an Azure command ([03_azure_blob_storage.md](03_azure_blob_storage.md)).
- Leave `DOCSTORE_BACKEND=local_json` ([04_mongodb_atlas.md](04_mongodb_atlas.md) explains why).
- Never paste `MONGODB_URI` into chat, commits, reports or screenshots. If it was exposed, reset the database user's password in Atlas and update `.env`.
- The Atlas Network Access list controls who can connect. Keep it as narrow as practical.

## 5. Safety against changing the original project

- The original SQLite database is opened only through `common/legacy_readonly.py` (`mode=ro` plus `query_only`); tests prove writes fail and the file's bytes do not change.
- The original build scripts are never run.
- Tests check that no tracked project file is modified, that all Git changes are inside `extension/`, and that the git-ignored original files still match a fingerprint taken at the start (`tests/fixtures/legacy_baseline.json`).
- The project does not run Git commands that change the repository; committing is done manually.
