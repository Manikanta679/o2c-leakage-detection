"""Bronze on the REAL source files (read-only), loaded into a throw-away DuckDB in the sandbox.

Skipped automatically when the raw files, the legacy DB or the Stage 2 API document are absent.
"""

from __future__ import annotations

import csv
import shutil

import pytest

from config.settings import LEGACY_DB_PATH, LEGACY_RAW_DIR, load_settings
from o2c_ext.bronze.loader import BronzeLoader, connect
from o2c_ext.bronze.schema import CASES, EVENTS, FX_CSV_FILENAME
from o2c_ext.bronze.verify import verify_bronze
from o2c_ext.common.legacy_readonly import connect_legacy_readonly
from o2c_ext.docstore.local_json import LocalJsonDocStore

RAW = {n: LEGACY_RAW_DIR / f for n, f in
       (("events", EVENTS.filename), ("cases", CASES.filename), ("fx", FX_CSV_FILENAME))}
SETTINGS = load_settings()
API_DIR = SETTINGS.local_docstore_root / SETTINGS.mongodb_fx_collection

pytestmark = pytest.mark.skipif(
    not (all(p.is_file() for p in RAW.values()) and LEGACY_DB_PATH.is_file() and API_DIR.is_dir()
         and any(API_DIR.glob("*.json"))),
    reason="real source files / legacy DB / Stage 2 API document not available",
)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    from config.settings import output_path
    import uuid
    base = output_path("local_cloud", "_test_runs", "real_" + uuid.uuid4().hex)
    base.mkdir(parents=True)
    docs = base / "docs"
    shutil.copytree(API_DIR, docs / SETTINGS.mongodb_fx_collection)       # copy; original untouched
    ds = LocalJsonDocStore(docs)
    con = connect(base / "lake" / "real.duckdb")
    loader = BronzeLoader(con, ds)
    results = {
        "events": loader.load_csv_source("events", RAW["events"]),
        "cases": loader.load_csv_source("cases", RAW["cases"]),
        "fx_csv": loader.load_fx_csv(RAW["fx"]),
        "fx_api": loader.load_fx_api(SETTINGS.mongodb_fx_collection)[0],
    }
    yield con, loader, results
    con.close()
    shutil.rmtree(base, ignore_errors=True)
    try:
        base.parent.rmdir()
    except OSError:
        pass


def test_expected_row_counts(built):
    _, _, r = built
    assert (r["events"].source_rows, r["events"].loaded_rows) == (900_113, 900_113)
    assert (r["cases"].source_rows, r["cases"].loaded_rows) == (91_746, 91_746)
    assert (r["fx_api"].source_rows, r["fx_api"].loaded_rows) == (6_408, 6_408)
    assert r["fx_csv"].source_rows == r["fx_csv"].loaded_rows


def test_full_verification_against_legacy_passes(built):
    con, _, _ = built
    legacy = connect_legacy_readonly()
    try:
        checks = verify_bronze(con, legacy)
    finally:
        legacy.close()
    failed = [c for c in checks if not c.passed]
    assert failed == [], failed


def test_reloading_real_sources_is_a_duplicate(built):
    _, loader, _ = built
    assert loader.load_csv_source("events", RAW["events"]).status == "duplicate_skipped"
    assert loader.load_fx_csv(RAW["fx"]).status == "duplicate_skipped"


def test_row_order_matches_file_order_at_both_ends(built):
    con, _, _ = built
    with RAW["events"].open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=";"))[1:]
    head = con.execute("SELECT sales_order_id, activity, \"timestamp\" FROM bronze.events ORDER BY _row_number LIMIT 3").fetchall()
    tail = con.execute("SELECT sales_order_id, activity, \"timestamp\" FROM bronze.events ORDER BY _row_number DESC LIMIT 3").fetchall()
    assert [tuple(r[:3]) for r in rows[:3]] == head
    assert [tuple(r[:3]) for r in rows[-3:][::-1]] == tail


def test_source_files_untouched_by_loading(built):
    # sizes and hashes recorded at load time equal the files on disk now
    con, _, _ = built
    from o2c_ext.bronze.loader import _sha256
    for src in ("events", "cases", "fx_csv"):
        sha = con.execute("SELECT source_sha256 FROM bronze.batch_manifest WHERE source_name=? AND status='loaded'", [src]).fetchone()[0]
        path = RAW["fx" if src == "fx_csv" else src]
        assert _sha256(path)[0] == sha
