"""Bronze verification: loaded counts against the expected figures and the legacy project.

Reads the legacy SQLite DB ONLY through the read-only helper. Nothing here is a transformation:
it measures what Bronze holds and compares it with independent numbers.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import duckdb

from config.settings import PROJECT_ROOT
from o2c_ext.bronze.loader import _sha256
from o2c_ext.bronze.schema import SCHEMA

# Figures given for the project (and documented in the legacy docs / Stage 2 report).
EXPECTED = {"events": 900_113, "cases": 91_746, "fx_api": 6_408, "fx_csv_vs_api_window": 6_408}


@dataclass(frozen=True)
class Check:
    name: str
    expected: object
    actual: object
    passed: bool
    detail: str = ""


def latest_batch(con: duckdb.DuckDBPyConnection, source_name: str) -> str | None:
    r = con.execute(
        f"SELECT batch_id FROM {SCHEMA}.batch_manifest WHERE source_name=? AND status='loaded' "
        "ORDER BY finished_at DESC, batch_id DESC LIMIT 1", [source_name]).fetchone()
    return r[0] if r else None


def _scalar(con, sql: str, params=None):
    return con.execute(sql, params or []).fetchone()[0]


def verify_bronze(con: duckdb.DuckDBPyConnection, legacy: sqlite3.Connection | None = None,
                  expected: dict | None = None, check_source_files: bool = True) -> list[Check]:
    exp = {**EXPECTED, **(expected or {})}
    out: list[Check] = []
    add = lambda name, e, a, detail="": out.append(Check(name, e, a, e == a, detail))

    batches = {s: latest_batch(con, s) for s in ("events", "cases", "fx_csv", "fx_api")}
    for s, b in batches.items():
        if b is None:
            out.append(Check(f"{s}: a loaded batch exists", True, False, False, "nothing loaded"))
    if any(b is None for b in batches.values()):
        return out
    ev, ca, fc, fa = (batches[k] for k in ("events", "cases", "fx_csv", "fx_api"))

    # --- counts: Bronze vs expected figures vs legacy raw tables
    n_ev = _scalar(con, f"SELECT count(*) FROM {SCHEMA}.events WHERE _batch_id=?", [ev])
    n_ca = _scalar(con, f"SELECT count(*) FROM {SCHEMA}.cases WHERE _batch_id=?", [ca])
    n_fa = _scalar(con, f"SELECT count(*) FROM {SCHEMA}.fx_api WHERE _batch_id=?", [fa])
    n_fx_cells = _scalar(con, f"SELECT count(*) FROM {SCHEMA}.fx_csv WHERE _batch_id=?", [fc])
    n_fx_valid = _scalar(
        con, f"""SELECT count(*) FROM {SCHEMA}.fx_csv WHERE _batch_id=?
                 AND try_cast(raw_value AS DOUBLE) > 0 AND isfinite(try_cast(raw_value AS DOUBLE))""", [fc])
    add("events rows == expected", exp["events"], n_ev)
    add("cases rows == expected", exp["cases"], n_ca)
    add("ECB API observations == expected", exp["fx_api"], n_fa)
    if legacy is not None:
        add("events rows == legacy raw_event", legacy.execute("SELECT count(*) FROM raw_event").fetchone()[0], n_ev)
        add("cases rows == legacy raw_case", legacy.execute("SELECT count(*) FROM raw_case").fetchone()[0], n_ca)
        add("FX CSV valid rates (numeric, >0) == legacy raw_fx",
            legacy.execute("SELECT count(*) FROM raw_fx").fetchone()[0], n_fx_valid,
            f"Bronze keeps all {n_fx_cells} cells incl. N/A and blanks")

    # --- cross-source: API window vs CSV (should reproduce the Stage 2 report)
    win = _scalar(
        con, f"""SELECT count(*) FROM {SCHEMA}.fx_api a JOIN {SCHEMA}.fx_csv c
                 ON c.rate_date=a.rate_date AND c.currency=a.currency AND c._batch_id=?
                 WHERE a._batch_id=? AND try_cast(c.raw_value AS DOUBLE) = a.units_per_eur""", [fc, fa])
    add("API observations equal to CSV (same date+currency)", exp["fx_csv_vs_api_window"], win,
        f"of {n_fa} API observations")

    # --- lineage integrity
    for table, b, label in (("events", ev, "events"), ("cases", ca, "cases"),
                            ("fx_csv", fc, "fx_csv"), ("fx_api", fa, "fx_api")):
        mn, mx, n, d = con.execute(
            f"SELECT min(_row_number), max(_row_number), count(*), count(DISTINCT _row_number) "
            f"FROM {SCHEMA}.{table} WHERE _batch_id=?", [b]).fetchone()
        if table == "fx_csv":      # one source row yields several cells: row numbers repeat by design
            add(f"{label}: row numbers start at 1", 1, mn)
        else:
            add(f"{label}: row numbers are 1..N without gaps", (1, n, n), (mn, mx, d))
    for table, cols in (("events", ("sales_order_id", "activity", "timestamp")), ("cases", ("sales_order_id",))):
        b = ev if table == "events" else ca
        nulls = _scalar(con, f"SELECT count(*) FROM {SCHEMA}.{table} WHERE _batch_id=? AND (" +
                        " OR ".join(f'"{c}" IS NULL' for c in cols) + ")", [b])
        add(f"{table}: no NULL in key columns (raw values kept verbatim)", 0, nulls)
    add("batch_manifest rows == loaded rows for latest batches", True, all(
        con.execute(f"SELECT loaded_rows FROM {SCHEMA}.batch_manifest WHERE batch_id=?", [b]).fetchone()[0] == n
        for b, n in ((ev, n_ev), (ca, n_ca), (fa, n_fa), (fc, n_fx_cells))))

    # --- data-shape facts straight from Bronze (no transformation)
    add("events: distinct orders == cases rows", n_ca,
        _scalar(con, f"SELECT count(DISTINCT sales_order_id) FROM {SCHEMA}.events WHERE _batch_id=?", [ev]))
    add("events with no matching case", 0, _scalar(
        con, f"""SELECT count(*) FROM {SCHEMA}.events e ANTI JOIN {SCHEMA}.cases c
                 ON c.sales_order_id=e.sales_order_id AND c._batch_id=? WHERE e._batch_id=?""", [ca, ev]))
    add("cases with no events", 0, _scalar(
        con, f"""SELECT count(*) FROM {SCHEMA}.cases c ANTI JOIN {SCHEMA}.events e
                 ON c.sales_order_id=e.sales_order_id AND e._batch_id=? WHERE c._batch_id=?""", [ev, ca]))

    # --- traceability: source files still byte-identical to what was loaded
    if check_source_files:
        for s in ("events", "cases", "fx_csv"):
            f, sha = con.execute(f"SELECT source_file, source_sha256 FROM {SCHEMA}.batch_manifest WHERE batch_id=?",
                                 [batches[s]]).fetchone()
            p = Path(f) if Path(f).is_absolute() else PROJECT_ROOT / f
            now = _sha256(p)[0] if p.is_file() else "MISSING"
            add(f"{s}: source file unchanged since load (SHA-256)", sha, now, f)
    return out


def render_report(checks: list[Check], batches: list[tuple]) -> str:
    ok = all(c.passed for c in checks)
    lines = ["# Stage 3: Bronze verification", "", f"Result: **{'ALL CHECKS PASSED' if ok else 'FAILURES PRESENT'}**",
             "", "## Loaded batches", "", "| source | batch | source rows | loaded rows | status |", "|---|---|---|---|---|"]
    lines += [f"| {s} | {b} | {sr} | {lr} | {st} |" for s, b, sr, lr, st in batches]
    lines += ["", "## Checks", "", "| check | expected | actual | result | detail |", "|---|---|---|---|---|"]
    lines += [f"| {c.name} | {c.expected} | {c.actual} | {'PASS' if c.passed else '**FAIL**'} | {c.detail} |" for c in checks]
    return "\n".join(lines) + "\n"
