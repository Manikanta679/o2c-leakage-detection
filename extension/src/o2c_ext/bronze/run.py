"""Bronze build CLI.

    python -m o2c_ext.bronze.run [--only events cases fx_csv fx_api] [--verify]

Reads the raw CSVs from the legacy data/raw folder (read-only), the ECB API documents from the
local document store, and writes to extension/lakehouse/o2c_extension.duckdb. Safe to re-run:
identical sources are recorded as duplicate_skipped.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from config.settings import LEGACY_RAW_DIR, load_settings, output_path
from o2c_ext.common.legacy_readonly import connect_legacy_readonly
from o2c_ext.docstore.factory import get_docstore

from .loader import BronzeError, BronzeLoader, connect
from .schema import CSV_SPECS, FX_CSV_FILENAME, SCHEMA
from .verify import render_report, verify_bronze


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the Bronze layer in DuckDB")
    ap.add_argument("--only", nargs="+", choices=["events", "cases", "fx_csv", "fx_api"])
    ap.add_argument("--raw-dir", default=str(LEGACY_RAW_DIR))
    ap.add_argument("--verify", action="store_true", help="verify against expected counts and the legacy DB (read-only)")
    args = ap.parse_args(argv)

    s = load_settings()
    s.reports_dir.mkdir(parents=True, exist_ok=True)
    con = connect(s.duckdb_path)
    loader = BronzeLoader(con, get_docstore(s))
    raw = Path(args.raw_dir)
    wanted = args.only or ["events", "cases", "fx_csv", "fx_api"]
    code = 0
    for name in wanted:
        try:
            if name in CSV_SPECS:
                results = [loader.load_csv_source(name, raw / CSV_SPECS[name].filename)]
            elif name == "fx_csv":
                results = [loader.load_fx_csv(raw / FX_CSV_FILENAME)]
            else:
                results = loader.load_fx_api(s.mongodb_fx_collection)
        except BronzeError as e:
            print(f"{name:7s} FAILED   {type(e).__name__}: {e}")
            code = 1
            continue
        for r in results:
            extra = f" (same as {r.duplicate_of})" if r.duplicate_of else ""
            print(f"{r.source_name:7s} {r.status:17s} source_rows={r.source_rows:>9,} loaded={r.loaded_rows:>9,} {r.batch_id}{extra}")

    if args.verify:
        legacy = connect_legacy_readonly()
        try:
            checks = verify_bronze(con, legacy)
        finally:
            legacy.close()
        batches = con.execute(
            f"SELECT source_name, batch_id, source_rows, loaded_rows, status FROM {SCHEMA}.batch_manifest "
            "WHERE status='loaded' ORDER BY source_name, finished_at").fetchall()
        report = output_path("reports", "stage3_bronze_verification.md")
        report.write_text(render_report(checks, batches), encoding="utf-8")
        for c in checks:
            print(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}: expected={c.expected} actual={c.actual}")
        print(f"Report: reports/{report.name}")
        if not all(c.passed for c in checks):
            code = 1
    con.close()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
