"""Gold build and verification tests on small hand-made data with hand-calculated expectations."""

from __future__ import annotations

import copy
import math
import sqlite3
from decimal import Decimal

import pytest

from config.settings import load_business_rules
from o2c_ext.bronze.loader import connect
from o2c_ext.gold import build as gb
from o2c_ext.gold.build import GoldError, build_gold
from o2c_ext.gold.verify import COMPARED, _gold_select, duplicate_impact, verify_gold
from o2c_ext.quality.dq import run_quality
from o2c_ext.silver.build import build_silver
from tests.unit.test_dq import seed

SNAPSHOT = "2024-10-28"


@pytest.fixture
def con(sandbox):
    c = connect(sandbox / "lake" / "g.duckdb")
    yield c
    c.close()


def case(order, value="100", **over):
    return {"sales_order_id": order, "so_value": value, **over}


def ev(order, activity, ts):
    return {"sales_order_id": order, "activity": activity, "timestamp": f"{ts}:00.000" if len(ts) == 16 else ts}


def fx(date, ccy, value):
    return {"rate_date": date, "currency": ccy, "raw_value": value}


def world(con, cases, events, fx_rows=None, api_rows=None, **kw):
    seed(con, "cases", cases)
    seed(con, "events", events)
    seed(con, "fx_csv", fx_rows or [{}])
    seed(con, "fx_api", api_rows or [{}])
    run_quality(con)
    build_silver(con)
    return build_gold(con, **kw)


def q(con, sql, *p):
    return con.execute(sql, list(p)).fetchall()


def row(con, table, order):
    cur = con.execute(f"SELECT * FROM gold.{table} WHERE sales_order_id = ?", [order])
    names = [d[0] for d in cur.description]
    return dict(zip(names, cur.fetchone()))


def close(a, b):
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def failed(checks):
    return [c.name for c in checks if not c.passed]


# ------------------------------------------------------------------ one complete happy-path order
def test_happy_path_order_values(con):
    world(con, [case("A", "100.5")], [
        ev("A", "Create Sales Order", "2024-01-01 08:00"), ev("A", "Confirmed Delivery Date", "2024-01-03 09:00"),
        ev("A", "Issue Goods", "2024-01-05 10:00"), ev("A", "Create Invoice", "2024-01-08 11:00"),
        ev("A", "Invoice Due Date", "2024-02-07 23:59"), ev("A", "Clear Invoice", "2024-02-01 12:00")])
    o = row(con, "fact_order", "A")
    assert str(o["ts_create_invoice"]) == "2024-01-08 11:00:00"
    assert (o["days_goods_to_invoice"], o["days_invoice_to_cash"], o["days_confirm_to_cash"]) == (3.0, 24.0, 29.0)
    assert o["days_best_possible"] == 30
    assert o["flag_billing_lag"] == 1 and o["flag_dispute_rework"] == 0 and o["flag_hold"] == 0 and o["flag_credit_hold"] == 0
    assert (o["currency"], o["units_per_eur"], o["order_value_eur"]) == ("EUR", 1.0, 100.5)
    assert (o["rework_event_count"], o["invoice_event_count"]) == (0, 1)
    k = row(con, "mart_order_kpi", "A")
    assert close(k["cash_billing_eur"], 100.5 * 3 / 365)
    assert k["cash_collection_eur"] == 0 and k["is_late_vs_terms"] == 0 and k["days_vs_terms"] == -6.0
    assert k["is_open_ar"] == 0 and k["is_unbilled_delivered"] == 0 and k["region"] == "EMEA"


