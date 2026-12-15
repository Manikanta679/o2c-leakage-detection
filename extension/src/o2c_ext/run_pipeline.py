"""Run the whole O2C extension pipeline with one command.

    python -m o2c_ext.run_pipeline

Order: Bronze -> Data Quality -> Silver -> Gold, then a final check of the Gold KPIs against the
verified Stage 7 figures. Each stage is the existing ``run`` module of that layer (nothing is
re-implemented here). The pipeline stops at the first stage that fails. Safe to rerun: Bronze
skips sources it has already loaded, and the later layers replace their own output.

Reads the legacy CSVs and the legacy SQLite DB read-only. FX source stays ``csv`` (``.env``).
"""

from __future__ import annotations

import sys
import time
import traceback
from typing import Callable

import duckdb

from config.settings import load_settings

# Gold KPIs verified against the legacy project in Stage 7 (reports/stage7_final_validation.md).
STAGE7_HEADLINE = {"orders": 91_746, "order_value_eur": 652_887_949.61, "orders_with_cash": 66_106,
                   "weighted_actual_dso": 44.14, "weighted_best_possible_dso": 54.48}
STAGE7_LEAKS = {  # rank -> (orders flagged, cash locked EUR, interest EUR)
    1: ("Billing lag", 18_915, 1_067_276.00, 64_036.56),
    2: ("Dispute / rework loops", 22_474, 4_471_867.73, 268_312.06),
    3: ("Holds (delivery / credit-style)", 6_482, 1_929_989.82, 115_799.39),
    4: ("Collection lag after terms", 56_046, 96_879_846.53, 5_812_790.79)}


def default_stages() -> list[tuple[str, Callable[[], int]]]:
    from o2c_ext.bronze import run as bronze
    from o2c_ext.gold import run as gold
    from o2c_ext.quality import run as quality
    from o2c_ext.silver import run as silver
    return [("Bronze", lambda: bronze.main(["--verify"])),
            ("Data quality", lambda: quality.main()),
            ("Silver", lambda: silver.main([])),
            ("Gold", lambda: gold.main([]))]


def final_check(con) -> list[tuple[str, object, object, bool]]:
    """Compare Gold's headline and leak marts with the Stage 7 figures. Returns (name, expected, actual, ok)."""
    out = []
    h = con.execute("SELECT orders, order_value_eur, orders_with_cash, weighted_actual_dso, weighted_best_possible_dso "
                    "FROM gold.mart_headline").fetchone()
    for (name, exp), act in zip(STAGE7_HEADLINE.items(), h):
        out.append((name, exp, act, abs(act - exp) < 0.005))
    leaks = {r[0]: r[1:] for r in con.execute(
        "SELECT rank_hint, leak_name, orders_flagged, cash_locked_eur, annual_interest_eur_at_6pct FROM gold.mart_leak_impact").fetchall()}
    for rank, (name, orders, cash, interest) in STAGE7_LEAKS.items():
        got = leaks.get(rank, (None, None, None, None))
        out.append((f"{name}: orders flagged", orders, got[1], got[1] == orders))
        out.append((f"{name}: cash locked EUR", cash, got[2], got[2] is not None and abs(got[2] - cash) < 0.005))
        out.append((f"{name}: interest @6% EUR", interest, got[3], got[3] is not None and abs(got[3] - interest) < 0.005))
    return out


def _gold_final_check() -> int:
    con = duckdb.connect(str(load_settings().duckdb_path), read_only=True)
    try:
        results = final_check(con)
    finally:
        con.close()
    for name, exp, act, ok in results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: expected={exp:,} actual={act:,}")
    return 0 if all(r[3] for r in results) else 1


def run_pipeline(stages=None, final=None, out=print) -> int:
    """Run the stages in order; stop at the first failure. Returns 0 on success, 1 otherwise."""
    stages = default_stages() if stages is None else stages
    steps = [*stages, ("Final check (Gold vs Stage 7 figures)", final or _gold_final_check)]
    started = time.time()
    for i, (name, fn) in enumerate(steps, 1):
        out(f"\n=== [{i}/{len(steps)}] {name} ===")
        t = time.time()
        try:
            code = fn()
        except Exception as e:                                   # a stage crashed: say where, then stop
            out(traceback.format_exc().rstrip())
            out(f"\nPIPELINE STOPPED: stage '{name}' failed with {type(e).__name__}: {e}")
            out(f"Stages after '{name}' were not run. Fix the problem and run the same command again.")
            return 1
        if code:
            out(f"\nPIPELINE STOPPED: stage '{name}' reported failures (exit code {code}). See the messages above.")
            out(f"Stages after '{name}' were not run. Fix the problem and run the same command again.")
            return 1
        out(f"--- {name}: OK ({time.time() - t:.1f}s)")
    out(f"\nPIPELINE COMPLETE: all {len(steps)} steps passed in {time.time() - started:.0f}s.")
    return 0


def main() -> int:
    return run_pipeline()


if __name__ == "__main__":
    sys.exit(main())
