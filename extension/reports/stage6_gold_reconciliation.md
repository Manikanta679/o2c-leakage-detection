# Stage 6: Gold layer and reconciliation with the legacy marts

Result: **ALL CHECKS PASSED** (77 of 77)
Build: `gold-20261215T164746-4384` (from Silver build `silver-20261215T164739-5517`, FX source `csv`)

## Gold tables

| table | rows |
|---|---|
| gold.dim_activity | 16 |
| gold.dim_customer | 2,663 |
| gold.dim_geography | 45 |
| gold.dim_sales_org | 17 |
| gold.dim_payment_term | 10 |
| gold.dim_delivery_block | 10 |
| gold.dim_product | 59 |
| gold.dim_order_type | 3 |
| gold.dim_calendar | 1,127 |
| gold.dim_fx_rate | 221,267 |
| gold.fact_event | 893,834 |
| gold.order_stage | 91,746 |
| gold.fact_order | 91,746 |
| gold.mart_order_kpi | 91,746 |
| gold.mart_leak_impact | 4 |
| gold.mart_segment_region | 47 |
| gold.mart_headline | 1 |

## Table by table against the legacy SQLite DB (read-only)

Every legacy column is compared for every row. The two event-count columns are compared separately (next section).

| legacy table | legacy rows | Gold rows | rows only in one side | rows with a differing value | columns compared |
|---|---|---|---|---|---|
| dim_activity | 16 | 16 | 0 | 0 | 3 |
| dim_customer | 2,663 | 2,663 | 0 | 0 | 3 |
| dim_geography | 45 | 45 | 0 | 0 | 2 |
| dim_sales_org | 17 | 17 | 0 | 0 | 3 |
| dim_payment_term | 10 | 10 | 0 | 0 | 3 |
| dim_delivery_block | 10 | 10 | 0 | 0 | 3 |
| dim_product | 59 | 59 | 0 | 0 | 2 |
| dim_order_type | 3 | 3 | 0 | 0 | 1 |
| dim_calendar | 1,127 | 1,127 | 0 | 0 | 7 |
| dim_fx_rate | 221,267 | 221,267 | 0 | 0 | 4 |
| order_stage | 91,746 | 91,746 | 0 | 0 | 9 |
| fact_order | 91,746 | 91,746 | 0 | 0 | 37 |
| vw_o2c_case_timeline | 91,746 | 91,746 | 0 | 0 | 27 |
| mart_order_kpi | 91,746 | 91,746 | 0 | 0 | 28 |
| mart_leak_impact | 4 | 4 | 0 | 0 | 7 |
| mart_segment_region | 47 | 47 | 0 | 0 | 15 |
| mart_headline | 1 | 1 | 0 | 0 | 10 |
| fact_event | 900,113 | 893,834 | 6,279 | see next section | 6 |

## Headline and leak ranking: legacy vs Gold

| leak | orders flagged (legacy / Gold) | cash locked EUR (legacy / Gold) | interest @6% EUR (legacy / Gold) |
|---|---|---|---|
| Billing lag | 18,915 / 18,915 | 1,067,276.00 / 1,067,276.00 | 64,036.56 / 64,036.56 |
| Dispute / rework loops | 22,474 / 22,474 | 4,471,867.73 / 4,471,867.73 | 268,312.06 / 268,312.06 |
| Holds (delivery / credit-style) | 6,482 / 6,482 | 1,929,989.82 / 1,929,989.82 | 115,799.39 / 115,799.39 |
| Collection lag after terms | 56,046 / 56,046 | 96,879,846.53 / 96,879,846.53 | 5,812,790.79 / 5,812,790.79 |

| headline | legacy | Gold |
|---|---|---|
| orders | 91,746 | 91,746 |
| order value EUR | 652,887,949.61 | 652,887,949.61 |
| orders with cash | 66,106 | 66,106 |
| weighted actual DSO | 44.14 | 44.14 |
| weighted best possible DSO | 54.48 | 54.48 |

## Impact of the quarantined duplicate events

The legacy project keeps 900,113 events; Gold is built from the 893,834 distinct events (the 6,279 duplicate copies are in quarantine).

| duplicate events removed, by activity | events | orders |
|---|---|---|
| Invoice Due Date | 6,076 | 5,208 |
| Create Invoice | 135 | 81 |
| Change Material in Sales Order | 50 | 49 |
| Clear Invoice | 9 | 9 |
| Issue Goods | 7 | 7 |
| Create Delivery | 2 | 2 |

What changes in Gold compared with legacy:

- `fact_event` has 6,279 fewer rows (exactly the quarantined duplicates; same event ids, same content).
- `invoice_event_count` is lower by 135 in total (81 orders): duplicated Create Invoice events are counted once.
- `rework_event_count` is lower by 50 in total (49 orders): duplicated Change Material events are counted once.
- Nothing else changes. Order timestamps use MIN/MAX per activity and a duplicate is an identical copy, so every date, days-between value, flag, EUR value, cash figure and mart total is identical to legacy. The rework flag only tests count > 0, and the original event is still there.
- `invoice_event_count` is shown in `mart_order_kpi` but is not used by any flag or KPI formula.

## All checks