# ------------------------------------------------------------------ billing lag rule
@pytest.mark.parametrize("name,events,lag", [
    ("same day invoice", [("Issue Goods", "2024-01-05 08:00"), ("Create Invoice", "2024-01-05 18:00")], 0),
    ("next day invoice", [("Issue Goods", "2024-01-05 23:00"), ("Create Invoice", "2024-01-06 01:00")], 1),
    ("billing block released", [("Issue Goods", "2024-01-05 08:00"), ("Create Invoice", "2024-01-05 09:00"),
                                ("Deactivate Billing Block", "2024-01-05 08:30")], 1),
    ("goods issued, never invoiced", [("Issue Goods", "2024-01-05 08:00")], 1),
    ("no goods issue", [("Create Invoice", "2024-01-05 08:00")], 0),
])
def test_billing_lag_flag(con, name, events, lag):
    world(con, [case("A")], [ev("A", a, t) for a, t in events])
    assert row(con, "fact_order", "A")["flag_billing_lag"] == lag, name


def test_unbilled_delivered_cash_runs_to_the_snapshot_date(con):
    world(con, [case("A", "365")], [ev("A", "Issue Goods", "2024-10-18 08:00")])
    k = row(con, "mart_order_kpi", "A")
    assert k["is_unbilled_delivered"] == 1 and k["is_open_ar"] == 0
    assert close(k["cash_billing_eur"], 365 * 10 / 365)        # 2024-10-18 -> 2024-10-28 = 10 days


# ------------------------------------------------------------------ dispute / hold flags
@pytest.mark.parametrize("over,events,dispute", [
    ({}, [], 0),
    ({"kpi_price_changed": "Yes"}, [], 1),
    ({"kpi_material_changed": "Yes"}, [], 1),
    ({}, [("Reject Sales Order", "2024-01-02 08:00")], 1),
    ({}, [("Cancel Sales Order Rejection", "2024-01-02 08:00")], 1),
    ({}, [("Deactivate Delivery Block", "2024-01-02 08:00")], 0),       # a hold, not a dispute
])
def test_dispute_rework_flag(con, over, events, dispute):
    world(con, [case("A", **over)], [ev("A", "Create Sales Order", "2024-01-01 08:00")] + [ev("A", a, t) for a, t in events])
    assert row(con, "fact_order", "A")["flag_dispute_rework"] == dispute


@pytest.mark.parametrize("block,events,hold,credit", [
    ("No block", [], 0, 0),
    ("Credit Limit", [], 1, 1),
    ("Block for Compliance", [], 1, 1),
    ("Customer Service Block", [], 1, 0),
    ("No block", [("Deactivate Delivery Block", "2024-01-02 08:00")], 1, 0),
])
def test_hold_flags(con, block, events, hold, credit):
    world(con, [case("A", so_delivery_block=block)], [ev("A", "Create Sales Order", "2024-01-01 08:00")] + [ev("A", a, t) for a, t in events])
    o = row(con, "fact_order", "A")
    assert (o["flag_hold"], o["flag_credit_hold"]) == (hold, credit)


# ------------------------------------------------------------------ timestamps: MIN / MAX rules
def test_first_and_last_timestamp_rules(con):
    world(con, [case("A")], [
        ev("A", "Create Invoice", "2024-01-09 08:00"), ev("A", "Create Invoice", "2024-01-08 08:00"),      # two invoices, different times
        ev("A", "Clear Invoice", "2024-01-20 08:00"), ev("A", "Clear Invoice", "2024-01-25 08:00")])
    o = row(con, "fact_order", "A")
    assert str(o["ts_create_invoice"]) == "2024-01-08 08:00:00"          # earliest invoice
    assert str(o["ts_clear_invoice"]) == "2024-01-25 08:00:00"           # latest clearing
    assert o["invoice_event_count"] == 2 and o["days_invoice_to_cash"] == 17.0


