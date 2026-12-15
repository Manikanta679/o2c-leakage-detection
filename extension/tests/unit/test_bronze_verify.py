"""Verification logic on a small consistent Bronze (events + cases + fx csv + fx api)."""

from __future__ import annotations

import sqlite3

import pytest

from o2c_ext.bronze.loader import BronzeLoader, connect
from o2c_ext.bronze.verify import render_report, verify_bronze
from o2c_ext.docstore.local_json import LocalJsonDocStore
from tests.unit.bronze_helpers import EV_ROWS, FX_TEXT, case_row, write_cases, write_events
from tests.unit.ecb_helpers import sample_payload
from tests.unit.test_bronze_loader import ingest

EXPECT = {"events": 3, "cases": 2, "fx_api": 8, "fx_csv_vs_api_window": 8}


@pytest.fixture
def built(sandbox):
    con = connect(sandbox / "lake" / "v.duckdb")
    ds = LocalJsonDocStore(sandbox / "docs")
    loader = BronzeLoader(con, ds)
    files = {
        "events": write_events(sandbox / "events.csv", EV_ROWS),
        "cases": write_cases(sandbox / "cases.csv", [case_row("100"), case_row("200")]),
    }
    files["fx"] = sandbox / "fx.csv"
    files["fx"].write_text(FX_TEXT)
    loader.load_csv_source("events", files["events"])
    loader.load_csv_source("cases", files["cases"])
    loader.load_fx_csv(files["fx"])
    ingest(ds, sample_payload())
    loader.load_fx_api()
    yield con, files
    con.close()


def by_name(checks):
    return {c.name: c for c in checks}


def legacy_db(events=3, cases=2, fx=8):
    db = sqlite3.connect(":memory:")
    for t, n in (("raw_event", events), ("raw_case", cases), ("raw_fx", fx)):
        db.execute(f"CREATE TABLE {t} (x)")
        db.executemany(f"INSERT INTO {t} VALUES (?)", [(i,) for i in range(n)])
    return db


def test_all_checks_pass_on_consistent_data(built):
    con, _ = built
    checks = verify_bronze(con, legacy_db(), EXPECT)
    failed = [c for c in checks if not c.passed]
    assert failed == [], failed
    assert len(checks) >= 15


def test_count_mismatch_with_expected_is_flagged(built):
    con, _ = built
    c = by_name(verify_bronze(con, None, {**EXPECT, "events": 4}))
    assert not c["events rows == expected"].passed


def test_mismatch_with_legacy_is_flagged(built):
    con, _ = built
    c = by_name(verify_bronze(con, legacy_db(events=99), EXPECT))
    assert not c["events rows == legacy raw_event"].passed
    assert c["cases rows == legacy raw_case"].passed


def test_source_file_changed_after_load_is_detected(built):
    con, files = built
    files["events"].write_text(files["events"].read_text() + "tamper\n")
    c = by_name(verify_bronze(con, None, EXPECT))
    assert not c["events: source file unchanged since load (SHA-256)"].passed
    assert c["cases: source file unchanged since load (SHA-256)"].passed


def test_orphan_event_is_detected(sandbox):
    con = connect(sandbox / "lake" / "o.duckdb")
    ds = LocalJsonDocStore(sandbox / "docs")
    loader = BronzeLoader(con, ds)
    loader.load_csv_source("events", write_events(sandbox / "e.csv", EV_ROWS))
    loader.load_csv_source("cases", write_cases(sandbox / "c.csv", [case_row("100")]))   # 200 missing
    (sandbox / "fx.csv").write_text(FX_TEXT)
    loader.load_fx_csv(sandbox / "fx.csv")
    ingest(ds, sample_payload())
    loader.load_fx_api()
    c = by_name(verify_bronze(con, None, {**EXPECT, "cases": 1}))
    assert not c["events with no matching case"].passed and c["events with no matching case"].actual == 1
    con.close()


def test_missing_source_batch_reported_not_crashing(sandbox):
    con = connect(sandbox / "lake" / "empty.duckdb")
    checks = verify_bronze(con, None, EXPECT)
    assert checks and not any(c.passed for c in checks)
    con.close()


def test_api_differing_from_csv_is_detected(sandbox):
    con = connect(sandbox / "lake" / "d.duckdb")
    ds = LocalJsonDocStore(sandbox / "docs")
    loader = BronzeLoader(con, ds)
    loader.load_csv_source("events", write_events(sandbox / "e.csv", EV_ROWS))
    loader.load_csv_source("cases", write_cases(sandbox / "c.csv", [case_row("100"), case_row("200")]))
    (sandbox / "fx.csv").write_text(FX_TEXT.replace("1.0956", "1.0957"))
    loader.load_fx_csv(sandbox / "fx.csv")
    ingest(ds, sample_payload())
    loader.load_fx_api()
    c = by_name(verify_bronze(con, None, EXPECT))
    assert c["API observations equal to CSV (same date+currency)"].actual == 7
    con.close()


def test_report_renders(built):
    con, _ = built
    checks = verify_bronze(con, None, EXPECT)
    text = render_report(checks, [("events", "b1", 3, 3, "loaded")])
    assert "ALL CHECKS PASSED" in text and "| events | b1 | 3 | 3 | loaded |" in text
    bad = render_report(verify_bronze(con, None, {**EXPECT, "events": 9}), [])
    assert "FAILURES PRESENT" in bad and "**FAIL**" in bad
