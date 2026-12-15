-- Port of sql/04_o2c_timeline.sql. One row = one sales order, happy-path timestamps left to right.

CREATE OR REPLACE VIEW gold.vw_o2c_case_timeline AS
SELECT
    o.sales_order_id,
    o.ts_create_sales_order, o.ts_confirmed_delivery, o.ts_issue_goods,
    o.ts_create_invoice, o.ts_invoice_due, o.ts_clear_invoice,
    CASE WHEN o.ts_create_sales_order IS NOT NULL AND o.ts_confirmed_delivery IS NOT NULL
         THEN CAST(date_diff('day', CAST(o.ts_create_sales_order AS DATE), CAST(o.ts_confirmed_delivery AS DATE)) AS DOUBLE)
    END AS days_order_to_confirm,
    o.days_goods_to_invoice, o.days_invoice_to_cash, o.days_confirm_to_cash, o.days_best_possible,
    o.ts_deactivate_delivery_block, o.ts_deactivate_billing_block,
    o.rework_event_count, o.invoice_event_count,
    o.flag_billing_lag, o.flag_dispute_rework, o.flag_hold, o.flag_credit_hold,
    o.order_value_eur, o.currency, o.customer_id, o.customer_country, o.sales_org,
    o.customer_group, o.business_area, o.payment_term, o.delivery_block
FROM gold.fact_order o;
