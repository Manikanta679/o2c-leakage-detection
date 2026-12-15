"""Build the Gold layer from Silver and reconcile it with the legacy SQLite marts.

    python -m o2c_ext.gold.run [--no-legacy] [--fx-source csv|api]

Needs Bronze, the data-quality run and Silver first. The legacy SQLite DB is opened read-only
(only for the comparison). Writes gold.* in the extension DuckDB file and
reports/stage6_gold_reconciliation.md.
"""

from __future__ import annotations

import argparse

from config.settings import load_settings, output_path
from o2c_ext.bronze.loader import connect
from o2c_ext.bronze.verify import latest_batch
from o2c_ext.common.legacy_readonly import connect_legacy_readonly

from .build import GoldError, build_gold
from .verify import COMPARED, COUNT_COLS, compare_table, duplicate_impact, verify_gold


def _money(v) -> str:
    return f"{v:,.2f}"


def render_report(con, result, checks, legacy) -> str:
    ok = all(c.passed for c in checks)
    L = ["# Stage 6: Gold layer and reconciliation with the legacy marts", "",
         f"Result: **{'ALL CHECKS PASSED' if ok else 'FAILURES PRESENT'}** ({sum(c.passed for c in checks)} of {len(checks)})",
         f"Build: `{result.build_id}` (from Silver build `{result.silver_build_id}`, FX source `{result.fx_source}`)", "",
         "## Gold tables", "", "| table | rows |", "|---|---|"]
    L += [f"| gold.{t} | {n:,} |" for t, n in result.rows.items()]
    if legacy is not None:
        L += ["", "## Table by table against the legacy SQLite DB (read-only)", "",
              "Every legacy column is compared for every row. The two event-count columns are compared separately (next section).", "",
              "| legacy table | legacy rows | Gold rows | rows only in one side | rows with a differing value | columns compared |",
              "|---|---|---|---|---|---|"]
        for lname, gname, key in COMPARED:
            r = compare_table(con, legacy, lname, gname, key, ignore=COUNT_COLS)
            L.append(f"| {lname} | {r['legacy_rows']:,} | {r['gold_rows']:,} | {r['only_legacy'] + r['only_gold']} | "
                     f"{r['differing_rows']} | {r['compared_columns']} |")
        fe_l = legacy.execute("SELECT count(*) FROM fact_event").fetchone()[0]
        L.append(f"| fact_event | {fe_l:,} | {result.rows['fact_event']:,} | {fe_l - result.rows['fact_event']:,} | see next section | 6 |")

        L += ["", "## Headline and leak ranking: legacy vs Gold", "",
              "| leak | orders flagged (legacy / Gold) | cash locked EUR (legacy / Gold) | interest @6% EUR (legacy / Gold) |", "|---|---|---|---|"]
        sql = "SELECT leak_name, orders_flagged, cash_locked_eur, annual_interest_eur_at_6pct FROM {}mart_leak_impact ORDER BY rank_hint"
        for a, b in zip(legacy.execute(sql.format("")).fetchall(), con.execute(sql.format("gold.")).fetchall()):
            L.append(f"| {a[0]} | {a[1]:,} / {b[1]:,} | {_money(a[2])} / {_money(b[2])} | {_money(a[3])} / {_money(b[3])} |")
        h = "SELECT orders, order_value_eur, orders_with_cash, weighted_actual_dso, weighted_best_possible_dso FROM {}mart_headline"
        a, b = legacy.execute(h.format("")).fetchone(), con.execute(h.format("gold.")).fetchone()
        L += ["", "| headline | legacy | Gold |", "|---|---|---|"]
        for i, label in enumerate(("orders", "order value EUR", "orders with cash", "weighted actual DSO", "weighted best possible DSO")):
            L.append(f"| {label} | {a[i]:,} | {b[i]:,} |" if i in (0, 2) else f"| {label} | {a[i]:,.2f} | {b[i]:,.2f} |")

        dup = duplicate_impact(con)
        batch = latest_batch(con, "events")
        by_act = con.execute("""SELECT trim(b.activity), count(*), count(DISTINCT trim(b.sales_order_id))
            FROM quality.quarantine z JOIN bronze.events b ON b._batch_id = z.bronze_batch_id AND b._row_number = z.bronze_row_number
            WHERE z.source_name = 'events' AND z.rule_id = 'DQ03' AND z.bronze_batch_id = ? GROUP BY 1 ORDER BY 2 DESC""", [batch]).fetchall()
        L += ["", "## Impact of the quarantined duplicate events", "",
              f"The legacy project keeps {fe_l:,} events; Gold is built from the {result.rows['fact_event']:,} distinct events "
              f"(the {fe_l - result.rows['fact_event']:,} duplicate copies are in quarantine).", "",
              "| duplicate events removed, by activity | events | orders |", "|---|---|---|"]
        L += [f"| {a} | {n:,} | {o:,} |" for a, n, o in by_act]
        n_inv = sum(1 for i, _ in dup.values() if i)
        n_rew = sum(1 for _, r in dup.values() if r)
        L += ["", "What changes in Gold compared with legacy:", "",
              f"- `fact_event` has {fe_l - result.rows['fact_event']:,} fewer rows (exactly the quarantined duplicates; same event ids, same content).",
              f"- `invoice_event_count` is lower by {sum(i for i, _ in dup.values())} in total ({n_inv} orders): duplicated Create Invoice events are counted once.",
              f"- `rework_event_count` is lower by {sum(r for _, r in dup.values())} in total ({n_rew} orders): duplicated Change Material events are counted once.",
              "- Nothing else changes. Order timestamps use MIN/MAX per activity and a duplicate is an identical copy, so every date, "
              "days-between value, flag, EUR value, cash figure and mart total is identical to legacy. The rework flag only tests count > 0, "
              "and the original event is still there.",
              "- `invoice_event_count` is shown in `mart_order_kpi` but is not used by any flag or KPI formula."]
    L += ["", "## All checks", "", "| check | expected | actual | result | detail |", "|---|---|---|---|---|"]
    L += [f"| {c.name} | {c.expected} | {c.actual} | {'PASS' if c.passed else '**FAIL**'} | {c.detail} |" for c in checks]
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build and verify the Gold layer")
    ap.add_argument("--no-legacy", action="store_true", help="skip the read-only comparison with the legacy DB")
    ap.add_argument("--fx-source", choices=("csv", "api"), default=None, help="default: FX_SOURCE from .env (csv)")
    args = ap.parse_args(argv)
    settings = load_settings()
    con = connect(settings.duckdb_path)
    try:
        result = build_gold(con, fx_source=args.fx_source or settings.fx_source)
    except GoldError as e:
        print(f"FAILED: {e}")
        return 1
    for t, n in result.rows.items():
        print(f"gold.{t:20s} {n:>9,} rows")
    legacy = None if args.no_legacy else connect_legacy_readonly()
    try:
        checks = verify_gold(con, legacy)
        path = output_path("reports", "stage6_gold_reconciliation.md")
        path.write_text(render_report(con, result, checks, legacy), encoding="utf-8")
    finally:
        if legacy is not None:
            legacy.close()
    for c in checks:
        print(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}: expected={c.expected} actual={c.actual}")
    print(f"Report: reports/{path.name}")
    con.close()
    return 0 if all(c.passed for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
