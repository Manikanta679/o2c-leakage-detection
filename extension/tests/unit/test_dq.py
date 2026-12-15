"""Data-quality rule and quarantine tests on small hand-made Bronze data (valid + invalid)."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from config.settings import load_dq_rules
from o2c_ext.bronze.loader import BronzeLoader, connect
from o2c_ext.bronze.schema import CASES
from o2c_ext.quality.dq import DataQualityError, SOURCES, build_rules, run_quality
from o2c_ext.quality.report import render_report
from tests.unit.bronze_helpers import case_row, write_cases, write_events

EVENT = {"sales_order_id": "100", "activity": "Create Sales Order", "timestamp": "2024-01-01 08:00:00.000",
         "automation": "Manual", "created_by": "User 1"}
CASE = dict(zip(CASES.columns, case_row("100")))
FXC = {"rate_date": "2024-01-02", "currency": "USD", "raw_value": "1.0956"}
FXA = {"rate_date": "2024-01-02", "currency": "USD", "raw_value": "1.0956", "units_per_eur": 1.0956}
DEFAULTS = {"events": EVENT, "cases": CASE, "fx_csv": FXC, "fx_api": FXA}
LINEAGE_API = {"_doc_id": "d", "_request_key": "k", "_fetched_at": "x"}


def seed(con, source, rows, batch="b1"):
    """Insert Bronze rows (as the loader would) plus a 'loaded' manifest row. rows = list of overrides."""
    batch_id = f"{source}-{batch}"
    for i, over in enumerate(rows, 1):
        rec = {**DEFAULTS[source], **over}
        if source == "fx_api":
            rec = {**rec, **LINEAGE_API}
        cols = list(rec) + ["_batch_id", "_source_file", "_row_number", "_loaded_at"]
        con.execute(
            f"INSERT INTO bronze.{source} ({', '.join(chr(34) + c + chr(34) for c in cols)}) "
            f"VALUES ({', '.join('?' * len(cols))})",
            [*rec.values(), batch_id, "test", i, datetime(2024, 1, 1)])
    con.execute("INSERT INTO bronze.batch_manifest (batch_id, source_name, source_file, source_sha256, source_rows, "
                "loaded_rows, status, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?)",
                [batch_id, source, "test", batch_id, len(rows), len(rows), "loaded",
                 datetime(2024, 1, 1), datetime(2024, 1, 1, 0, 0, int(batch[-1]) if batch[-1].isdigit() else 0)])
    return batch_id


@pytest.fixture
def con(sandbox):
    c = connect(sandbox / "lake" / "dq.duckdb")
    yield c
    c.close()


def clean(con):
    """A fully valid, consistent Bronze: 2 orders, 3 events, 2 fx cells, 2 api observations."""
    seed(con, "cases", [{}, {"sales_order_id": "200"}])
    seed(con, "events", [{}, {"activity": "Create Invoice"}, {"sales_order_id": "200"}])
    seed(con, "fx_csv", [{}, {"currency": "GBP", "raw_value": "N/A"}])
    seed(con, "fx_api", [{}, {"currency": "GBP", "raw_value": "0.86", "units_per_eur": 0.86}])


def result(results, source):
    return next(r for r in results if r.source == source)


def quarantined(con, source):
    return con.execute("SELECT rule_id, reason, bronze_row_number, record_id, raw_record FROM quality.quarantine "
                       "WHERE source_name=? ORDER BY bronze_row_number, rule_id", [source]).fetchall()


def table_fingerprint(con):
    return {t: con.execute(f"SELECT count(*), sum(hash(t)) FROM bronze.{t} t").fetchone()
            for t in ("events", "cases", "fx_csv", "fx_api", "batch_manifest")}


# ------------------------------------------------------------------ valid data
def test_clean_data_has_no_rejections(con):
    clean(con)
    res = run_quality(con)
    assert [(r.source, r.total, r.rejected, r.valid) for r in res] == [
        ("events", 3, 0, 3), ("cases", 2, 0, 2), ("fx_csv", 2, 0, 2), ("fx_api", 2, 0, 2)]
    assert con.execute("SELECT count(*) FROM quality.quarantine").fetchone()[0] == 0
    for s in SOURCES:
        assert con.execute(f"SELECT count(*) FROM quality.{s}_valid").fetchone()[0] == result(res, s).total


def test_allowed_edge_values_are_not_rejected(con):
    seed(con, "cases", [{"so_value": "0"}, {"sales_order_id": "200", "so_value": "1e3"},
                        {"sales_order_id": "300", "so_value": " 12.5 "}])
    seed(con, "events", [{}, {"sales_order_id": "200"}, {"sales_order_id": "300"}])
    seed(con, "fx_csv", [{"raw_value": "N/A"}, {"currency": "GBP", "raw_value": ""}, {"currency": "JPY", "raw_value": "160.5"}])
    seed(con, "fx_api", [{}])
    assert sum(r.rejected for r in run_quality(con)) == 0


# ------------------------------------------------------------------ every rule fires on bad data
BAD = [
    # (rule, source, extra bad rows, expected number of rejected records, reason fragment)
    ("DQ01", "events", [{"sales_order_id": ""}], 1, "Missing sales_order_id"),
    ("DQ01", "events", [{"sales_order_id": "   "}], 1, "Missing sales_order_id"),
    ("DQ01", "events", [{"activity": ""}], 1, "Missing activity"),
    ("DQ02", "events", [{"timestamp": "2024-13-45 00:00:00.000"}], 1, "Invalid or missing timestamp"),
    ("DQ02", "events", [{"timestamp": ""}], 1, "Invalid or missing timestamp"),
    ("DQ02", "events", [{"timestamp": "not a date"}], 1, "not a date"),
    ("DQ02", "events", [{"timestamp": "2024-01-01"}], 1, "Invalid or missing timestamp"),     # date only
    ("DQ02", "events", [{"timestamp": "2024-02-30 10:00:00.000"}], 1, "2024-02-30"),            # impossible day
    ("DQ03", "events", [{}], 1, "Duplicate of an earlier event"),                                # copy of row 1
    ("DQ04", "events", [{"sales_order_id": "999"}], 1, "has no case record"),
    ("DQ05", "cases", [{"sales_order_id": "", "so_customer": "X - 1"}], 1, "Missing sales_order_id"),
    ("DQ05", "cases", [{"sales_order_id": "300", "so_customer": ""}], 1, "Missing customer"),
    ("DQ06", "cases", [{"sales_order_id": "300", "so_value": "abc"}], 1, "Invalid order value: abc"),
    ("DQ06", "cases", [{"sales_order_id": "300", "so_value": ""}], 1, "Invalid order value"),
    ("DQ06", "cases", [{"sales_order_id": "300", "so_value": "-5"}], 1, "Invalid order value: -5"),
    ("DQ06", "cases", [{"sales_order_id": "300", "so_value": "nan"}], 1, "Invalid order value"),
    ("DQ07", "cases", [{"sales_order_id": " 100 "}], 1, "Duplicate sales_order_id"),
    ("DQ08", "cases", [{"sales_order_id": "300", "so_sales_org": "Atlantis"}], 1, "Unmapped sales org: Atlantis"),
    ("DQ08", "cases", [{"sales_order_id": "300", "so_payment_term": "Net 7"}], 1, "Unmapped payment term: Net 7"),
    ("DQ09", "cases", [{"sales_order_id": "300"}], 1, "has no events"),
    ("DQ10", "fx_csv", [{"currency": "JPY", "raw_value": "abc"}], 1, "Invalid exchange rate: abc"),
    ("DQ10", "fx_csv", [{"currency": "JPY", "raw_value": "0"}], 1, "Invalid exchange rate: 0"),
    ("DQ10", "fx_csv", [{"currency": "JPY", "raw_value": "-1.5"}], 1, "Invalid exchange rate: -1.5"),
    ("DQ10", "fx_csv", [{"currency": "JPY", "raw_value": "nan"}], 1, "Invalid exchange rate"),
    ("DQ10", "fx_csv", [{"currency": "JPY", "raw_value": "inf"}], 1, "Invalid exchange rate"),
    ("DQ11", "fx_csv", [{"rate_date": "2024-02-30", "currency": "JPY"}], 1, "Invalid or missing rate date"),
    ("DQ11", "fx_csv", [{"rate_date": "", "currency": "JPY"}], 1, "Invalid or missing rate date"),
    ("DQ11", "fx_csv", [{"rate_date": "01/02/2024", "currency": "JPY"}], 1, "01/02/2024"),
    ("DQ12", "fx_csv", [{"raw_value": "1.2"}], 1, "Duplicate rate for 2024-01-02 USD"),
    ("DQ13", "fx_api", [{"currency": "JPY", "raw_value": "null", "units_per_eur": None}], 1, "Invalid API exchange rate: null"),
    ("DQ13", "fx_api", [{"currency": "JPY", "raw_value": "0", "units_per_eur": 0.0}], 1, "Invalid API exchange rate: 0"),
    ("DQ13", "fx_api", [{"currency": "JPY", "raw_value": "-2", "units_per_eur": -2.0}], 1, "Invalid API exchange rate: -2"),
    ("DQ14", "fx_api", [{"rate_date": "2024-02-30", "currency": "JPY"}], 1, "Invalid or missing rate date"),
    ("DQ15", "fx_api", [{"raw_value": "1.1", "units_per_eur": 1.1}], 1, "Duplicate API rate for 2024-01-02 USD"),
]


@pytest.mark.parametrize("rule,source,extra,n,fragment", BAD, ids=[f"{b[0]}-{i}" for i, b in enumerate(BAD)])
def test_rule_rejects_bad_record_and_keeps_good_ones(con, rule, source, extra, n, fragment):
    clean(con)
    # add the invalid record(s) to a fresh batch of that source: re-seed it with good rows + bad rows
    good = {"events": [{}, {"activity": "Create Invoice"}, {"sales_order_id": "200"}],
            "cases": [{}, {"sales_order_id": "200"}],
            "fx_csv": [{}, {"currency": "GBP", "raw_value": "N/A"}],
            "fx_api": [{}, {"currency": "GBP", "raw_value": "0.86", "units_per_eur": 0.86}]}[source]
    seed(con, source, good + extra, batch="b2")
    if source == "cases" and rule != "DQ09":
        # order 300 must have events, otherwise DQ09 (no events) would also fire
        seed(con, "events", [{}, {"activity": "Create Invoice"}, {"sales_order_id": "200"},
                             {"sales_order_id": "300"}], batch="b2")
    res = run_quality(con)
    r = result(res, source)
    rows = quarantined(con, source)
    hit = [x for x in rows if x[0] == rule]
    assert len(hit) == n, rows
    assert fragment in hit[0][1]
    assert r.rejected == n and r.valid == r.total - n and r.total == len(good) + len(extra)
    assert r.by_rule[rule] == n
    # only the intended rule fired for this source (no collateral rejections)
    assert {x[0] for x in rows} == {rule}
    assert con.execute(f"SELECT count(*) FROM quality.{source}_valid").fetchone()[0] == r.valid


def test_quarantine_row_carries_original_record_and_ids(con):
    seed(con, "cases", [{}, {"sales_order_id": "300", "so_value": "abc"}])
    seed(con, "events", [{}, {"sales_order_id": "300"}])
    run_quality(con, sources=("cases",))
    rule_id, reason, row_no, record_id, raw = quarantined(con, "cases")[0]
    assert (rule_id, row_no, record_id) == ("DQ06", 2, "2")
    assert reason == "Invalid order value: abc"
    original = json.loads(raw)
    assert original["sales_order_id"] == "300" and original["so_value"] == "abc"      # the raw Bronze row
    assert original["_row_number"] == 2 and original["_batch_id"] == "cases-b1"


def test_fx_csv_record_id_identifies_the_cell_not_the_row(con):
    # two cells from the same source row: only the bad one is quarantined
    seed(con, "fx_csv", [{"currency": "USD", "raw_value": "abc"}, {"currency": "GBP", "raw_value": "0.8"}])
    seed(con, "cases", [{}]); seed(con, "events", [{}]); seed(con, "fx_api", [{}])
    run_quality(con)
    q = quarantined(con, "fx_csv")
    assert [(x[0], x[3]) for x in q] == [("DQ10", "1|USD")]            # source row 1, currency USD
    assert con.execute("SELECT currency FROM quality.fx_csv_valid").fetchall() == [("GBP",)]


def test_duplicate_fx_cell_keeps_the_first_copy_in_the_valid_view(con):
    seed(con, "fx_csv", [{"raw_value": "1.1"}, {"raw_value": "1.2"}, {"currency": "GBP", "raw_value": "0.8"}])
    seed(con, "cases", [{}]); seed(con, "events", [{}]); seed(con, "fx_api", [{}])
    run_quality(con)
    assert [(x[0], x[3]) for x in quarantined(con, "fx_csv")] == [("DQ12", "2|USD")]
    assert con.execute("SELECT raw_value FROM quality.fx_csv_valid ORDER BY _row_number").fetchall() == [("1.1",), ("0.8",)]


def test_record_failing_two_rules_is_counted_once(con):
    seed(con, "cases", [{}, {"sales_order_id": "300", "so_customer": "", "so_value": "abc"}])
    seed(con, "events", [{}, {"sales_order_id": "300"}])
    r = result(run_quality(con, sources=("cases",)), "cases")
    assert sorted(x[0] for x in quarantined(con, "cases")) == ["DQ05", "DQ06"]
    assert (r.total, r.rejected, r.valid) == (2, 1, 1)


def test_first_duplicate_is_kept_and_later_copy_rejected(con):
    clean(con)
    seed(con, "events", [{}, {}, {"activity": "Create Invoice"}, {}, {"sales_order_id": "200"}], batch="b2")
    run_quality(con)
    assert [(x[0], x[2]) for x in quarantined(con, "events")] == [("DQ03", 2), ("DQ03", 4)]
    kept = con.execute("SELECT _row_number FROM quality.events_valid ORDER BY 1").fetchall()
    assert kept == [(1,), (3,), (5,)]


# ------------------------------------------------------------------ Bronze untouched, reruns, versions
def test_bronze_is_never_changed(con):
    clean(con)
    seed(con, "events", [{}, {"sales_order_id": ""}, {"timestamp": "bad"}, {}], batch="b2")
    before = table_fingerprint(con)
    run_quality(con)
    run_quality(con)
    assert table_fingerprint(con) == before
    assert con.execute("SELECT count(*) FROM bronze.events WHERE _batch_id='events-b2'").fetchone()[0] == 4


def test_rerun_replaces_quarantine_instead_of_doubling(con):
    clean(con)
    seed(con, "events", [{}, {}, {"sales_order_id": "200"}, {"sales_order_id": "999"}], batch="b2")
    run_quality(con)
    n1 = con.execute("SELECT count(*) FROM quality.quarantine").fetchone()[0]
    run_quality(con)
    assert con.execute("SELECT count(*) FROM quality.quarantine").fetchone()[0] == n1 == 2
    assert con.execute("SELECT count(*) FROM quality.dq_run WHERE source_name='events'").fetchone()[0] == 2   # run history kept
    assert con.execute("SELECT count(DISTINCT dq_run_id) FROM quality.quarantine").fetchone()[0] == 1


def test_new_batch_is_checked_separately_and_views_follow_latest(con):
    clean(con)
    seed(con, "events", [{"sales_order_id": ""}, {}], batch="b2")           # older, bad batch
    run_quality(con)
    assert con.execute("SELECT count(*) FROM quality.quarantine WHERE bronze_batch_id='events-b2'").fetchone()[0] == 1
    seed(con, "events", [{}, {"sales_order_id": "200"}], batch="b3")        # newer, clean batch
    run_quality(con)
    assert con.execute("SELECT DISTINCT _batch_id FROM quality.events_valid").fetchall() == [("events-b3",)]
    assert con.execute("SELECT count(*) FROM quality.quarantine WHERE bronze_batch_id='events-b2'").fetchone()[0] == 1   # history kept


def test_failure_inside_a_run_rolls_back_quarantine(con, monkeypatch):
    clean(con)
    seed(con, "cases", [{}, {"sales_order_id": "300", "so_value": "abc"}], batch="b2")
    import o2c_ext.quality.dq as dq
    monkeypatch.setattr(dq, "load_dq_rules", lambda: [])           # descriptions missing -> error before writing
    with pytest.raises(DataQualityError):
        run_quality(con)
    assert con.execute("SELECT count(*) FROM quality.quarantine").fetchone()[0] == 0


def test_missing_bronze_batches_give_clear_errors(con):
    with pytest.raises(DataQualityError):
        run_quality(con)
    seed(con, "events", [{}])
    with pytest.raises(DataQualityError):                           # events need cases for relationship rule
        run_quality(con, sources=("events",))
    with pytest.raises(DataQualityError):
        run_quality(con, sources=("fx_api",))


# ------------------------------------------------------------------ end to end with the real loader
def test_end_to_end_csv_to_bronze_to_quarantine(con, sandbox):
    loader = BronzeLoader(con)
    loader.load_csv_source("events", write_events(sandbox / "e.csv", [
        ("100", "Create Sales Order", "2024-01-01 08:00:00.000", "Manual", "U1"),
        ("100", "Create Sales Order", "2024-01-01 08:00:00.000", "Manual", "U1"),     # duplicate
        ("100", "Create Invoice", "31/01/2024", "Manual", "U1"),                        # bad date format
        ("", "Issue Goods", "2024-01-02 08:00:00.000", "", ""),                         # no order id
    ]))
    loader.load_csv_source("cases", write_cases(sandbox / "c.csv", [case_row("100"), case_row("200", "x")]))
    seed(con, "fx_csv", [{}]); seed(con, "fx_api", [{}])
    res = run_quality(con)
    ev = result(res, "events")
    assert (ev.total, ev.rejected, ev.valid) == (4, 3, 1)
    assert {x[0] for x in quarantined(con, "events")} == {"DQ01", "DQ02", "DQ03"}
    ca = result(res, "cases")
    assert ca.rejected == 1 and {x[0] for x in quarantined(con, "cases")} == {"DQ06", "DQ09"}   # bad value + no events


# ------------------------------------------------------------------ config and report
def test_rule_catalogue_matches_code():
    yaml_rules = {r["id"]: r for r in load_dq_rules()}
    code_rules = {r.id: r for r in build_rules("c", "e")}
    assert set(yaml_rules) == set(code_rules) and len(yaml_rules) == 15
    assert all(yaml_rules[i]["source"] == code_rules[i].source for i in code_rules)
    assert all(yaml_rules[i]["description"] for i in yaml_rules)


def test_report_shows_totals_reasons_and_example(con):
    clean(con)
    seed(con, "events", [{}, {}, {"sales_order_id": ""}, {"timestamp": "bad"}], batch="b2")
    text = render_report(con, run_quality(con))
    assert "4 Bronze sources" in text.replace("Checked 4", "4").replace("sources, ", "sources ") or "Checked 4 Bronze sources" in text
    assert "| events |" in text and "| 4 | 1 | 3 |" in text            # events: total 4, valid 1, rejected 3
    assert "DQ01" in text and "DQ03" in text and "Missing sales_order_id" in text
    assert "Duplicate of an earlier event row" in text


def test_report_on_clean_data(con):
    clean(con)
    text = render_report(con, run_quality(con))
    assert "0 rejected" in text and "None: no record failed any rule." in text
