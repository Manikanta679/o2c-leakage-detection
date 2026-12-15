-- Gold facts. Port of the fact_event / order_stage / fact_order part of sql/02_build_star.sql
-- plus the FX step of sql/01_load_and_build.py (apply_fx).
-- Input is Silver, i.e. WITHOUT the quarantined duplicate events.

-- event_id = Bronze row number = the legacy event_id (row order of the source CSV).
CREATE OR REPLACE TABLE gold.fact_event AS
SELECT bronze_row_number AS event_id,
       sales_order_id, activity, event_ts, event_date, automation, created_by
FROM silver.events;

CREATE OR REPLACE TABLE gold.order_stage AS
SELECT
    sales_order_id,
    MIN(CASE WHEN activity = 'Create Sales Order' THEN event_ts END) AS ts_create_sales_order,
    MIN(CASE WHEN activity = 'Confirmed Delivery Date' THEN event_ts END) AS ts_confirmed_delivery,
    MIN(CASE WHEN activity = 'Issue Goods' THEN event_ts END) AS ts_issue_goods,
    MIN(CASE WHEN activity = 'Create Invoice' THEN event_ts END) AS ts_create_invoice,
    MIN(CASE WHEN activity = 'Invoice Due Date' THEN event_ts END) AS ts_invoice_due,
    MAX(CASE WHEN activity = 'Clear Invoice' THEN event_ts END) AS ts_clear_invoice,
    MIN(CASE WHEN activity = 'Deactivate Billing Block' THEN event_ts END) AS ts_deactivate_billing_block,
    MIN(CASE WHEN activity = 'Deactivate Delivery Block' THEN event_ts END) AS ts_deactivate_delivery_block,
    CAST(SUM(CASE WHEN activity IN ({rework_activities}) THEN 1 ELSE 0 END) AS INTEGER) AS rework_event_count,
    CAST(SUM(CASE WHEN activity = 'Create Invoice' THEN 1 ELSE 0 END) AS INTEGER) AS invoice_event_count
FROM gold.fact_event
GROUP BY sales_order_id;

CREATE OR REPLACE TABLE gold.fact_order AS
WITH core AS (
    SELECT
        c.sales_order_id, c.order_value, c.customer_id, c.customer_country, c.sales_org, c.company_code,
        c.business_area, c.material_group, c.item_category, c.customer_group, c.order_type,
        c.payment_term, c.delivery_block,
        c.kpi_on_time_delivery, c.kpi_paid_on_time, c.kpi_price_changed, c.kpi_material_changed,
        s.ts_create_sales_order, s.ts_confirmed_delivery, s.ts_issue_goods, s.ts_create_invoice,
        s.ts_invoice_due, s.ts_clear_invoice, s.ts_deactivate_billing_block, s.ts_deactivate_delivery_block,
        s.rework_event_count, s.invoice_event_count,
        so.currency,
        -- date used for the exchange rate: invoice date, else sales-order date
        COALESCE(CAST(s.ts_create_invoice AS DATE), CAST(s.ts_create_sales_order AS DATE)) AS fx_date,
        CASE WHEN s.ts_issue_goods IS NOT NULL
              AND (s.ts_create_invoice IS NULL
                   OR date_diff('day', CAST(s.ts_issue_goods AS DATE), CAST(s.ts_create_invoice AS DATE)) >= {billing_lag_threshold_days}
                   OR s.ts_deactivate_billing_block IS NOT NULL)
             THEN 1 ELSE 0 END AS flag_billing_lag,
        CASE WHEN c.kpi_price_changed = 'Yes' OR c.kpi_material_changed = 'Yes' OR s.rework_event_count > 0
             THEN 1 ELSE 0 END AS flag_dispute_rework,
        CASE WHEN c.delivery_block <> 'No block' OR s.ts_deactivate_delivery_block IS NOT NULL
             THEN 1 ELSE 0 END AS flag_hold,
        CASE WHEN c.delivery_block IN ({credit_hold_blocks}) THEN 1 ELSE 0 END AS flag_credit_hold,
        CAST(CASE WHEN s.ts_issue_goods IS NOT NULL AND s.ts_create_invoice IS NOT NULL
             THEN date_diff('day', CAST(s.ts_issue_goods AS DATE), CAST(s.ts_create_invoice AS DATE)) END AS DOUBLE) AS days_goods_to_invoice,
        CAST(CASE WHEN s.ts_create_invoice IS NOT NULL AND s.ts_clear_invoice IS NOT NULL
             THEN date_diff('day', CAST(s.ts_create_invoice AS DATE), CAST(s.ts_clear_invoice AS DATE)) END AS DOUBLE) AS days_invoice_to_cash,
        CAST(CASE WHEN s.ts_confirmed_delivery IS NOT NULL AND s.ts_clear_invoice IS NOT NULL
             THEN date_diff('day', CAST(s.ts_confirmed_delivery AS DATE), CAST(s.ts_clear_invoice AS DATE)) END AS DOUBLE) AS days_confirm_to_cash,
        pt.term_days AS days_best_possible
    FROM silver.cases c
    JOIN gold.order_stage s ON s.sales_order_id = c.sales_order_id
    JOIN gold.dim_sales_org so ON so.sales_org = c.sales_org
    JOIN gold.dim_payment_term pt ON pt.payment_term = c.payment_term
)
-- EUR orders keep their value. Other currencies use the latest ECB rate on or before fx_date.
SELECT k.*,
       CASE WHEN k.currency = 'EUR' THEN 1.0 ELSE r.units_per_eur END AS units_per_eur,
       CASE WHEN k.currency = 'EUR' THEN k.order_value ELSE k.order_value / r.units_per_eur END AS order_value_eur
FROM core k
ASOF LEFT JOIN gold.dim_fx_rate r
       ON k.currency = r.currency AND k.fx_date >= r.rate_date;