# ------------------------------------------------------------------ FX: latest rate on or before the date
def test_fx_uses_latest_rate_on_or_before_the_date(con):
    rates = [fx("2024-01-02", "GBP", "0.86645"), fx("2024-01-03", "GBP", "0.8647"), fx("2024-01-04", "GBP", "0.86278"),
             fx("2024-01-05", "GBP", "0.8621"), fx("2024-01-08", "GBP", "N/A"), fx("2024-01-02", "USD", "1.0956")]
    uk = {"so_sales_org": "United Kingdom"}
    cases = [case("G1", "100", **uk), case("G2", "100", **uk), case("G3", "100", **uk), case("G4", "100", **uk),
             case("G5", "100", **uk), case("E1", "100.5"), case("U1", "100", so_sales_org="USA")]
    events = [ev("G1", "Create Invoice", "2024-01-05 10:00"),           # exact day
              ev("G2", "Create Invoice", "2024-01-06 10:00"),           # Saturday: no rate, use 01-05
              ev("G3", "Create Invoice", "2024-01-08 10:00"),           # N/A (not published): use 01-05
              ev("G4", "Create Sales Order", "2024-01-03 10:00"),       # no invoice: sales-order date
              ev("G5", "Create Invoice", "2024-01-01 10:00"),           # before the first rate
              ev("E1", "Create Invoice", "2024-01-05 10:00"),
              ev("U1", "Create Invoice", "2024-01-02 10:00")]
    world(con, cases, events, rates)
    v = {r[0]: r[1:] for r in q(con, "SELECT sales_order_id, currency, units_per_eur, order_value_eur FROM gold.fact_order")}
    assert v["G1"][0] == "GBP" and close(v["G1"][1], 0.8621) and close(v["G1"][2], 100 / 0.8621)
    assert close(v["G2"][1], 0.8621) and close(v["G3"][1], 0.8621)
    assert close(v["G4"][1], 0.8647) and close(v["G4"][2], 100 / 0.8647)
    assert v["G5"][1] is None and v["G5"][2] is None                    # no earlier rate: stays empty, not guessed
    assert v["E1"] == ("EUR", 1.0, 100.5)                                 # EUR keeps its value, no rate needed
    assert v["U1"][0] == "USD" and close(v["U1"][2], 100 / 1.0956)


def test_fx_source_api_uses_the_api_rates(con):
    api = [{"rate_date": "2024-01-02", "currency": "GBP", "raw_value": "0.5", "units_per_eur": 0.5}]
    world(con, [case("G1", "100", so_sales_org="United Kingdom")], [ev("G1", "Create Invoice", "2024-01-02 10:00")],
          [fx("2024-01-02", "GBP", "0.9")], api, fx_source="api")
    assert q(con, "SELECT order_value_eur FROM gold.fact_order") == [(200.0,)]
    assert q(con, "SELECT count(*) FROM gold.dim_fx_rate") == [(1,)]
    assert q(con, "SELECT DISTINCT fx_source FROM gold.build_log") == [("api",)]


# ------------------------------------------------------------------ peers and cash formulas (hand-calculated)
def peer_world(con, **kw):
    """Four EUR orders with a hand-calculated KPI picture (see comments)."""
    cases = [case("A", "100"), case("B", "300"), case("H", "200", so_delivery_block="Customer Service Block"),
             case("D", "400", kpi_price_changed="Yes")]
    def path(o, confirm, invoice, clear):
        return [ev(o, "Create Sales Order", "2023-12-20 08:00"), ev(o, "Confirmed Delivery Date", f"{confirm} 08:00"),
                ev(o, "Create Invoice", f"{invoice} 08:00"), ev(o, "Clear Invoice", f"{clear} 08:00")]
    events = (path("A", "2024-01-01", "2024-01-05", "2024-01-21")        # invoice->cash 16, confirm->cash 20
              + path("B", "2024-01-01", "2024-01-11", "2024-02-10")      # 30, 40
              + path("H", "2024-01-01", "2024-01-06", "2024-02-15")      # 40, 45   (hold)
              + path("D", "2024-01-01", "2024-01-02", "2024-02-20"))     # 49, 50   (dispute)
    return world(con, cases, events, **kw)


