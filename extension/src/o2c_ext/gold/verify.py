"""Gold verification: internal integrity, and a table-by-table comparison with the legacy SQLite DB.

Legacy access is read-only and optional (``legacy`` = a connection from connect_legacy_readonly()).

The ONLY expected difference to legacy is the removal of the quarantined duplicate events:
fact_event has fewer rows, and the two event-count columns (invoice_event_count,
rework_event_count) are lower for orders that had duplicated events. Every other column of every
table must be identical, and the count differences must equal the quarantined duplicates exactly.
"""

from __future__ import annotations

import math
import sqlite3
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

import duckdb

from config.settings import load_business_rules
from o2c_ext.bronze.verify import Check, latest_batch

COUNT_COLS = ("invoice_event_count", "rework_event_count")     # the only columns duplicates can move
TS_TEXT = "%Y-%m-%d %H:%M:%S.%g"

# (legacy name, gold name, key columns). Compared column by column.
COMPARED = (
    ("dim_activity", "dim_activity", ("activity",)),
    ("dim_customer", "dim_customer", ("customer_id",)),
    ("dim_geography", "dim_geography", ("customer_country",)),
    ("dim_sales_org", "dim_sales_org", ("sales_org",)),
    ("dim_payment_term", "dim_payment_term", ("payment_term",)),
    ("dim_delivery_block", "dim_delivery_block", ("delivery_block",)),
    ("dim_product", "dim_product", ("business_area", "material_group")),
    ("dim_order_type", "dim_order_type", ("order_type",)),
    ("dim_calendar", "dim_calendar", ("date",)),
    ("dim_fx_rate", "dim_fx_rate", ("rate_date", "currency")),
    ("order_stage", "order_stage", ("sales_order_id",)),
    ("fact_order", "fact_order", ("sales_order_id",)),
    ("vw_o2c_case_timeline", "vw_o2c_case_timeline", ("sales_order_id",)),
    ("mart_order_kpi", "mart_order_kpi", ("sales_order_id",)),
    ("mart_leak_impact", "mart_leak_impact", ("rank_hint",)),
    ("mart_segment_region", "mart_segment_region", ("region", "customer_group", "business_area")),
    ("mart_headline", "mart_headline", ()),
)
DIM_KEYS = {n: k for _, n, k in COMPARED if n.startswith("dim_")}


def _one(con, sql, params=None):
    return con.execute(sql, params or []).fetchone()[0]


