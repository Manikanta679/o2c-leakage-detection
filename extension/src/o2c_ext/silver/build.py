"""Silver layer: typed, trimmed, conformed tables built from the NON-quarantined Bronze records.

Inputs are the ``quality.*_valid`` views (latest Bronze batch minus quarantine), so the quality
checks must have been run on the latest batches first. Bronze and quarantine are only read.

Silver tables are derived and fully rebuildable: a build replaces them in one transaction.

  silver.events        one row per distinct event; text trimmed, timestamp typed, blank -> NULL
  silver.cases         one row per order; value typed, customer id/name parsed (legacy rule)
  silver.fx_rates_csv  ECB CSV rates as typed rows; 'N/A' / blank cells (not published) dropped
  silver.fx_rates_api  ECB API rates, typed
  silver.build_log     what each build produced, and from which Bronze batches

Not here (Gold): currency/EUR conversion, regions, dimensions, flags, KPIs.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import duckdb

from o2c_ext.bronze.verify import latest_batch

SOURCES = ("events", "cases", "fx_csv", "fx_api")
_TS = "%Y-%m-%d %H:%M:%S.%f"
_CUSTOMER = r"'^(.*) - \s*([0-9]+)\s*$'"      # same rule as the legacy parse_customer()


class SilverError(Exception):
    pass


@dataclass(frozen=True)
class BuildResult:
    build_id: str
    rows: dict[str, int]
    batches: dict[str, str]


def _tables_sql() -> dict[str, str]:
    return {
        "events": f"""
            SELECT trim(sales_order_id) AS sales_order_id,
                   trim(activity) AS activity,
                   try_strptime(trim("timestamp"), '{_TS}') AS event_ts,
                   CAST(try_strptime(trim("timestamp"), '{_TS}') AS DATE) AS event_date,
                   nullif(trim(automation), '') AS automation,
                   nullif(trim(created_by), '') AS created_by,
                   _batch_id AS bronze_batch_id, _row_number AS bronze_row_number
            FROM quality.events_valid""",
        "cases": f"""
            SELECT trim(sales_order_id) AS sales_order_id,
                   trim(so_business_area) AS business_area,
                   CAST(trim(so_value) AS DOUBLE) AS order_value,
                   trim(so_company_code) AS company_code,
                   trim(so_customer) AS customer_raw,
                   CASE WHEN regexp_matches(trim(so_customer), {_CUSTOMER})
                        THEN regexp_extract(trim(so_customer), {_CUSTOMER}, 2) ELSE trim(so_customer) END AS customer_id,
                   CASE WHEN regexp_matches(trim(so_customer), {_CUSTOMER})
                        THEN trim(regexp_extract(trim(so_customer), {_CUSTOMER}, 1)) ELSE trim(so_customer) END AS customer_name,
                   trim(so_customer_country) AS customer_country,
                   trim(so_customer_group) AS customer_group,
                   trim(so_delivery_block) AS delivery_block,
                   trim(so_item_category) AS item_category,
                   trim(so_material_group) AS material_group,
                   trim(so_payment_term) AS payment_term,
                   trim(so_sales_org) AS sales_org,
                   trim(so_type) AS order_type,
                   trim(kpi_on_time_delivery) AS kpi_on_time_delivery,
                   trim(kpi_paid_on_time) AS kpi_paid_on_time,
                   trim(kpi_price_changed) AS kpi_price_changed,
                   trim(kpi_material_changed) AS kpi_material_changed,
                   _batch_id AS bronze_batch_id, _row_number AS bronze_row_number
            FROM quality.cases_valid""",
        "fx_rates_csv": """
            SELECT CAST(trim(rate_date) AS DATE) AS rate_date, trim(currency) AS currency,
                   CAST(trim(raw_value) AS DOUBLE) AS units_per_eur,
                   _batch_id AS bronze_batch_id, _row_number AS bronze_row_number
            FROM quality.fx_csv_valid WHERE raw_value NOT IN ('N/A', '')""",
        "fx_rates_api": """
            SELECT CAST(trim(rate_date) AS DATE) AS rate_date, trim(currency) AS currency,
                   units_per_eur,
                   _batch_id AS bronze_batch_id, _row_number AS bronze_row_number
            FROM quality.fx_api_valid""",
    }


def _check_ready(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    batches = {s: latest_batch(con, s) for s in SOURCES}
    missing = [s for s, b in batches.items() if b is None]
    if missing:
        raise SilverError(f"No loaded Bronze batch for {missing}. Run the Bronze build first.")
    views = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='quality'").fetchall()}
    if not {f"{s}_valid" for s in SOURCES} <= views or "dq_run" not in views:
        raise SilverError("Quality views not found. Run the data-quality checks first.")
    for s, b in batches.items():
        if con.execute("SELECT count(*) FROM quality.dq_run WHERE source_name=? AND bronze_batch_id=?",
                       [s, b]).fetchone()[0] == 0:
            raise SilverError(f"Data-quality checks have not run on the latest '{s}' batch ({b}).")
    return batches


def build_silver(con: duckdb.DuckDBPyConnection,
                 now=lambda: datetime.now(timezone.utc)) -> BuildResult:
    batches = _check_ready(con)
    build_id = f"silver-{now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:4]}"
    con.execute("CREATE SCHEMA IF NOT EXISTS silver")
    con.execute("""CREATE TABLE IF NOT EXISTS silver.build_log (
        build_id VARCHAR, built_at TIMESTAMP, table_name VARCHAR, row_count BIGINT, bronze_batch_ids VARCHAR)""")
    rows: dict[str, int] = {}
    con.begin()
    try:
        for name, select in _tables_sql().items():
            con.execute(f"CREATE OR REPLACE TABLE silver.{name} AS {select}")
            rows[name] = con.execute(f"SELECT count(*) FROM silver.{name}").fetchone()[0]
            used = {"events": ["events"], "cases": ["cases"], "fx_rates_csv": ["fx_csv"],
                    "fx_rates_api": ["fx_api"]}[name]
            con.execute("INSERT INTO silver.build_log VALUES (?,?,?,?,?)",
                        [build_id, now().replace(tzinfo=None), name, rows[name],
                         ",".join(batches[u] for u in used)])
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return BuildResult(build_id, rows, batches)
