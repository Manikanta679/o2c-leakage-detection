"""Silver verification: against Bronze + quarantine, internal integrity, and the legacy data.

Legacy access is read-only and optional (``legacy`` = a connection from connect_legacy_readonly()).
"""

from __future__ import annotations

import sqlite3

import duckdb

from o2c_ext.bronze.verify import Check, latest_batch

CASE_COLS = ("sales_order_id", "business_area", "order_value", "company_code", "customer_raw", "customer_id",
             "customer_name", "customer_country", "customer_group", "delivery_block", "item_category",
             "material_group", "payment_term", "sales_org", "order_type", "kpi_on_time_delivery",
             "kpi_paid_on_time", "kpi_price_changed", "kpi_material_changed")
EVENT_TS_TEXT = "strftime(event_ts, '%Y-%m-%d %H:%M:%S.%g')"


def _one(con, sql, params=None):
    return con.execute(sql, params or []).fetchone()[0]


def _stream(cursor, size=100_000):
    while rows := cursor.fetchmany(size):
        yield from rows


def verify_silver(con: duckdb.DuckDBPyConnection, legacy: sqlite3.Connection | None = None) -> list[Check]:
    out: list[Check] = []

    def add(name, expected, actual, detail=""):
        out.append(Check(name, expected, actual, expected == actual, detail))

    batch = {s: latest_batch(con, s) for s in ("events", "cases", "fx_csv", "fx_api")}
    quarantined = lambda s: _one(con, "SELECT count(DISTINCT record_id) FROM quality.quarantine "
                                      "WHERE source_name=? AND bronze_batch_id=?", [s, batch[s]])
    bronze_n = lambda s: _one(con, f"SELECT count(*) FROM bronze.{s} WHERE _batch_id=?", [batch[s]])
    silver_n = lambda t: _one(con, f"SELECT count(*) FROM silver.{t}")
    not_published = _one(con, "SELECT count(*) FROM bronze.fx_csv WHERE _batch_id=? AND raw_value IN ('N/A','')",
                         [batch["fx_csv"]])

    # 1. Silver + quarantine (+ not-published cells) == Bronze
    for s, t, extra in (("events", "events", 0), ("cases", "cases", 0), ("fx_csv", "fx_rates_csv", not_published),
                        ("fx_api", "fx_rates_api", 0)):
        add(f"{t}: Bronze rows == Silver + quarantined" + (" + N/A cells" if extra else ""),
            bronze_n(s), silver_n(t) + quarantined(s) + extra,
            f"Silver {silver_n(t):,} + quarantined {quarantined(s):,}" + (f" + N/A {extra:,}" if extra else ""))

    # 2. Lineage points at the latest Bronze batches
    for s, t in (("events", "events"), ("cases", "cases"), ("fx_csv", "fx_rates_csv"), ("fx_api", "fx_rates_api")):
        add(f"{t}: built only from the latest Bronze batch", [batch[s]],
            [r[0] for r in con.execute(f"SELECT DISTINCT bronze_batch_id FROM silver.{t}").fetchall()])

    # 3. Key uniqueness
    add("cases: sales_order_id unique", 0, _one(con, "SELECT count(*) - count(DISTINCT sales_order_id) FROM silver.cases"))
    add("events: no duplicate events", 0, _one(con, """SELECT count(*) - (SELECT count(*) FROM (SELECT DISTINCT
        sales_order_id, activity, event_ts, automation, created_by FROM silver.events)) FROM silver.events"""))
    for t in ("fx_rates_csv", "fx_rates_api"):
        add(f"{t}: (rate_date, currency) unique", 0,
            _one(con, f"SELECT count(*) - (SELECT count(*) FROM (SELECT DISTINCT rate_date, currency FROM silver.{t})) FROM silver.{t}"))

    # 4. No NULLs in required columns
    for t, cols in (("events", ("sales_order_id", "activity", "event_ts", "event_date")),
                    ("cases", ("sales_order_id", "order_value", "customer_id", "customer_name", "customer_country",
                               "sales_org", "payment_term", "delivery_block", "business_area")),
                    ("fx_rates_csv", ("rate_date", "currency", "units_per_eur")),
                    ("fx_rates_api", ("rate_date", "currency", "units_per_eur"))):
        add(f"{t}: no NULL in {', '.join(cols)}", 0,
            _one(con, f"SELECT count(*) FROM silver.{t} WHERE " + " OR ".join(f"{c} IS NULL" for c in cols)))

    # 5. Value sanity and relationships
    add("cases: order_value >= 0", 0, _one(con, "SELECT count(*) FROM silver.cases WHERE order_value < 0"))
    add("fx rates all > 0", 0, _one(con, "SELECT (SELECT count(*) FROM silver.fx_rates_csv WHERE units_per_eur <= 0) "
                                         "+ (SELECT count(*) FROM silver.fx_rates_api WHERE units_per_eur <= 0)"))
    add("events with no case", 0, _one(con, "SELECT count(*) FROM silver.events e ANTI JOIN silver.cases c USING (sales_order_id)"))
    add("cases with no events", 0, _one(con, "SELECT count(*) FROM silver.cases c ANTI JOIN silver.events e USING (sales_order_id)"))
    add("events: no whitespace left around text", 0, _one(
        con, "SELECT count(*) FROM silver.events WHERE sales_order_id <> trim(sales_order_id) OR activity <> trim(activity)"))

    if legacy is None:
        return out

    # 6. Against the legacy tables (read-only)
    lq = lambda sql: legacy.execute(sql).fetchone()[0]
    add("cases rows == legacy raw_case", lq("SELECT count(*) FROM raw_case"), silver_n("cases"))
    add("distinct customers == legacy dim_customer", lq("SELECT count(*) FROM dim_customer"),
        _one(con, "SELECT count(DISTINCT customer_id) FROM silver.cases"))

    legacy_cases = {r[0]: r for r in legacy.execute(f"SELECT {', '.join(CASE_COLS)} FROM raw_case")}
    silver_cases = {r[0]: r for r in con.execute(f"SELECT {', '.join(CASE_COLS)} FROM silver.cases").fetchall()}
    diff = sum(1 for k, v in legacy_cases.items() if silver_cases.get(k) != v) + len(silver_cases.keys() - legacy_cases.keys())
    add("cases: every column identical to legacy raw_case (all orders)", 0, diff,
        f"{len(legacy_cases):,} legacy orders compared, {len(CASE_COLS)} columns each")

    legacy_fx = set(legacy.execute("SELECT rate_date, currency, units_per_eur FROM raw_fx"))
    silver_fx = {(str(d), c, r) for d, c, r in con.execute("SELECT rate_date, currency, units_per_eur FROM silver.fx_rates_csv").fetchall()}
    add("fx_rates_csv == legacy raw_fx (date, currency, rate)", 0, len(legacy_fx ^ silver_fx),
        f"{len(legacy_fx):,} legacy rows")

    legacy_ev = {hash(r) for r in _stream(legacy.execute(
        "SELECT sales_order_id, activity, event_ts, automation, created_by FROM raw_event"))}
    silver_ev = {hash(r) for r in _stream(con.execute(
        f"SELECT sales_order_id, activity, {EVENT_TS_TEXT}, automation, created_by FROM silver.events"))}
    q_events = quarantined("events")
    add("events: distinct legacy events == Silver events", 0, len(legacy_ev ^ silver_ev),
        f"{len(legacy_ev):,} distinct legacy events")
    add("events: legacy rows - Silver rows == quarantined duplicates", lq("SELECT count(*) FROM raw_event") - silver_n("events"),
        q_events, "the only difference to legacy is the removed duplicate copies")
    return out