def test_peer_based_cash_formulas(con):
    peer_world(con)
    # hold peers = orders without hold: A(20d,100) B(40d,300) D(50d,400) -> 34000/800 = 42.5 days
    # dispute peers = orders without dispute: A(16d,100) B(30d,300) H(40d,200) -> 18600/600 = 31 days
    k = {r["sales_order_id"]: r for r in (row(con, "mart_order_kpi", o) for o in "ABHD")}
    assert close(k["H"]["cash_hold_eur"], 200 * (45 - 42.5) / 365)
    assert k["D"]["cash_hold_eur"] == 0 and k["A"]["cash_hold_eur"] == 0          # only held orders can carry hold cash
    assert close(k["D"]["cash_dispute_eur"], 400 * (49 - 31) / 365)
    assert k["H"]["cash_dispute_eur"] == 0
    # collection: paid later than the 30-day term
    assert k["A"]["cash_collection_eur"] == 0 and k["B"]["cash_collection_eur"] == 0     # 16 and 30 days: not later than 30
    assert close(k["H"]["cash_collection_eur"], 200 * 10 / 365) and close(k["D"]["cash_collection_eur"], 400 * 19 / 365)
    assert (k["H"]["is_late_vs_terms"], k["B"]["is_late_vs_terms"], k["D"]["days_vs_terms"]) == (1, 0, 19.0)


def test_marts_summarise_the_orders(con):
    peer_world(con)
    h = q(con, "SELECT orders, order_value_eur, orders_with_cash, weighted_actual_dso, weighted_best_possible_dso, cost_of_capital FROM gold.mart_headline")[0]
    assert h == (4, 1000.0, 4, 38.2, 30.0, 0.06)               # (16*100+30*300+40*200+49*400)/1000 = 38.2
    leaks = {r[0]: r[1:] for r in q(con, "SELECT rank_hint, leak_name, orders_flagged, value_flagged_eur, cash_locked_eur, "
                                         "annual_interest_eur_at_6pct FROM gold.mart_leak_impact")}
    assert leaks[1][1:] == (0, 0.0, 0.0, 0.0)                   # no goods issue events: no billing lag
    assert leaks[2][1:3] == (1, 400.0) and leaks[2][3] == round(400 * 18 / 365, 2) and leaks[2][4] == round(400 * 18 / 365 * 0.06, 2)
    assert leaks[3][1:3] == (1, 200.0) and leaks[3][3] == round(200 * 2.5 / 365, 2)
    assert leaks[4][1:3] == (2, 600.0) and leaks[4][3] == round((200 * 10 + 400 * 19) / 365, 2)
    seg = q(con, "SELECT region, customer_group, business_area, orders, order_value_eur, dispute_orders, hold_orders FROM gold.mart_segment_region")
    assert seg == [("EMEA", "External customer", "Agriculture", 4, 1000.0, 1, 1)]


def test_open_invoice_past_terms_uses_the_snapshot_date(con):
    world(con, [case("A", "365")], [ev("A", "Create Invoice", "2024-08-01 08:00")])
    k = row(con, "mart_order_kpi", "A")
    # 2024-08-01 -> 2024-10-28 = 88 days, terms 30 days, so 58 extra days
    assert k["is_open_ar"] == 1 and k["is_late_vs_terms"] == 0 and k["days_vs_terms"] is None
    assert close(k["cash_collection_eur"], 365 * 58 / 365)


def test_snapshot_date_comes_from_the_business_rules(con):
    rules = copy.deepcopy(load_business_rules())
    rules["metrics"]["snapshot_date"] = "2024-09-01"
    world(con, [case("A", "365")], [ev("A", "Create Invoice", "2024-08-01 08:00")], rules=rules)
    assert close(row(con, "mart_order_kpi", "A")["cash_collection_eur"], 365 * (31 - 30) / 365)


# ------------------------------------------------------------------ duplicates
DUPS = [ev("100", "Create Sales Order", "2024-01-01 08:00"), ev("100", "Create Invoice", "2024-01-02 08:00"),
        ev("100", "Create Invoice", "2024-01-02 08:00"),                        # exact duplicate -> quarantined
        ev("100", "Change Material in Sales Order", "2024-01-03 08:00"),
        ev("100", "Change Material in Sales Order", "2024-01-03 08:00"),        # exact duplicate -> quarantined
        ev("100", "Change Material in Sales Order", "2024-01-04 08:00"),        # different time -> a real second change
        ev("200", "Create Sales Order", "2024-01-01 08:00"),
        ev("200", "Create Invoice", "2024-01-02 08:00"), ev("200", "Create Invoice", "2024-01-03 08:00")]  # two real invoices


