"""Silver build and verification tests on small hand-made Bronze data."""

from __future__ import annotations

import sqlite3

import pytest

from o2c_ext.bronze.loader import connect
from o2c_ext.quality.dq import run_quality
from o2c_ext.silver import build as sb
from o2c_ext.silver.build import SilverError, build_silver
from o2c_ext.silver.verify import CASE_COLS, verify_silver
from tests.unit.test_dq import clean, quarantined, seed, table_fingerprint


@pytest.fixture
def con(sandbox):
    c = connect(sandbox / "lake" / "s.duckdb")
    yield c
    c.close()


def built(con):
    run_quality(con)
    return build_silver(con)


def q(con, sql, *p):
    return con.execute(sql, list(p)).fetchall()


def failed(checks):
    return [c.name for c in checks if not c.passed]


def legacy_parse_customer(raw: str) -> tuple[str, str]:
    """Reference copy of the legacy rule (sql/01_load_and_build.py::parse_customer)."""
    text = (raw or "").strip()
    if " - " in text:
        name, suffix = text.rsplit(" - ", 1)
        suffix = suffix.strip()
        if suffix.isdigit():
            return suffix, name.strip()
    return text, text


# ------------------------------------------------------------------ basic build
def test_build_creates_typed_trimmed_tables(con):
    seed(con, "cases", [{"sales_order_id": " 100 ", "so_value": " 12.5 ", "so_sales_org": " Germany ", "kpi_paid_on_time": " Yes "},
                        {"sales_order_id": "200", "so_value": "0"}])
    seed(con, "events", [{"sales_order_id": " 100 ", "activity": " Create Sales Order ", "automation": "", "created_by": "  "},
                         {"sales_order_id": "200", "timestamp": "2024-03-05 17:30:15.250"}])
    seed(con, "fx_csv", [{"rate_date": "2024-01-02", "raw_value": "1.0956"}, {"currency": "GBP", "raw_value": "N/A"},
                         {"currency": "JPY", "raw_value": ""}])
    seed(con, "fx_api", [{}])
    res = built(con)
    assert res.rows == {"events": 2, "cases": 2, "fx_rates_csv": 1, "fx_rates_api": 1}
    types = dict(q(con, "SELECT table_name || '.' || column_name, data_type FROM information_schema.columns WHERE table_schema='silver'"))
    assert types["events.event_ts"] == "TIMESTAMP" and types["events.event_date"] == "DATE"
    assert types["cases.order_value"] == "DOUBLE" and types["fx_rates_csv.rate_date"] == "DATE"
    assert types["fx_rates_csv.units_per_eur"] == "DOUBLE" and types["fx_rates_api.units_per_eur"] == "DOUBLE"
    ev = q(con, "SELECT sales_order_id, activity, automation, created_by, event_ts FROM silver.events ORDER BY bronze_row_number")
    assert ev[0][:4] == ("100", "Create Sales Order", None, None)        # trimmed; blank -> NULL
    assert str(ev[1][4]) == "2024-03-05 17:30:15.250000"
    ca = q(con, "SELECT sales_order_id, order_value, sales_org, kpi_paid_on_time FROM silver.cases ORDER BY bronze_row_number")
    assert ca == [("100", 12.5, "Germany", "Yes"), ("200", 0.0, "Germany", "Yes")]    # zero value kept, text trimmed
    assert q(con, "SELECT rate_date::VARCHAR, currency, units_per_eur FROM silver.fx_rates_csv") == [("2024-01-02", "USD", 1.0956)]


@pytest.mark.parametrize("raw", [
    "ACME LTD. - 0000001", "NO SUFFIX AT ALL", "A - 1 - B", "A - 1 - 2", "  X  -   12  ", "TRAILING - ABC",
    "Dash-No-Spaces-123", "FAHEY, WILLMS AND FRITSCH LTD. - 0021915612", "Only - 7", " - 5",
])
def test_customer_parsing_matches_legacy_rule(con, raw):
    seed(con, "cases", [{"so_customer": raw}])
    seed(con, "events", [{}]); seed(con, "fx_csv", [{}]); seed(con, "fx_api", [{}])
    built(con)
    got = q(con, "SELECT customer_id, customer_name, customer_raw FROM silver.cases")[0]
    assert got[:2] == legacy_parse_customer(raw)
    assert got[2] == raw.strip()


