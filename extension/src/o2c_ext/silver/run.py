"""Build the Silver layer from the checked Bronze data and verify it.

    python -m o2c_ext.silver.run [--no-legacy]

Needs the Bronze build and the data-quality run first. Reads the legacy SQLite DB only
read-only (for verification). Writes silver.* in the extension DuckDB file and
reports/stage5_silver_verification.md.
"""

from __future__ import annotations

import argparse

from config.settings import load_settings, output_path
from o2c_ext.bronze.loader import connect
from o2c_ext.common.legacy_readonly import connect_legacy_readonly

from .build import SilverError, build_silver
from .verify import verify_silver


def render_report(result, checks) -> str:
    ok = all(c.passed for c in checks)
    lines = ["# Stage 5: Silver verification", "", f"Result: **{'ALL CHECKS PASSED' if ok else 'FAILURES PRESENT'}**",
             f"Build: `{result.build_id}`", "", "## Tables", "", "| table | rows | built from Bronze batch |", "|---|---|---|"]
    src = {"events": "events", "cases": "cases", "fx_rates_csv": "fx_csv", "fx_rates_api": "fx_api"}
    lines += [f"| silver.{t} | {n:,} | {result.batches[src[t]]} |" for t, n in result.rows.items()]
    lines += ["", "## Checks", "", "| check | expected | actual | result | detail |", "|---|---|---|---|---|"]
    lines += [f"| {c.name} | {c.expected} | {c.actual} | {'PASS' if c.passed else '**FAIL**'} | {c.detail} |" for c in checks]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build and verify the Silver layer")
    ap.add_argument("--no-legacy", action="store_true", help="skip the read-only comparison with the legacy DB")
    args = ap.parse_args(argv)
    con = connect(load_settings().duckdb_path)
    try:
        result = build_silver(con)
    except SilverError as e:
        print(f"FAILED: {e}")
        return 1
    for t, n in result.rows.items():
        print(f"silver.{t:13s} {n:>9,} rows")
    legacy = None if args.no_legacy else connect_legacy_readonly()
    try:
        checks = verify_silver(con, legacy)
    finally:
        if legacy is not None:
            legacy.close()
    for c in checks:
        print(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}: expected={c.expected} actual={c.actual}")
    path = output_path("reports", "stage5_silver_verification.md")
    path.write_text(render_report(result, checks), encoding="utf-8")
    print(f"Report: reports/{path.name}")
    con.close()
    return 0 if all(c.passed for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