def test_duplicates_are_not_counted_but_real_repeats_are(con):
    world(con, [case("100"), case("200")], DUPS)
    assert q(con, "SELECT count(*) FROM gold.fact_event") == [(7,)]
    assert q(con, "SELECT count(*) FROM bronze.events") == [(9,)]
    o1, o2 = row(con, "fact_order", "100"), row(con, "fact_order", "200")
    assert (o1["invoice_event_count"], o1["rework_event_count"]) == (1, 2)
    assert (o2["invoice_event_count"], o2["rework_event_count"]) == (2, 0)
    assert o1["flag_dispute_rework"] == 1
    assert duplicate_impact(con) == {"100": (1, 1)}


def test_duplicates_do_not_move_any_kpi_input(con):
    """Same business facts with and without the duplicate rows: everything but the two counts is equal."""
    world(con, [case("100"), case("200")], DUPS)
    with_dups = q(con, "SELECT * EXCLUDE (invoice_event_count, rework_event_count) FROM gold.fact_order ORDER BY 1")
    kpi_with = q(con, "SELECT * EXCLUDE (invoice_event_count) FROM gold.mart_order_kpi ORDER BY 1")
    clean = [e for i, e in enumerate(DUPS) if i not in (2, 4)]
    con2 = connect(con.execute("PRAGMA database_list").fetchall()[0][2].replace("g.duckdb", "g2.duckdb"))
    try:
        world(con2, [case("100"), case("200")], clean)
        assert q(con2, "SELECT * EXCLUDE (invoice_event_count, rework_event_count) FROM gold.fact_order ORDER BY 1") == with_dups
        assert q(con2, "SELECT * EXCLUDE (invoice_event_count) FROM gold.mart_order_kpi ORDER BY 1") == kpi_with
        assert q(con2, "SELECT * FROM gold.mart_headline") == q(con, "SELECT * FROM gold.mart_headline")
    finally:
        con2.close()


# ------------------------------------------------------------------ dimensions
def test_dimensions_from_rules_and_data(con):
    cases = [case("A", so_customer_country="USA", so_sales_org="USA"), case("B", so_customer_country="China", so_sales_org="India"),
             case("C", so_customer_country="Germany"), case("D", so_customer_country="Atlantis")]
    world(con, cases, [ev(o, "Create Sales Order", "2024-01-02 08:00") for o in "ABCD"], [fx("2024-01-02", "USD", "1.0956")])
    assert dict(q(con, "SELECT customer_country, region FROM gold.dim_geography")) == {
        "USA": "AMER", "China": "APAC", "Germany": "EMEA", "Atlantis": "EMEA"}
    assert dict(q(con, "SELECT sales_org, currency FROM gold.dim_sales_org")) == {"USA": "USD", "India": "INR", "Germany": "EUR"}
    assert dict(q(con, "SELECT sales_org, is_eur_area FROM gold.dim_sales_org")) == {"USA": 0, "India": 0, "Germany": 1}
    assert q(con, "SELECT count(*) FROM gold.dim_activity") == [(16,)]
    assert q(con, "SELECT stage_group, is_happy_path FROM gold.dim_activity WHERE activity='Clear Invoice'") == [("cash", 1)]
    assert q(con, "SELECT term_days, term_method FROM gold.dim_payment_term WHERE payment_term='45 days end of month'") == [(45, "end_of_month")]
    assert q(con, "SELECT is_hold, hold_class FROM gold.dim_delivery_block WHERE delivery_block='Credit Limit'") == [(1, "credit")]
    assert q(con, "SELECT count(*) FROM gold.dim_payment_term") == [(10,)]
    assert q(con, "SELECT count(*) FROM gold.dim_delivery_block") == [(10,)]


