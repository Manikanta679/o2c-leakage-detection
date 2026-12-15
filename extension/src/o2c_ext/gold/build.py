"""Gold layer: the original O2C star schema and KPI marts, rebuilt in DuckDB from Silver.

The SQL in ``gold/sql/`` is a line-by-line port of the legacy ``sql/02_build_star.sql``,
``sql/03_metrics.sql`` and ``sql/04_o2c_timeline.sql`` (plus the FX step of
``sql/01_load_and_build.py``). Nothing new is added: same tables, same columns, same formulas.

  dimensions  dim_activity, dim_customer, dim_geography, dim_sales_org, dim_payment_term,
              dim_delivery_block, dim_product, dim_order_type, dim_calendar, dim_fx_rate
  facts       fact_event, order_stage, fact_order
  marts       mart_order_kpi, mart_leak_impact, mart_segment_region, mart_headline
  view        vw_o2c_case_timeline
  gold.build_log   what each build produced and from which Silver build

Input is Silver only, so the 6,279 quarantined duplicate events are not in Gold. Business
constants (snapshot date, cost of capital, regions, currencies ...) come from
``config/business_rules.yaml``. A build replaces the Gold tables in one transaction.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from config.settings import load_business_rules

SQL_DIR = Path(__file__).parent / "sql"
SQL_FILES = ("01_dimensions.sql", "02_facts.sql", "03_marts.sql", "04_views.sql")
TABLES = ("dim_activity", "dim_customer", "dim_geography", "dim_sales_org", "dim_payment_term",
          "dim_delivery_block", "dim_product", "dim_order_type", "dim_calendar", "dim_fx_rate",
          "fact_event", "order_stage", "fact_order",
          "mart_order_kpi", "mart_leak_impact", "mart_segment_region", "mart_headline")
FX_TABLES = {"csv": "silver.fx_rates_csv", "api": "silver.fx_rates_api"}


class GoldError(Exception):
    pass


@dataclass(frozen=True)
class BuildResult:
    build_id: str
    rows: dict[str, int]
    silver_build_id: str
    fx_source: str


def _lit(v) -> str:
    return "'" + v.replace("'", "''") + "'" if isinstance(v, str) else str(v)


def _values(rows) -> str:
    return ", ".join("(" + ", ".join(_lit(x) for x in r) + ")" for r in rows)


def _params(rules: dict, fx_source: str) -> dict[str, str]:
    m = rules["metrics"]
    region = [(c, r) for r, countries in rules["region_overrides"].items() for c in countries]
    return {
        "activity_values": _values((a, g, int(h)) for a, (g, h) in rules["activities"].items()),
        "payment_term_values": _values((t, d, m_) for t, (d, m_) in rules["payment_terms"].items()),
        "delivery_block_values": _values((b, int(h), c) for b, (h, c) in rules["delivery_blocks"].items()),
        "region_values": _values(region),
        "sales_org_values": _values(rules["sales_org_currency"].items()),
        "default_region": rules["default_region"],
        "calendar_start": rules["calendar"]["start"],
        "calendar_end": rules["calendar"]["end"],
        "rework_activities": ", ".join(_lit(a) for a in rules["rework_activities"]),
        "credit_hold_blocks": ", ".join(_lit(b) for b in rules["credit_hold_blocks"]),
        "billing_lag_threshold_days": str(int(m["billing_lag_threshold_days"])),
        "snapshot_date": m["snapshot_date"],
        "days_per_year": repr(float(m["days_per_year"])),
        "cost_of_capital": repr(float(m["cost_of_capital"])),
        "fx_table": FX_TABLES[fx_source],
    }


def _silver_build_id(con: duckdb.DuckDBPyConnection) -> str:
    have = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='silver'").fetchall()}
    need = {"events", "cases", "fx_rates_csv", "fx_rates_api", "build_log"}
    if not need <= have:
        raise GoldError(f"Silver tables missing {sorted(need - have)}. Run the Silver build first.")
    for t in ("events", "cases"):
        if con.execute(f"SELECT count(*) FROM silver.{t}").fetchone()[0] == 0:
            raise GoldError(f"silver.{t} is empty. Run the Bronze, quality and Silver stages first.")
    row = con.execute("SELECT build_id FROM silver.build_log ORDER BY built_at DESC, build_id DESC LIMIT 1").fetchone()
    return row[0]


def build_gold(con: duckdb.DuckDBPyConnection, fx_source: str = "csv", rules: dict | None = None,
               now=lambda: datetime.now(timezone.utc)) -> BuildResult:
    if fx_source not in FX_TABLES:
        raise GoldError(f"fx_source must be one of {tuple(FX_TABLES)}, got {fx_source!r}")
    silver_build = _silver_build_id(con)
    params = _params(rules or load_business_rules(), fx_source)
    build_id = f"gold-{now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:4]}"
    con.execute("CREATE SCHEMA IF NOT EXISTS gold")
    con.execute("""CREATE TABLE IF NOT EXISTS gold.build_log (
        build_id VARCHAR, built_at TIMESTAMP, table_name VARCHAR, row_count BIGINT,
        silver_build_id VARCHAR, fx_source VARCHAR)""")
    rows: dict[str, int] = {}
    con.begin()
    try:
        for name in SQL_FILES:
            con.execute((SQL_DIR / name).read_text(encoding="utf-8").format(**params))
        for t in TABLES:
            rows[t] = con.execute(f"SELECT count(*) FROM gold.{t}").fetchone()[0]
            con.execute("INSERT INTO gold.build_log VALUES (?,?,?,?,?,?)",
                        [build_id, now().replace(tzinfo=None), t, rows[t], silver_build, fx_source])
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return BuildResult(build_id, rows, silver_build, fx_source)
