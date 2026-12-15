# Data Quality, Reconciliation and Validation

**Author:** Manikanta Engalligi

## 1. Data-quality rules

`config/dq_rules.yaml` lists 15 rules; the SQL is in `quality/dq.py` (a test checks they agree). Every rule quarantines the failing record: it is copied to `quality.quarantine` with the rule id, a reason and the original row, and Bronze is never changed. `quality.events_valid`, `cases_valid`, `fx_csv_valid` and `fx_api_valid` are views of what is not quarantined.

| Rule | Source | What is checked |
|---|---|---|
| DQ01 | events | Missing sales order ID or activity |
| DQ02 | events | Timestamp missing or not a valid date-time |
| DQ03 | events | Duplicate event: all five columns identical to an earlier row (first kept) |
| DQ04 | events | Order has no matching case record |
| DQ05 | cases | Missing sales order ID or customer |
| DQ06 | cases | Order value missing, non-numeric or negative (zero allowed) |
| DQ07 | cases | Duplicate sales order ID (first kept) |
| DQ08 | cases | Sales org or payment term not in the business rules |
| DQ09 | cases | Order has no events |
| DQ10 | FX CSV | Rate present but not a positive number (`N/A` and blank mean "not published" and are allowed) |
| DQ11 | FX CSV | Rate date missing or invalid |
| DQ12 | FX CSV | Duplicate rate for the same date and currency (first kept) |
| DQ13 | ECB API | Rate missing or not a positive number |
| DQ14 | ECB API | Rate date missing or invalid |
| DQ15 | ECB API | Duplicate rate for the same date and currency (first kept) |

**Result on the real data:** 1,289,818 records checked, 1,283,539 valid, **6,279 quarantined, all under DQ03** (duplicate events). Cases, FX CSV and ECB API records all passed.

## 2. The 6,279 duplicate events

The original project kept all 900,113 events. 6,279 of them are exact copies of an earlier row (same order, activity, timestamp, automation and user). The extension keeps the first copy and quarantines the rest.

| Duplicated activity | Duplicates | Orders |
|---|---|---|
| Invoice Due Date | 6,076 | 5,208 |
| Create Invoice | 135 | 81 |
| Change Material in Sales Order | 50 | 49 |
| Clear Invoice | 9 | 9 |
| Issue Goods | 7 | 7 |
| Create Delivery | 2 | 2 |

**Effect on the results, verified for every order against the original database:**

- `fact_event` has 6,279 fewer rows (893,834 instead of 900,113). The removed rows are exactly the quarantined ids; all other events are identical.
- `invoice_event_count` is lower by 135 in total (81 orders); `rework_event_count` is lower by 50 (49 orders).
- **Nothing else changes.** Order timestamps use the first or last occurrence of each activity, and a duplicate is an identical copy, so every date, days-between value, flag, EUR value, cash figure and mart total equals the original. The rework flag only tests "count > 0" and the original event remains. `invoice_event_count` is shown in `mart_order_kpi` but feeds no formula.
- The existing Power BI file still contains the original counts.

## 3. Verification at each layer

| Layer | Checks | Highlights |
|---|---|---|
| Bronze | 20 | Row counts equal the expected figures and the original tables; row numbers have no gaps; ECB API rates equal the CSV rates (6,408 of 6,408) |
| Data quality | 15 rules | Counts per rule; Bronze unchanged; quarantine reproducible |
| Silver | 27 | Bronze = Silver + quarantined; unique keys; no NULLs in required columns; cases and FX CSV identical to the original tables; distinct events equal the original's distinct events |
| Gold | 77 | Counts, unique keys, no orphan keys, every order has a EUR value, marts add up, and a column-by-column comparison with every original table |

## 4. Reconciliation with the original database

Every column of every row of these original tables was compared (read-only) with Gold, and **all matched** (0 missing rows, 0 differing values): the ten dimensions, `order_stage`, `fact_order` (91,746 x 37 columns), `vw_o2c_case_timeline`, `mart_order_kpi` (91,746 x 28), `mart_leak_impact`, `mart_segment_region` (47 rows) and `mart_headline`. `fact_event` and the two count columns differ only as described in section 2. The full result is in `reports/stage6_gold_reconciliation.md` and the summary in `reports/stage7_final_validation.md`.

## 5. Verified KPI results

| Figure | Value |
|---|---|
| Orders | 91,746 |
| Order value | EUR 652,887,949.61 |
| Orders with cash (paid invoices) | 66,106 |
| Weighted actual DSO | 44.14 days |
| Weighted best possible DSO (contract terms) | 54.48 days |

| Leakage category | Orders flagged | Cash locked (EUR) | Interest at 6% (EUR) |
|---|---|---|---|
| Billing lag | 18,915 | 1,067,276.00 | 64,036.56 |
| Dispute / rework loops | 22,474 | 4,471,867.73 | 268,312.06 |
| Holds | 6,482 | 1,929,989.82 | 115,799.39 |
| Collection lag after terms | 56,046 | 96,879,846.53 | 5,812,790.79 |

The pipeline's final step re-checks these 17 figures on every run. The categories overlap and must not be added together.

## 6. Currency conversion

The raw orders have no currency. The sales org gives it (business rules), and the order value is converted to EUR with the latest ECB rate on or before the invoice date (or the sales-order date if there is no invoice). EUR orders are not converted. The ECB API data (6,408 observations) equals the CSV for the same range, and Gold uses the CSV by default (`FX_SOURCE=csv`).
