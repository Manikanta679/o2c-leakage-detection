"""Silver on a COPY of the real Bronze+quality DuckDB, verified against the legacy DB (read-only).

Skipped when the real Bronze/quality layers have not been built.
"""

from __future__ import annotations

import shutil
import uuid

import duckdb
import pytest

from config.settings import LEGACY_DB_PATH, load_settings, output_path
from o2c_ext.common.legacy_readonly import connect_legacy_readonly
from o2c_ext.quality.dq import run_quality
from o2c_ext.silver.build import build_silver
from o2c_ext.silver.verify import verify_silver

SRC = load_settings().duckdb_path


def _ready() -> bool:
    if not (SRC.is_file() and LEGACY_DB_PATH.is_file()):
        return False
    try:
        c = duckdb.connect(str(SRC), read_only=True)
        n = c.execute("SELECT count(*) FROM bronze.batch_manifest WHERE status='loaded'").fetchone()[0]
        c.close()
        return n >= 4
    except duckdb.Error:
        return False


pytestmark = pytest.mark.skipif(not _ready(), reason="real Bronze layer not built")


@pytest.fixture(scope="module")
def silver():
    base = output_path("local_cloud", "_test_runs", "silverreal_" + uuid.uuid4().hex)
    base.mkdir(parents=True)
    copy = base / "copy.duckdb"
    shutil.copy2(SRC, copy)
    con = duckdb.connect(str(copy))
    run_quality(con)
    before = {t: con.execute(f"SELECT count(*), sum(hash(t)) FROM bronze.{t} t").fetchone()
              for t in ("events", "cases", "fx_csv", "fx_api")}
    result = build_silver(con)
    after = {t: con.execute(f"SELECT count(*), sum(hash(t)) FROM bronze.{t} t").fetchone()
             for t in ("events", "cases", "fx_csv", "fx_api")}
    legacy = connect_legacy_readonly()
    checks = verify_silver(con, legacy)
    legacy.close()
    yield con, result, checks, before, after
    con.close()
    shutil.rmtree(base, ignore_errors=True)
    try:
        base.parent.rmdir()
    except OSError:
        pass


def test_row_counts(silver):
    _, res, _, _, _ = silver
    assert res.rows == {"events": 893_834, "cases": 91_746, "fx_rates_csv": 221_267, "fx_rates_api": 6_408}


def test_all_checks_including_legacy_pass(silver):
    _, _, checks, _, _ = silver
    assert len(checks) >= 25
    assert [c.name for c in checks if not c.passed] == []


def test_bronze_unchanged_by_silver_build(silver):
    _, _, _, before, after = silver
    assert before == after