def test_quarantined_records_are_excluded_and_counts_reconcile(con):
    clean(con)
    seed(con, "events", [{}, {}, {"activity": "Create Invoice"}, {"sales_order_id": "200"}, {"timestamp": "bad"}], batch="b2")
    res = built(con)
    assert res.rows["events"] == 3 and len(quarantined(con, "events")) == 2
    assert q(con, "SELECT bronze_row_number FROM silver.events ORDER BY 1") == [(1,), (3,), (4,)]
    assert failed(verify_silver(con)) == []


def test_clean_data_passes_all_internal_checks(con):
    clean(con)
    built(con)
    checks = verify_silver(con)
    assert failed(checks) == [] and len(checks) >= 18


# ------------------------------------------------------------------ preconditions and safety
def test_requires_quality_checks_first(con):
    clean(con)
    with pytest.raises(SilverError):
        build_silver(con)                      # no quality views yet
    run_quality(con)
    seed(con, "events", [{}, {"sales_order_id": "200"}], batch="b2")      # new Bronze batch, DQ not run on it
    with pytest.raises(SilverError) as ei:
        build_silver(con)
    assert "events" in str(ei.value)


def test_requires_bronze_batches(con):
    with pytest.raises(SilverError):
        build_silver(con)


def test_bronze_and_quarantine_are_untouched(con):
    clean(con)
    seed(con, "events", [{}, {}, {"sales_order_id": "200"}], batch="b2")
    run_quality(con)
    before = table_fingerprint(con)
    qfp = q(con, "SELECT count(*), sum(hash(q)) FROM quality.quarantine q")
    build_silver(con)
    build_silver(con)
    assert table_fingerprint(con) == before
    assert q(con, "SELECT count(*), sum(hash(q)) FROM quality.quarantine q") == qfp


def test_rebuild_is_repeatable_and_logged(con):
    clean(con)
    r1 = built(con)
    r2 = build_silver(con)
    assert r1.rows == r2.rows and r1.build_id != r2.build_id
    assert q(con, "SELECT count(DISTINCT build_id) FROM silver.build_log") == [(2,)]
    assert q(con, "SELECT count(*) FROM silver.events") == [(3,)]           # replaced, not doubled


def test_new_bronze_batch_flows_through_after_quality_run(con):
    clean(con)
    built(con)
    seed(con, "events", [{}, {"sales_order_id": "200"}], batch="b2")
    run_quality(con)
    res = build_silver(con)
    assert res.rows["events"] == 2
    assert q(con, "SELECT DISTINCT bronze_batch_id FROM silver.events") == [("events-b2",)]


def test_failed_build_leaves_previous_silver_intact(con, monkeypatch):
    clean(con)
    built(con)
    seed(con, "events", [{}], batch="b2")
    seed(con, "cases", [{}], batch="b2")
    run_quality(con)
    real = sb._tables_sql()
    monkeypatch.setattr(sb, "_tables_sql", lambda: {**real, "fx_rates_api": "SELECT * FROM no_such_table"})
    with pytest.raises(Exception):
        build_silver(con)
    assert q(con, "SELECT count(*) FROM silver.events") == [(3,)]                       # still the old build
    assert q(con, "SELECT DISTINCT bronze_batch_id FROM silver.events") == [("events-b1",)]
    assert q(con, "SELECT count(DISTINCT build_id) FROM silver.build_log") == [(1,)]


