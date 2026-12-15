# Azure storage verification

Result: **ALL CHECKS PASSED** (14 of 14)

- Checked at: 2026-12-15 15:26:31Z
- Account: https://o2cleakagestorage26.blob.core.windows.net
- Container: `o2c-raw-data`
- Compared with: `reports/azure_upload_manifest.json` (mode `upload`, written 2026-12-15T15:23:44Z)
- Method: container listing and blob properties only (name, size, stored SHA-256). No blob was downloaded, written, overwritten or deleted.

## Blobs in the container

| blob | size (bytes) | SHA-256 (stored at upload) |
|---|---|---|
| OTC_Cases_92k.csv | 24,389,401 | cc358153ad8ca0afe06e901c2073849d2b29011a1f5d55bbacef643f2c3d86bb |
| OTC_Events_900k.csv | 73,543,574 | db16fedb4fe0d25b923224144b074b4b9a20bc4ecb510ebd43ad3e63f203be06 |
| _connection_test/ (empty folder marker) | 0 | (none) |
| eurofxref-hist.csv | 1,926,001 | 975b02563e7aed9ebe616c5624fe7ab12535d9e3525f8e0b479f6ef0d0149132 |

Folder markers are zero-byte directory entries that Azure keeps when the account has a hierarchical namespace; they are not files. `_connection_test` is what is left of the connection test's temporary blob (the test file itself was deleted, no file remains under it).

## Checks

| check | expected | actual | result | detail |
|---|---|---|---|---|
| manifest lists exactly the three expected files | ['OTC_Cases_92k.csv', 'OTC_Events_900k.csv', 'eurofxref-hist.csv'] | ['OTC_Cases_92k.csv', 'OTC_Events_900k.csv', 'eurofxref-hist.csv'] | PASS |  |
| OTC_Events_900k.csv: present in the container | True | True | PASS |  |
| OTC_Events_900k.csv: size matches manifest | 73543574 | 73543574 | PASS | 73,543,574 bytes |
| OTC_Events_900k.csv: SHA-256 matches manifest | db16fedb4fe0d25b923224144b074b4b9a20bc4ecb510ebd43ad3e63f203be06 | db16fedb4fe0d25b923224144b074b4b9a20bc4ecb510ebd43ad3e63f203be06 | PASS | from blob metadata |
| OTC_Events_900k.csv: manifest status | True | True | PASS | uploaded |
| OTC_Cases_92k.csv: present in the container | True | True | PASS |  |
| OTC_Cases_92k.csv: size matches manifest | 24389401 | 24389401 | PASS | 24,389,401 bytes |
| OTC_Cases_92k.csv: SHA-256 matches manifest | cc358153ad8ca0afe06e901c2073849d2b29011a1f5d55bbacef643f2c3d86bb | cc358153ad8ca0afe06e901c2073849d2b29011a1f5d55bbacef643f2c3d86bb | PASS | from blob metadata |
| OTC_Cases_92k.csv: manifest status | True | True | PASS | uploaded |
| eurofxref-hist.csv: present in the container | True | True | PASS |  |
| eurofxref-hist.csv: size matches manifest | 1926001 | 1926001 | PASS | 1,926,001 bytes |
| eurofxref-hist.csv: SHA-256 matches manifest | 975b02563e7aed9ebe616c5624fe7ab12535d9e3525f8e0b479f6ef0d0149132 | 975b02563e7aed9ebe616c5624fe7ab12535d9e3525f8e0b479f6ef0d0149132 | PASS | from blob metadata |
| eurofxref-hist.csv: manifest status | True | True | PASS | uploaded |
| no unexpected files in the container | [] | [] | PASS | none |

## Limits

- The SHA-256 compared here is the one stored with each blob at upload time; Azure does not recompute it. Each blob's content was verified once, by download and hash, during the upload step.
- Bronze still reads the local `data/raw` files. Nothing reads from Azure yet.
