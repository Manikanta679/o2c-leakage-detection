"""Pipeline runner tests: order, stop-on-failure, messages, and the final KPI check."""

from __future__ import annotations

import duckdb

from o2c_ext import run_pipeline as rp


def stages(log, fail=None, crash=None):
    def make(name):
        def run():
            log.append(name)
            if name == crash:
                raise RuntimeError("boom")
            return 1 if name == fail else 0
        return name, run
    return [make(n) for n in ("Bronze", "Data quality", "Silver", "Gold")]


def test_default_stages_are_the_four_layers_in_order():
    assert [n for n, _ in rp.default_stages()] == ["Bronze", "Data quality", "Silver", "Gold"]


def test_runs_all_stages_in_order_then_final_check():
    log, msgs = [], []
    code = rp.run_pipeline(stages(log), final=lambda: log.append("final") or 0, out=msgs.append)
    assert code == 0 and log == ["Bronze", "Data quality", "Silver", "Gold", "final"]
    text = "\n".join(msgs)
    assert "[1/5] Bronze" in text and "[4/5] Gold" in text and "[5/5] Final check" in text and "PIPELINE COMPLETE" in text


def test_stops_at_a_failing_stage_and_says_which():
    log, msgs = [], []
    code = rp.run_pipeline(stages(log, fail="Data quality"), final=lambda: log.append("final") or 0, out=msgs.append)
    assert code == 1 and log == ["Bronze", "Data quality"]          # Silver, Gold and the final check never ran
    text = "\n".join(msgs)
    assert "PIPELINE STOPPED: stage 'Data quality' reported failures" in text and "PIPELINE COMPLETE" not in text


def test_stops_when_a_stage_raises():
    log, msgs = [], []
    code = rp.run_pipeline(stages(log, crash="Silver"), final=lambda: 0, out=msgs.append)
    assert code == 1 and log == ["Bronze", "Data quality", "Silver"]
    assert "stage 'Silver' failed with RuntimeError: boom" in "\n".join(msgs)


def test_failing_final_check_fails_the_pipeline():
    msgs = []
    assert rp.run_pipeline(stages([]), final=lambda: 1, out=msgs.append) == 1
    assert "stage 'Final check" in "\n".join(msgs)


def gold_marts(headline=None, leaks=None):
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA gold")
    h = headline or tuple(rp.STAGE7_HEADLINE.values())
    con.execute("CREATE TABLE gold.mart_headline (orders BIGINT, order_value_eur DOUBLE, orders_with_cash BIGINT, "
                "weighted_actual_dso DOUBLE, weighted_best_possible_dso DOUBLE)")
    con.execute("INSERT INTO gold.mart_headline VALUES (?,?,?,?,?)", list(h))
    con.execute("CREATE TABLE gold.mart_leak_impact (rank_hint INT, leak_name VARCHAR, orders_flagged BIGINT, "
                "cash_locked_eur DOUBLE, annual_interest_eur_at_6pct DOUBLE)")
    for rank, row in (leaks or rp.STAGE7_LEAKS).items():
        con.execute("INSERT INTO gold.mart_leak_impact VALUES (?,?,?,?,?)", [rank, *row])
    return con


def test_final_check_passes_on_the_stage7_figures():
    res = rp.final_check(gold_marts())
    assert len(res) == 5 + 4 * 3 and all(ok for *_, ok in res)


def test_final_check_flags_a_changed_kpi():
    res = rp.final_check(gold_marts(headline=(91_746, 652_887_949.61, 66_106, 44.15, 54.48)))
    assert [n for n, *_, ok in res if not ok] == ["weighted_actual_dso"]
    leaks = dict(rp.STAGE7_LEAKS)
    leaks[4] = ("Collection lag after terms", 56_046, 96_879_846.54, 5_812_790.79)
    assert [n for n, *_, ok in rp.final_check(gold_marts(leaks=leaks)) if not ok] == ["Collection lag after terms: cash locked EUR"]