# ------------------------------------------------------------------ verification can fail
@pytest.mark.parametrize("tamper,expected_fail", [
    ("INSERT INTO silver.cases SELECT * FROM silver.cases LIMIT 1", "cases: sales_order_id unique"),
    ("DELETE FROM silver.events WHERE bronze_row_number = 1", "events: Bronze rows == Silver + quarantined"),
    ("UPDATE silver.cases SET customer_id = NULL WHERE sales_order_id = '100'", "cases: no NULL in"),
    ("INSERT INTO silver.events SELECT * FROM silver.events LIMIT 1", "events: no duplicate events"),
    ("UPDATE silver.fx_rates_csv SET units_per_eur = -1", "fx rates all > 0"),
    ("UPDATE silver.cases SET sales_order_id = '999' WHERE sales_order_id = '200'", "cases with no events"),
    ("UPDATE silver.events SET activity = ' Create Sales Order '", "events: no whitespace"),
    ("UPDATE silver.fx_rates_api SET bronze_batch_id = 'old'", "fx_rates_api: built only from the latest Bronze batch"),
])
def test_verification_detects_tampering(con, tamper, expected_fail):
    clean(con)
    built(con)
    assert failed(verify_silver(con)) == []
    con.execute(tamper)
    assert any(expected_fail in n for n in failed(verify_silver(con))), failed(verify_silver(con))


# ------------------------------------------------------------------ comparison with legacy (tiny stand-in)
def legacy_from_silver(con, duplicates=0, change_value=False):
    db = sqlite3.connect(":memory:")
    db.execute(f"CREATE TABLE raw_case ({', '.join(CASE_COLS)})")
    rows = q(con, f"SELECT {', '.join(CASE_COLS)} FROM silver.cases")
    if change_value:
        rows = [(r[0], r[1], r[2] + 1, *r[3:]) for r in rows]
    db.executemany(f"INSERT INTO raw_case VALUES ({','.join('?' * len(CASE_COLS))})", rows)
    db.execute("CREATE TABLE dim_customer (customer_id)")
    db.executemany("INSERT INTO dim_customer VALUES (?)", q(con, "SELECT DISTINCT customer_id FROM silver.cases"))
    db.execute("CREATE TABLE raw_event (sales_order_id, activity, event_ts, automation, created_by)")
    ev = q(con, "SELECT sales_order_id, activity, strftime(event_ts, '%Y-%m-%d %H:%M:%S.%g'), automation, created_by FROM silver.events")
    db.executemany("INSERT INTO raw_event VALUES (?,?,?,?,?)", ev + ev[:duplicates])
    db.execute("CREATE TABLE raw_fx (rate_date, currency, units_per_eur)")
    db.executemany("INSERT INTO raw_fx VALUES (?,?,?)", q(con, "SELECT rate_date::VARCHAR, currency, units_per_eur FROM silver.fx_rates_csv"))
    return db


def test_legacy_comparison_passes_when_identical(con):
    clean(con)
    built(con)
    checks = verify_silver(con, legacy_from_silver(con))
    assert failed(checks) == [] and len(checks) >= 25


def test_legacy_comparison_detects_changed_value(con):
    clean(con)
    built(con)
    assert any("every column identical" in n for n in failed(verify_silver(con, legacy_from_silver(con, change_value=True))))


def test_legacy_event_difference_must_equal_quarantined_duplicates(con):
    clean(con)
    built(con)
    # legacy has 2 extra copies that Silver never quarantined -> the difference is unexplained
    assert any("quarantined duplicates" in n for n in failed(verify_silver(con, legacy_from_silver(con, duplicates=2))))
    # the same extra copies, when really quarantined as duplicates, are explained
    seed(con, "events", [{}, {"activity": "Create Invoice"}, {"sales_order_id": "200"}, {}, {"activity": "Create Invoice"}], batch="b2")
    run_quality(con)
    build_silver(con)
    legacy = legacy_from_silver(con, duplicates=0)
    legacy.execute("INSERT INTO raw_event SELECT * FROM raw_event WHERE activity = 'Create Sales Order' AND sales_order_id = '100'")
    legacy.execute("INSERT INTO raw_event SELECT * FROM raw_event WHERE activity = 'Create Invoice'")
    assert [n for n in failed(verify_silver(con, legacy)) if "events" in n] == []