def test_calendar_and_fx_dimensions(con):
    world(con, [case("A")], [ev("A", "Create Sales Order", "2024-01-02 08:00")], [fx("2024-01-02", "USD", "1.25")])
    assert q(con, "SELECT count(*), min(date)::VARCHAR, max(date)::VARCHAR FROM gold.dim_calendar") == [(1127, "2021-12-01", "2024-12-31")]
    c = {r[0]: r[1:] for r in q(con, "SELECT date::VARCHAR, year, quarter, month, month_name, is_weekend, is_ecb_day FROM gold.dim_calendar "
                                    "WHERE date IN ('2024-01-02', '2024-01-06', '2024-01-07', '2024-05-15')")}
    assert c["2024-01-02"] == (2024, 1, 1, "January", 0, 1)           # a day with an ECB rate
    assert c["2024-01-06"][4] == 1 and c["2024-01-07"][4] == 1       # Saturday, Sunday
    assert c["2024-05-15"] == (2024, 2, 5, "May", 0, 0)
    assert q(con, "SELECT units_per_eur, eur_per_unit FROM gold.dim_fx_rate") == [(1.25, 0.8)]


# ------------------------------------------------------------------ build mechanics
def test_build_needs_silver_and_valid_source(con):
    with pytest.raises(GoldError, match="Silver tables missing"):
        build_gold(con)
    world(con, [case("A")], [ev("A", "Create Sales Order", "2024-01-02 08:00")])
    with pytest.raises(GoldError, match="fx_source"):
        build_gold(con, fx_source="xml")


def test_build_is_repeatable_and_logged(con):
    first = world(con, [case("A")], [ev("A", "Create Sales Order", "2024-01-02 08:00")])
    before = q(con, "SELECT * FROM gold.mart_headline")
    second = build_gold(con)
    assert second.build_id != first.build_id and second.rows == first.rows
    assert q(con, "SELECT * FROM gold.mart_headline") == before
    assert q(con, "SELECT count(DISTINCT build_id), count(*) FROM gold.build_log") == [(2, 2 * len(gb.TABLES))]
    assert q(con, "SELECT DISTINCT silver_build_id FROM gold.build_log") == [(first.silver_build_id,)]


def test_failed_build_keeps_previous_gold(con, monkeypatch, sandbox):
    world(con, [case("A")], [ev("A", "Create Sales Order", "2024-01-02 08:00")])
    before = (q(con, "SELECT * FROM gold.fact_order"), q(con, "SELECT count(*) FROM gold.build_log"))
    bad = sandbox / "99_bad.sql"
    bad.write_text("CREATE OR REPLACE TABLE gold.fact_order AS SELECT 1 AS x;\nSELECT * FROM nonexistent_table;")
    monkeypatch.setattr(gb, "SQL_DIR", sandbox)
    monkeypatch.setattr(gb, "SQL_FILES", ("99_bad.sql",))
    with pytest.raises(Exception):
        build_gold(con)
    assert (q(con, "SELECT * FROM gold.fact_order"), q(con, "SELECT count(*) FROM gold.build_log")) == before


def test_gold_does_not_change_silver_bronze_or_quarantine(con):
    seed(con, "cases", [case("A")])
    seed(con, "events", [ev("A", "Create Sales Order", "2024-01-02 08:00")] * 2)
    seed(con, "fx_csv", [{}]); seed(con, "fx_api", [{}])
    run_quality(con); build_silver(con)
    tables = ("bronze.events", "bronze.cases", "silver.events", "silver.cases", "silver.fx_rates_csv", "quality.quarantine")
    fp = lambda: [con.execute(f"SELECT count(*), sum(hash(t)) FROM {t} t").fetchone() for t in tables]
    before = fp()
    build_gold(con)
    assert fp() == before


