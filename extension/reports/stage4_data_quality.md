# Stage 4: Data-quality report

Checked 4 Bronze sources, 1,289,818 records. **1,283,539 valid, 6,279 rejected (quarantined).**

Bronze data is unchanged. Rejected records are copied to `quality.quarantine`; `quality.<source>_valid` views show what remains.

## Totals by source

| source | Bronze batch | total | valid | rejected | % rejected |
|---|---|---|---|---|---|
| events | events-20261215T125301-db16fedb-e996 | 900,113 | 893,834 | 6,279 | 0.698% |
| cases | cases-20261215T125303-cc358153-b714 | 91,746 | 91,746 | 0 | 0.000% |
| fx_csv | fx_csv-20261215T125303-975b0256-9ce0 | 291,551 | 291,551 | 0 | 0.000% |
| fx_api | fx_api-20261215T125304-c1591c79-a1b7 | 6,408 | 6,408 | 0 | 0.000% |

## Rejection reasons by rule

| rule | source | description | records rejected |
|---|---|---|---|
| DQ01 | events | Missing sales order ID or activity | 0 |
| DQ02 | events | Timestamp missing or not a valid date-time (YYYY-MM-DD HH:MM:SS.fff) | 0 |
| DQ03 | events | Duplicate event: all five columns identical to an earlier row (first kept) | 6,279 |
| DQ04 | events | Order has no matching case record | 0 |
| DQ05 | cases | Missing sales order ID or customer | 0 |
| DQ06 | cases | Order value missing, non-numeric or negative (zero is allowed) | 0 |
| DQ07 | cases | Duplicate sales order ID (first kept) | 0 |
| DQ08 | cases | Sales org or payment term not in the business rules (cannot get currency or term days) | 0 |
| DQ09 | cases | Order has no events | 0 |
| DQ10 | fx_csv | Exchange rate present but not a positive number ('N/A' and blank mean not published and are allowed) | 0 |
| DQ11 | fx_csv | Rate date missing or not a valid date | 0 |
| DQ12 | fx_csv | Duplicate rate for the same date and currency (first kept) | 0 |
| DQ13 | fx_api | API exchange rate missing or not a positive number | 0 |
| DQ14 | fx_api | API rate date missing or not a valid date | 0 |
| DQ15 | fx_api | Duplicate API rate for the same date and currency (first kept) | 0 |

A record that fails several rules is listed under each rule but counted once in the totals above.

## Example rejected records (first per rule)

- **DQ03** (events, Bronze row 376, record `376`): Duplicate of an earlier event row
  - `{"sales_order_id":"2310370000010","activity":"Invoice Due Date","timestamp":"2024-01-12 23:59:59.000","automation":"","created_by":"","_batch_id":"events-20261215T125301-db16fedb-e996","_source_file":"data/raw/OTC_Events_900k.csv","_row_number":376,"_loaded_at":"2026-12-15 12:53:01.685902"}`

## Policy notes

- Zero order values are allowed (negative or non-numeric are rejected).
- `N/A` or blank exchange-rate cells mean 'not published'. They are not errors and are not quarantined.
- Duplicates: the first occurrence stays valid, later copies are quarantined.
- The legacy project keeps duplicate events. Quarantining them makes the event count differ from legacy; the reconciliation stage must quantify the effect on KPIs.
