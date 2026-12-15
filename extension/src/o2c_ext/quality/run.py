"""Run the data-quality checks on the latest Bronze batches.

    python -m o2c_ext.quality.run

Reads Bronze, writes only quality.* tables/views in the extension DuckDB file and
reports/stage4_data_quality.md. Safe to re-run (replaces the quarantine of the same batch).
"""

from __future__ import annotations

from config.settings import load_settings, output_path
from o2c_ext.bronze.loader import connect

from .dq import DataQualityError, run_quality
from .report import render_report


def main() -> int:
    s = load_settings()
    con = connect(s.duckdb_path)
    try:
        results = run_quality(con)
    except DataQualityError as e:
        print(f"FAILED: {e}")
        return 1
    for r in results:
        print(f"{r.source:7s} total={r.total:>9,} valid={r.valid:>9,} rejected={r.rejected:>7,}  "
              + ", ".join(f"{k}={v}" for k, v in r.by_rule.items() if v))
    path = output_path("reports", "stage4_data_quality.md")
    path.write_text(render_report(con, results), encoding="utf-8")
    print(f"Report: reports/{path.name}")
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