def _norm(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return str(v)
    return v


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return a == b


def _gold_select(con, table: str, cols: list[str]) -> str:
    """Select the columns, rendering TIMESTAMP as the legacy text format and DATE as text."""
    types = {r[0]: r[1] for r in con.execute(f"DESCRIBE gold.{table}").fetchall()}
    parts = []
    for c in cols:
        t = types[c]
        if t == "TIMESTAMP":
            parts.append(f"strftime({c}, '{TS_TEXT}') AS {c}")
        elif t == "DATE":
            parts.append(f"CAST({c} AS VARCHAR) AS {c}")
        else:
            parts.append(c)
    return f"SELECT {', '.join(parts)} FROM gold.{table}"


def compare_table(con, legacy, legacy_name: str, gold_name: str, key: tuple[str, ...],
                  ignore: tuple[str, ...] = ()) -> dict:
    """Compare every legacy column of one table. Returns counts of missing/extra rows and cells."""
    lcols = [r[1] for r in legacy.execute(f"PRAGMA table_info({legacy_name})")]
    gcols = [r[0] for r in con.execute(f"DESCRIBE gold.{gold_name}").fetchall()]
    cols = [c for c in lcols if c in gcols and c not in ignore]
    kidx = [cols.index(k) for k in key]
    lrows = {tuple(r[i] for i in kidx): r for r in legacy.execute(f"SELECT {', '.join(cols)} FROM {legacy_name}")}
    grows = {}
    for r in con.execute(_gold_select(con, gold_name, cols)).fetchall():
        grows[tuple(_norm(r[i]) for i in kidx)] = tuple(_norm(x) for x in r)
    bad_cols: dict[str, int] = defaultdict(int)
    differing = 0
    for k, lr in lrows.items():
        gr = grows.get(k)
        if gr is None:
            continue
        bad = [cols[i] for i in range(len(cols)) if not _same(lr[i], gr[i])]
        if bad:
            differing += 1
            for c in bad:
                bad_cols[c] += 1
    return {"legacy_rows": len(lrows), "gold_rows": len(grows),
            "only_legacy": len(lrows.keys() - grows.keys()), "only_gold": len(grows.keys() - lrows.keys()),
            "differing_rows": differing, "bad_columns": dict(bad_cols),
            "missing_in_gold": sorted(set(lcols) - set(gcols)), "extra_in_gold": sorted(set(gcols) - set(lcols)),
            "compared_columns": len(cols)}


def duplicate_impact(con) -> dict:
    """Per order: how many quarantined duplicate Create Invoice / rework events were removed."""
    rework = load_business_rules()["rework_activities"]
    batch = latest_batch(con, "events")
    marks = ", ".join("?" * len(rework))
    rows = con.execute(f"""
        SELECT trim(b.sales_order_id),
               count(*) FILTER (WHERE trim(b.activity) = 'Create Invoice'),
               count(*) FILTER (WHERE trim(b.activity) IN ({marks}))
        FROM quality.quarantine z
        JOIN bronze.events b ON b._batch_id = z.bronze_batch_id AND b._row_number = z.bronze_row_number
        WHERE z.source_name = 'events' AND z.bronze_batch_id = ? AND z.rule_id = 'DQ03'
        GROUP BY 1""", [*rework, batch]).fetchall()
    return {o: (i, r) for o, i, r in rows}


def verify_gold(con: duckdb.DuckDBPyConnection, legacy: sqlite3.Connection | None = None) -> list[Check]:
    out: list[Check] = []

    def add(name, expected, actual, detail=""):
        out.append(Check(name, expected, actual, expected == actual, detail))

    n = lambda t: _one(con, f"SELECT count(*) FROM gold.{t}")

    # 1. Row counts against Silver
    add("fact_event rows == silver.events", _one(con, "SELECT count(*) FROM silver.events"), n("fact_event"))
    add("fact_order rows == silver.cases", _one(con, "SELECT count(*) FROM silver.cases"), n("fact_order"))
    add("order_stage rows == orders with events", _one(con, "SELECT count(DISTINCT sales_order_id) FROM silver.events"), n("order_stage"))
    add("dim_fx_rate rows == Silver FX source", _one(con, f"SELECT count(*) FROM {_fx_table(con)}"), n("dim_fx_rate"))
    add("mart_order_kpi rows == fact_order rows", n("fact_order"), n("mart_order_kpi"))

    # 2. Keys are unique
    add("fact_event: event_id unique", 0, _one(con, "SELECT count(*) - count(DISTINCT event_id) FROM gold.fact_event"))
    for t in ("fact_order", "order_stage", "mart_order_kpi"):
        add(f"{t}: sales_order_id unique", 0, _one(con, f"SELECT count(*) - count(DISTINCT sales_order_id) FROM gold.{t}"))
    for t, k in DIM_KEYS.items():
        add(f"{t}: key ({', '.join(k)}) unique", 0,
            _one(con, f"SELECT count(*) - (SELECT count(*) FROM (SELECT DISTINCT {', '.join(k)} FROM gold.{t})) FROM gold.{t}"))

    # 3. Relationships (no orphan keys)
    for label, sql in (
        ("fact_event -> fact_order", "SELECT count(*) FROM gold.fact_event e ANTI JOIN gold.fact_order o USING (sales_order_id)"),
        ("fact_event -> dim_activity", "SELECT count(*) FROM gold.fact_event e ANTI JOIN gold.dim_activity a USING (activity)"),
        ("fact_order -> order_stage", "SELECT count(*) FROM gold.fact_order o ANTI JOIN gold.order_stage s USING (sales_order_id)"),
        ("fact_order -> dim_customer", "SELECT count(*) FROM gold.fact_order o ANTI JOIN gold.dim_customer d USING (customer_id)"),
        ("fact_order -> dim_geography", "SELECT count(*) FROM gold.fact_order o ANTI JOIN gold.dim_geography d USING (customer_country)"),
        ("fact_order -> dim_sales_org", "SELECT count(*) FROM gold.fact_order o ANTI JOIN gold.dim_sales_org d USING (sales_org)"),
        ("fact_order -> dim_payment_term", "SELECT count(*) FROM gold.fact_order o ANTI JOIN gold.dim_payment_term d USING (payment_term)"),
        ("fact_order -> dim_delivery_block", "SELECT count(*) FROM gold.fact_order o ANTI JOIN gold.dim_delivery_block d USING (delivery_block)"),
        ("fact_order -> dim_product", "SELECT count(*) FROM gold.fact_order o ANTI JOIN gold.dim_product d USING (business_area, material_group)"),
        ("fact_order -> dim_order_type", "SELECT count(*) FROM gold.fact_order o ANTI JOIN gold.dim_order_type d USING (order_type)"),
    ):
        add(f"orphans: {label}", 0, _one(con, sql))

    # 4. Every order is converted to EUR
    add("fact_order: order_value_eur present for every order", 0,
        _one(con, "SELECT count(*) FROM gold.fact_order WHERE order_value_eur IS NULL"))

    # 5. Marts agree with the fact table
    add("mart_headline.orders == fact_order rows", n("fact_order"), _one(con, "SELECT orders FROM gold.mart_headline"))
    add("mart_segment_region orders add up to all orders", n("fact_order"), _one(con, "SELECT sum(orders) FROM gold.mart_segment_region"))
    for rank, col in ((1, "flag_billing_lag"), (2, "flag_dispute_rework"), (3, "flag_hold")):
        add(f"mart_leak_impact rank {rank} orders_flagged == sum({col})",
            _one(con, f"SELECT sum({col}) FROM gold.fact_order"),
            _one(con, "SELECT orders_flagged FROM gold.mart_leak_impact WHERE rank_hint = ?", [rank]))

    # 6. Built from the latest Silver build
    add("Gold built from the latest Silver build",
        _one(con, "SELECT build_id FROM silver.build_log ORDER BY built_at DESC, build_id DESC LIMIT 1"),
        _one(con, "SELECT DISTINCT silver_build_id FROM gold.build_log WHERE build_id = "
                  "(SELECT build_id FROM gold.build_log ORDER BY built_at DESC, build_id DESC LIMIT 1)"))

    if legacy is None:
        return out

    # 7. Legacy comparison, table by table (all columns, except the two event-count columns)
    for lname, gname, key in COMPARED:
        r = compare_table(con, legacy, lname, gname, key, ignore=COUNT_COLS)
        add(f"{gname}: same columns as legacy", [], r["missing_in_gold"], f"extra in Gold: {r['extra_in_gold']}")
        add(f"{gname}: rows and values identical to legacy", (0, 0, 0),
            (r["only_legacy"], r["only_gold"], r["differing_rows"]),
            f"{r['legacy_rows']:,} legacy rows / {r['gold_rows']:,} Gold rows, {r['compared_columns']} columns compared"
            + (f"; differing columns {r['bad_columns']}" if r["bad_columns"] else ""))

    # 8. Quarantined duplicates: where they matter and where they do not
    lq = lambda sql: legacy.execute(sql).fetchone()[0]
    dup = duplicate_impact(con)
    q_total = _one(con, "SELECT count(DISTINCT record_id) FROM quality.quarantine WHERE source_name='events' AND rule_id='DQ03'"
                        " AND bronze_batch_id = ?", [latest_batch(con, "events")])
    add("fact_event: legacy rows - Gold rows == quarantined duplicates", lq("SELECT count(*) FROM fact_event") - n("fact_event"), q_total)
    legacy_ids = {r[0] for r in legacy.execute("SELECT event_id FROM fact_event")}
    gold_ids = {r[0] for r in con.execute("SELECT event_id FROM gold.fact_event").fetchall()}
    q_ids = {int(r[0]) for r in con.execute("SELECT record_id FROM quality.quarantine WHERE source_name='events' "
                                           "AND rule_id='DQ03' AND bronze_batch_id = ?", [latest_batch(con, "events")]).fetchall()}
    add("fact_event: event ids missing from Gold are exactly the quarantined ids", 0, len((legacy_ids - gold_ids) ^ q_ids))
    add("fact_event: no event id in Gold that legacy does not have", 0, len(gold_ids - legacy_ids))
    lev = {r[0]: r[1:] for r in legacy.execute("SELECT event_id, sales_order_id, activity, event_ts, automation, created_by FROM fact_event")}
    gev = con.execute(f"SELECT event_id, sales_order_id, activity, strftime(event_ts, '{TS_TEXT}'), automation, created_by FROM gold.fact_event")
    bad_ev = 0
    while rows := gev.fetchmany(100_000):
        bad_ev += sum(1 for r in rows if lev.get(r[0]) != tuple(r[1:]))
    add("fact_event: every Gold event identical to the legacy event with the same id", 0, bad_ev, f"{len(gold_ids):,} events compared")

    lc = {r[0]: (r[1], r[2]) for r in legacy.execute("SELECT sales_order_id, invoice_event_count, rework_event_count FROM fact_order")}
    gc = {r[0]: (r[1], r[2]) for r in con.execute("SELECT sales_order_id, invoice_event_count, rework_event_count FROM gold.fact_order").fetchall()}
    off = [o for o in lc if (lc[o][0] - gc[o][0], lc[o][1] - gc[o][1]) != dup.get(o, (0, 0))]
    n_inv = sum(1 for o, (i, _) in dup.items() if i)
    n_rew = sum(1 for o, (_, r) in dup.items() if r)
    add("event counts: legacy - Gold == removed duplicates, for every order", 0, len(off),
        f"{sum(i for i, _ in dup.values())} duplicate Create Invoice events in {n_inv} orders; "
        f"{sum(r for _, r in dup.values())} duplicate rework events in {n_rew} orders")
    add("event counts: orders whose counts differ == orders with a removed duplicate of that kind", n_inv + n_rew - sum(1 for i, r in dup.values() if i and r),
        sum(1 for o in lc if lc[o] != gc[o]))
    lkpi = {r[0]: r[1] for r in legacy.execute("SELECT sales_order_id, invoice_event_count FROM mart_order_kpi")}
    gkpi = {r[0]: r[1] for r in con.execute("SELECT sales_order_id, invoice_event_count FROM gold.mart_order_kpi").fetchall()}
    add("mart_order_kpi.invoice_event_count: legacy - Gold == removed duplicates", 0,
        sum(1 for o in lkpi if lkpi[o] - gkpi[o] != dup.get(o, (0, 0))[0]))
    return out


def _fx_table(con) -> str:
    src = _one(con, "SELECT fx_source FROM gold.build_log ORDER BY built_at DESC, build_id DESC LIMIT 1")
    return {"csv": "silver.fx_rates_csv", "api": "silver.fx_rates_api"}[src]
