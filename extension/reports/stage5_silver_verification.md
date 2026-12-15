# Stage 5: Silver verification

Result: **ALL CHECKS PASSED**
Build: `silver-20261215T164739-5517`

## Tables

| table | rows | built from Bronze batch |
|---|---|---|
| silver.events | 893,834 | events-20261215T125301-db16fedb-e996 |
| silver.cases | 91,746 | cases-20261215T125303-cc358153-b714 |
| silver.fx_rates_csv | 221,267 | fx_csv-20261215T125303-975b0256-9ce0 |
| silver.fx_rates_api | 6,408 | fx_api-20261215T125304-c1591c79-a1b7 |

## Checks

| check | expected | actual | result | detail |
|---|---|---|---|---|
| events: Bronze rows == Silver + quarantined | 900113 | 900113 | PASS | Silver 893,834 + quarantined 6,279 |
| cases: Bronze rows == Silver + quarantined | 91746 | 91746 | PASS | Silver 91,746 + quarantined 0 |
| fx_rates_csv: Bronze rows == Silver + quarantined + N/A cells | 291551 | 291551 | PASS | Silver 221,267 + quarantined 0 + N/A 70,284 |
| fx_rates_api: Bronze rows == Silver + quarantined | 6408 | 6408 | PASS | Silver 6,408 + quarantined 0 |
| events: built only from the latest Bronze batch | ['events-20261215T125301-db16fedb-e996'] | ['events-20261215T125301-db16fedb-e996'] | PASS |  |
| cases: built only from the latest Bronze batch | ['cases-20261215T125303-cc358153-b714'] | ['cases-20261215T125303-cc358153-b714'] | PASS |  |
| fx_rates_csv: built only from the latest Bronze batch | ['fx_csv-20261215T125303-975b0256-9ce0'] | ['fx_csv-20261215T125303-975b0256-9ce0'] | PASS |  |
| fx_rates_api: built only from the latest Bronze batch | ['fx_api-20261215T125304-c1591c79-a1b7'] | ['fx_api-20261215T125304-c1591c79-a1b7'] | PASS |  |
| cases: sales_order_id unique | 0 | 0 | PASS |  |
| events: no duplicate events | 0 | 0 | PASS |  |
| fx_rates_csv: (rate_date, currency) unique | 0 | 0 | PASS |  |
| fx_rates_api: (rate_date, currency) unique | 0 | 0 | PASS |  |
| events: no NULL in sales_order_id, activity, event_ts, event_date | 0 | 0 | PASS |  |
| cases: no NULL in sales_order_id, order_value, customer_id, customer_name, customer_country, sales_org, payment_term, delivery_block, business_area | 0 | 0 | PASS |  |
| fx_rates_csv: no NULL in rate_date, currency, units_per_eur | 0 | 0 | PASS |  |
| fx_rates_api: no NULL in rate_date, currency, units_per_eur | 0 | 0 | PASS |  |
| cases: order_value >= 0 | 0 | 0 | PASS |  |
| fx rates all > 0 | 0 | 0 | PASS |  |
| events with no case | 0 | 0 | PASS |  |
| cases with no events | 0 | 0 | PASS |  |
| events: no whitespace left around text | 0 | 0 | PASS |  |
| cases rows == legacy raw_case | 91746 | 91746 | PASS |  |
| distinct customers == legacy dim_customer | 2663 | 2663 | PASS |  |
| cases: every column identical to legacy raw_case (all orders) | 0 | 0 | PASS | 91,746 legacy orders compared, 19 columns each |
| fx_rates_csv == legacy raw_fx (date, currency, rate) | 0 | 0 | PASS | 221,267 legacy rows |
| events: distinct legacy events == Silver events | 0 | 0 | PASS | 893,834 distinct legacy events |
| events: legacy rows - Silver rows == quarantined duplicates | 6279 | 6279 | PASS | the only difference to legacy is the removed duplicate copies |