# ------------------------------------------------------------------ verification, incl. a fake legacy DB
def make_legacy(con, path, tamper=None):
    """A SQLite 'legacy' DB: Gold's tables, but with the duplicate events and counts that legacy would have."""
    lg = sqlite3.connect(path)
    for lname, gname, _ in COMPARED:
        cols = [r[0] for r in con.execute(f"DESCRIBE gold.{gname}").fetchall()]
        lg.execute(f"CREATE TABLE {lname} ({', '.join(cols)})")
        lg.executemany(f"INSERT INTO {lname} VALUES ({', '.join('?' * len(cols))})",
                       [tuple(float(x) if isinstance(x, Decimal) else x for x in r)
                        for r in con.execute(_gold_select(con, gname, cols)).fetchall()])
    lg.execute("CREATE TABLE fact_event (event_id, sales_order_id, activity, event_ts, automation, created_by)")
    lg.executemany("INSERT INTO fact_event VALUES (?,?,?,?,?,?)", con.execute(
        "SELECT _row_number, trim(sales_order_id), trim(activity), trim(\"timestamp\"), nullif(trim(automation), ''), "
        "nullif(trim(created_by), '') FROM bronze.events").fetchall())
    for o, (inv, rew) in duplicate_impact(con).items():
        for t in ("fact_order", "order_stage", "vw_o2c_case_timeline"):
            lg.execute(f"UPDATE {t} SET invoice_event_count = invoice_event_count + ?, rework_event_count = rework_event_count + ? "
                       "WHERE sales_order_id = ?", (inv, rew, o))
        lg.execute("UPDATE mart_order_kpi SET invoice_event_count = invoice_event_count + ? WHERE sales_order_id = ?", (inv, o))
    if tamper:
        lg.execute(tamper)
    lg.commit()
    return lg


def test_internal_checks_pass_without_legacy(con):
    world(con, [case("100"), case("200")], DUPS)
    assert failed(verify_gold(con)) == []


def test_legacy_comparison_passes_when_only_duplicates_differ(con, sandbox):
    world(con, [case("100"), case("200")], DUPS)
    lg = make_legacy(con, sandbox / "legacy.sqlite")
    checks = verify_gold(con, lg)
    lg.close()
    assert len(checks) > 70 and failed(checks) == []
    dup_check = next(c for c in checks if c.name.startswith("event counts: legacy - Gold"))
    assert "1 duplicate Create Invoice events in 1 orders; 1 duplicate rework events in 1 orders" in dup_check.detail


@pytest.mark.parametrize("tamper,expect", [
    ("UPDATE fact_order SET order_value_eur = order_value_eur + 1 WHERE sales_order_id = '200'", "fact_order: rows and values identical to legacy"),
    ("UPDATE mart_headline SET weighted_actual_dso = 99", "mart_headline: rows and values identical to legacy"),
    ("UPDATE mart_leak_impact SET cash_locked_eur = cash_locked_eur + 1 WHERE rank_hint = 2", "mart_leak_impact: rows and values identical to legacy"),
    ("DELETE FROM dim_customer", "dim_customer: rows and values identical to legacy"),
    ("UPDATE fact_order SET invoice_event_count = invoice_event_count + 1 WHERE sales_order_id = '200'", "event counts: legacy - Gold == removed duplicates, for every order"),
    ("DELETE FROM fact_event WHERE event_id = 1", "fact_event: no event id in Gold that legacy does not have"),
])
def test_legacy_comparison_detects_differences(con, sandbox, tamper, expect):
    world(con, [case("100"), case("200")], DUPS)
    lg = make_legacy(con, sandbox / "legacy.sqlite", tamper)
    bad = failed(verify_gold(con, lg))
    lg.close()
    assert expect in bad


def test_legacy_is_only_read(con, sandbox):
    world(con, [case("100"), case("200")], DUPS)
    lg = make_legacy(con, sandbox / "legacy.sqlite")
    lg.close()
    from o2c_ext.common.legacy_readonly import connect_legacy_readonly
    ro = connect_legacy_readonly(sandbox / "legacy.sqlite")
    before = (sandbox / "legacy.sqlite").read_bytes()
    verify_gold(con, ro)
    ro.close()
    assert (sandbox / "legacy.sqlite").read_bytes() == before