| check | expected | actual | result | detail |
|---|---|---|---|---|
| fact_event rows == silver.events | 893834 | 893834 | PASS |  |
| fact_order rows == silver.cases | 91746 | 91746 | PASS |  |
| order_stage rows == orders with events | 91746 | 91746 | PASS |  |
| dim_fx_rate rows == Silver FX source | 221267 | 221267 | PASS |  |
| mart_order_kpi rows == fact_order rows | 91746 | 91746 | PASS |  |
| fact_event: event_id unique | 0 | 0 | PASS |  |
| fact_order: sales_order_id unique | 0 | 0 | PASS |  |
| order_stage: sales_order_id unique | 0 | 0 | PASS |  |
| mart_order_kpi: sales_order_id unique | 0 | 0 | PASS |  |
| dim_activity: key (activity) unique | 0 | 0 | PASS |  |
| dim_customer: key (customer_id) unique | 0 | 0 | PASS |  |
| dim_geography: key (customer_country) unique | 0 | 0 | PASS |  |
| dim_sales_org: key (sales_org) unique | 0 | 0 | PASS |  |
| dim_payment_term: key (payment_term) unique | 0 | 0 | PASS |  |
| dim_delivery_block: key (delivery_block) unique | 0 | 0 | PASS |  |
| dim_product: key (business_area, material_group) unique | 0 | 0 | PASS |  |
| dim_order_type: key (order_type) unique | 0 | 0 | PASS |  |
| dim_calendar: key (date) unique | 0 | 0 | PASS |  |
| dim_fx_rate: key (rate_date, currency) unique | 0 | 0 | PASS |  |
| orphans: fact_event -> fact_order | 0 | 0 | PASS |  |
| orphans: fact_event -> dim_activity | 0 | 0 | PASS |  |
| orphans: fact_order -> order_stage | 0 | 0 | PASS |  |
| orphans: fact_order -> dim_customer | 0 | 0 | PASS |  |
| orphans: fact_order -> dim_geography | 0 | 0 | PASS |  |
| orphans: fact_order -> dim_sales_org | 0 | 0 | PASS |  |
| orphans: fact_order -> dim_payment_term | 0 | 0 | PASS |  |
| orphans: fact_order -> dim_delivery_block | 0 | 0 | PASS |  |
| orphans: fact_order -> dim_product | 0 | 0 | PASS |  |
| orphans: fact_order -> dim_order_type | 0 | 0 | PASS |  |
| fact_order: order_value_eur present for every order | 0 | 0 | PASS |  |
| mart_headline.orders == fact_order rows | 91746 | 91746 | PASS |  |
| mart_segment_region orders add up to all orders | 91746 | 91746 | PASS |  |
| mart_leak_impact rank 1 orders_flagged == sum(flag_billing_lag) | 18915 | 18915 | PASS |  |
| mart_leak_impact rank 2 orders_flagged == sum(flag_dispute_rework) | 22474 | 22474 | PASS |  |
| mart_leak_impact rank 3 orders_flagged == sum(flag_hold) | 6482 | 6482 | PASS |  |
| Gold built from the latest Silver build | silver-20261215T164739-5517 | silver-20261215T164739-5517 | PASS |  |
| dim_activity: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_activity: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 16 legacy rows / 16 Gold rows, 3 columns compared |
| dim_customer: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_customer: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 2,663 legacy rows / 2,663 Gold rows, 3 columns compared |
| dim_geography: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_geography: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 45 legacy rows / 45 Gold rows, 2 columns compared |
| dim_sales_org: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_sales_org: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 17 legacy rows / 17 Gold rows, 3 columns compared |
| dim_payment_term: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_payment_term: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 10 legacy rows / 10 Gold rows, 3 columns compared |
| dim_delivery_block: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_delivery_block: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 10 legacy rows / 10 Gold rows, 3 columns compared |
| dim_product: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_product: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 59 legacy rows / 59 Gold rows, 2 columns compared |
| dim_order_type: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_order_type: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 3 legacy rows / 3 Gold rows, 1 columns compared |
| dim_calendar: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_calendar: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 1,127 legacy rows / 1,127 Gold rows, 7 columns compared |
| dim_fx_rate: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| dim_fx_rate: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 221,267 legacy rows / 221,267 Gold rows, 4 columns compared |
| order_stage: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| order_stage: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 91,746 legacy rows / 91,746 Gold rows, 9 columns compared |
| fact_order: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| fact_order: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 91,746 legacy rows / 91,746 Gold rows, 37 columns compared |
| vw_o2c_case_timeline: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| vw_o2c_case_timeline: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 91,746 legacy rows / 91,746 Gold rows, 27 columns compared |
| mart_order_kpi: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| mart_order_kpi: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 91,746 legacy rows / 91,746 Gold rows, 28 columns compared |
| mart_leak_impact: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| mart_leak_impact: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 4 legacy rows / 4 Gold rows, 7 columns compared |
| mart_segment_region: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| mart_segment_region: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 47 legacy rows / 47 Gold rows, 15 columns compared |
| mart_headline: same columns as legacy | [] | [] | PASS | extra in Gold: [] |
| mart_headline: rows and values identical to legacy | (0, 0, 0) | (0, 0, 0) | PASS | 1 legacy rows / 1 Gold rows, 10 columns compared |
| fact_event: legacy rows - Gold rows == quarantined duplicates | 6279 | 6279 | PASS |  |
| fact_event: event ids missing from Gold are exactly the quarantined ids | 0 | 0 | PASS |  |
| fact_event: no event id in Gold that legacy does not have | 0 | 0 | PASS |  |
| fact_event: every Gold event identical to the legacy event with the same id | 0 | 0 | PASS | 893,834 events compared |
| event counts: legacy - Gold == removed duplicates, for every order | 0 | 0 | PASS | 135 duplicate Create Invoice events in 81 orders; 50 duplicate rework events in 49 orders |
| event counts: orders whose counts differ == orders with a removed duplicate of that kind | 130 | 130 | PASS |  |
| mart_order_kpi.invoice_event_count: legacy - Gold == removed duplicates | 0 | 0 | PASS |  |
