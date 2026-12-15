-- Gold dimensions. Port of sql/02_build_star.sql to DuckDB.
-- Curly-brace placeholders are filled by build.py from config/business_rules.yaml.

CREATE OR REPLACE TABLE gold.dim_activity AS
SELECT * FROM (VALUES {activity_values}) AS t(activity, stage_group, is_happy_path);

CREATE OR REPLACE TABLE gold.dim_payment_term AS
SELECT * FROM (VALUES {payment_term_values}) AS t(payment_term, term_days, term_method);

CREATE OR REPLACE TABLE gold.dim_delivery_block AS
SELECT * FROM (VALUES {delivery_block_values}) AS t(delivery_block, is_hold, hold_class);

CREATE OR REPLACE TABLE gold.dim_customer AS
SELECT customer_id, MIN(customer_name) AS customer_name, MIN(customer_group) AS customer_group
FROM silver.cases
GROUP BY customer_id;

-- Region comes from the business rules; countries not listed are EMEA.
CREATE OR REPLACE TABLE gold.dim_geography AS
SELECT c.customer_country, COALESCE(r.region, '{default_region}') AS region
FROM (SELECT DISTINCT customer_country FROM silver.cases) c
LEFT JOIN (VALUES {region_values}) AS r(customer_country, region)
       ON r.customer_country = c.customer_country;

-- Currency comes from the business rules (the raw order has none).
CREATE OR REPLACE TABLE gold.dim_sales_org AS
SELECT o.sales_org, m.currency, CASE WHEN m.currency = 'EUR' THEN 1 ELSE 0 END AS is_eur_area
FROM (SELECT DISTINCT sales_org FROM silver.cases) o
JOIN (VALUES {sales_org_values}) AS m(sales_org, currency) ON m.sales_org = o.sales_org;

CREATE OR REPLACE TABLE gold.dim_product AS
SELECT DISTINCT business_area, material_group FROM silver.cases;

CREATE OR REPLACE TABLE gold.dim_order_type AS
SELECT DISTINCT order_type FROM silver.cases;

CREATE OR REPLACE TABLE gold.dim_fx_rate AS
SELECT rate_date, currency, units_per_eur, 1.0 / units_per_eur AS eur_per_unit
FROM {fx_table};

CREATE OR REPLACE TABLE gold.dim_calendar AS
SELECT d::DATE AS date,
       year(d) AS year,
       quarter(d) AS quarter,
       month(d) AS month,
       monthname(d) AS month_name,
       CASE WHEN isodow(d) >= 6 THEN 1 ELSE 0 END AS is_weekend,
       CASE WHEN d::DATE IN (SELECT DISTINCT rate_date FROM gold.dim_fx_rate) THEN 1 ELSE 0 END AS is_ecb_day
FROM generate_series(DATE '{calendar_start}', DATE '{calendar_end}', INTERVAL 1 DAY) AS g(d);
