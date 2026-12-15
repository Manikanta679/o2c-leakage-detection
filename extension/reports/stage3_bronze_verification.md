# Stage 3: Bronze verification

Result: **ALL CHECKS PASSED**

## Loaded batches

| source | batch | source rows | loaded rows | status |
|---|---|---|---|---|
| cases | cases-20261215T125303-cc358153-b714 | 91746 | 91746 | loaded |
| events | events-20261215T125301-db16fedb-e996 | 900113 | 900113 | loaded |
| fx_api | fx_api-20261215T125304-c1591c79-a1b7 | 6408 | 6408 | loaded |
| fx_csv | fx_csv-20261215T125303-975b0256-9ce0 | 291551 | 291551 | loaded |

## Checks

| check | expected | actual | result | detail |
|---|---|---|---|---|
| events rows == expected | 900113 | 900113 | PASS |  |
| cases rows == expected | 91746 | 91746 | PASS |  |
| ECB API observations == expected | 6408 | 6408 | PASS |  |
| events rows == legacy raw_event | 900113 | 900113 | PASS |  |
| cases rows == legacy raw_case | 91746 | 91746 | PASS |  |
| FX CSV valid rates (numeric, >0) == legacy raw_fx | 221267 | 221267 | PASS | Bronze keeps all 291551 cells incl. N/A and blanks |
| API observations equal to CSV (same date+currency) | 6408 | 6408 | PASS | of 6408 API observations |
| events: row numbers are 1..N without gaps | (1, 900113, 900113) | (1, 900113, 900113) | PASS |  |
| cases: row numbers are 1..N without gaps | (1, 91746, 91746) | (1, 91746, 91746) | PASS |  |
| fx_csv: row numbers start at 1 | 1 | 1 | PASS |  |
| fx_api: row numbers are 1..N without gaps | (1, 6408, 6408) | (1, 6408, 6408) | PASS |  |
| events: no NULL in key columns (raw values kept verbatim) | 0 | 0 | PASS |  |
| cases: no NULL in key columns (raw values kept verbatim) | 0 | 0 | PASS |  |
| batch_manifest rows == loaded rows for latest batches | True | True | PASS |  |
| events: distinct orders == cases rows | 91746 | 91746 | PASS |  |
| events with no matching case | 0 | 0 | PASS |  |
| cases with no events | 0 | 0 | PASS |  |
| events: source file unchanged since load (SHA-256) | db16fedb4fe0d25b923224144b074b4b9a20bc4ecb510ebd43ad3e63f203be06 | db16fedb4fe0d25b923224144b074b4b9a20bc4ecb510ebd43ad3e63f203be06 | PASS | data/raw/OTC_Events_900k.csv |
| cases: source file unchanged since load (SHA-256) | cc358153ad8ca0afe06e901c2073849d2b29011a1f5d55bbacef643f2c3d86bb | cc358153ad8ca0afe06e901c2073849d2b29011a1f5d55bbacef643f2c3d86bb | PASS | data/raw/OTC_Cases_92k.csv |
| fx_csv: source file unchanged since load (SHA-256) | 975b02563e7aed9ebe616c5624fe7ab12535d9e3525f8e0b479f6ef0d0149132 | 975b02563e7aed9ebe616c5624fe7ab12535d9e3525f8e0b479f6ef0d0149132 | PASS | data/raw/eurofxref-hist.csv |
