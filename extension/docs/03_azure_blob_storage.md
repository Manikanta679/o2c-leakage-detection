# Azure Blob Storage

**Author:** Manikanta Engalligi

Azure Blob Storage holds a verified cloud copy of the three raw CSV files. It is **not** read by the pipeline: Bronze still loads the local files in `data/raw`.

## 1. What was set up

| Item | Value |
|---|---|
| Storage account | `o2cleakagestorage26` (StorageV2, Standard_LRS, hierarchical namespace enabled) |
| Account URL | `https://o2cleakagestorage26.blob.core.windows.net` |
| Container | `o2c-raw-data` (private) |
| Sign-in | `DefaultAzureCredential` only. No account key, SAS token or connection string is used or accepted |
| Required role | **Storage Blob Data Contributor** on the storage account, for the signed-in identity |

The Owner or Contributor role on the account is not enough: blob data access needs a *data* role such as Storage Blob Data Contributor.

## 2. Authentication

`DefaultAzureCredential` tries several login sources in order: environment variables, managed identity, the shared token cache, Visual Studio Code, Azure CLI, Azure PowerShell and Azure Developer CLI. Azure CLI (`az login`) is **not** installed or required on this machine.

When `AZURE_INTERACTIVE_BROWSER_LOGIN=true`, the credential may also open a browser sign-in window. That is how the project signs in. It prompts on each run, so keep it `false` for unattended runs.

The credential and the SDK client are created on first use, never when the program starts, so merely loading the settings never signs in or connects.

## 3. Settings

In `extension/.env` (see [06_configuration_and_security.md](06_configuration_and_security.md)):

```text
AZURE_STORAGE_ACCOUNT_URL=https://o2cleakagestorage26.blob.core.windows.net
AZURE_RAW_CONTAINER=o2c-raw-data
AZURE_INTERACTIVE_BROWSER_LOGIN=true
```

The account URL must be a plain `https://` address. Values containing `?`, `@`, `;`, spaces, `AccountKey`, `SharedAccessSignature` or `sig=` are rejected.

**Important:** day-to-day, `BLOB_BACKEND` is `local_fs` so that nothing writes to Azure by accident. The three Azure commands below stop immediately, contacting nothing, unless the backend is `azure`. Switch it for one PowerShell session only:

```powershell
cd extension
$env:PYTHONPATH = "src;."
$env:BLOB_BACKEND = "azure"
```

An environment variable overrides `.env`, so `.env` itself stays on `local_fs`. Close the session (or run `Remove-Item Env:BLOB_BACKEND`) afterwards.

## 4. Commands

All commands run from `extension/` with the settings above.

### 4.1 Connection test

```powershell
.\.venv\Scripts\python -m o2c_ext.storage.azure_check
```

1. Signs in and lists the container (proves sign-in, container and read access).
2. Writes one tiny test blob `_connection_test/<random>.txt` (a timestamp and a random string, no project data).
3. Reads it back and compares SHA-256.
4. Deletes it and confirms it is gone. The blob is deleted even if a step fails.

It prints `AZURE CONNECTION TEST PASSED` or `FAILED`. It does not create the container. Because the account has a hierarchical namespace, an empty folder entry `_connection_test` remains in the container afterwards; it is a zero-byte directory marker, not a file, and is harmless.

### 4.2 Upload plan (contacts nothing)

```powershell
.\.venv\Scripts\python -m o2c_ext.storage.azure_upload
```

Without `--upload` this only reads the local files and prints the plan: names, sizes and SHA-256. It writes `reports/azure_upload_plan.json` and **never** touches the real upload record.

### 4.3 Upload (writes to Azure)

```powershell
.\.venv\Scripts\python -m o2c_ext.storage.azure_upload --upload
```

For each of the three files (blob name = file name, at the container root; local files are opened read-only):

| Situation | Result status | Action |
|---|---|---|
| No blob with that name | `uploaded` | Upload, download it again, compare size and SHA-256 |
| Blob exists with the same SHA-256 | `skipped_identical` | Nothing is written |
| Blob exists with different content | `conflict_not_overwritten` | Left untouched, exit code 1, you decide |
| Any error | `failed` | Reported, nothing overwritten |

It never overwrites, never deletes and never creates the container. It writes `reports/azure_upload_manifest.json`: mode, account, container and, per file, name, source path, size, SHA-256, status and detail. The manifest contains no secrets.

### 4.4 Verification

```powershell
.\.venv\Scripts\python -m o2c_ext.storage.azure_verify
```

Read-only. It lists the container and reads each blob's properties (name, size and the SHA-256 stored in the blob's metadata at upload time), then compares the three expected files with `reports/azure_upload_manifest.json` (and only that file; a plan file is ignored). **No file is downloaded.** It checks presence, size, SHA-256, the manifest status, and that the container holds no unexpected files (empty folder markers are listed but not counted as files). It writes `reports/azure_storage_verification.md`.

## 5. Verified result

| File | Size (bytes) | SHA-256 (first 16 characters) |
|---|---|---|
| `OTC_Events_900k.csv` | 73,543,574 | `db16fedb4fe0d25b` |
| `OTC_Cases_92k.csv` | 24,389,401 | `cc358153ad8ca0af` |
| `eurofxref-hist.csv` | 1,926,001 | `975b02563e7aed9e` |

- Upload recorded in the manifest: 2026-12-15 15:23:44 UTC, all three `uploaded` and verified by reading them back.
- Verification: 14 of 14 checks passed (2026-12-15 15:26:31 UTC). These checksums are the same ones Bronze recorded for the local files, so the cloud copies are the files the pipeline was built from.

## 6. Limits

- The checksum compared by `azure_verify` is the value stored with the blob at upload time. Azure does not recompute it, so someone with write access could set a false value. The content itself was verified once, by download and hash, during the upload.
- The connection test, upload and verification were run against the real account once each. All failure and conflict behaviour is covered by tests with a fake client only.
- Nothing reads the cloud copies back into the pipeline.
