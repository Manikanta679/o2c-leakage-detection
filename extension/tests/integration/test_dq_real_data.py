"""Data-quality run on a COPY of the real Bronze DuckDB (the original file is never touched).

Skipped when the real Bronze layer has not been built (python -m o2c_ext.bronze.run).
"""

from __future__ import annotations

import shutil
import uuid

import duckdb
import pytest

from config.settings import load_settings, output_path
from o2c_ext.quality.dq import run_quality

SRC = load_settings().duckdb_path


def _bronze_ready() -> bool:
    if not SRC.is_file():
        return False
    try:
        con = duckdb.connect(str(SRC), read_only=True)
        n = con.execute("SELECT count(*) FROM bronze.batch_manifest WHERE status='loaded'").fetchone()[0]
        con.close()
        return n >= 4
    except duckdb.Error:
        return False


pytestmark = pytest.mark.skipif(not _bronze_ready(), reason="real Bronze layer not built")


@pytest.fixture(scope="module")
def run():
    base = output_path("local_cloud", "_test_runs", "dqreal_" + uuid.uuid4().hex)
    base.mkdir(parents=True)
    copy = base / "copy.duckdb"
    shutil.copy2(SRC, copy)
    con = duckdb.connect(str(copy))
    fp = lambda: {t: con.execute(f"SELECT count(*), sum(hash(t)) FROM bronze.{t} t").fetchone()
                  for t in ("events", "cases", "fx_csv", "fx_api", "batch_manifest")}
    before = fp()
    results = {r.source: r for r in run_quality(con)}
    yield con, results, before, fp()
    con.close()
    shutil.rmtree(base, ignore_errors=True)
    try:
        base.parent.rmdir()
    except OSError:
        pass


def test_bronze_unchanged_by_quality_run(run):
    _, _, before, after = run
    assert before == after


def test_valid_plus_rejected_equals_total_everywhere(run):
    con, results, _, _ = run
    for s, r in results.items():
        assert r.valid + r.rejected == r.total
        assert con.execute(f"SELECT count(*) FROM quality.{s}_valid").fetchone()[0] == r.valid


def test_measured_real_data_findings(run):
    _, r, _, _ = run
    assert (r["events"].total, r["events"].rejected) == (900_113, 6_279)       # exact duplicate events
    assert r["events"].by_rule["DQ03"] == 6_279 and sum(r["events"].by_rule.values()) == 6_279
    assert (r["cases"].total, r["cases"].rejected) == (91_746, 0)
    assert (r["fx_csv"].total, r["fx_csv"].rejected) == (291_551, 0)           # 70,284 'N/A' cells are allowed
    assert (r["fx_api"].total, r["fx_api"].rejected) == (6_408, 0)


def test_quarantined_events_are_true_duplicates_of_kept_rows(run):
    con, _, _, _ = run
    bad = con.execute("""
        SELECT count(*) FROM quality.quarantine q
        JOIN bronze.events t ON t._batch_id = q.bronze_batch_id AND t._row_number = q.bronze_row_number
        WHERE q.source_name='events' AND NOT EXISTS (
            SELECT 1 FROM quality.events_valid v
            WHERE v.sales_order_id = t.sales_order_id AND v.activity = t.activity AND v."timestamp" = t."timestamp"
              AND v.automation = t.automation AND v.created_by = t.created_by AND v._row_number < t._row_number)
    """).fetchone()[0]
    assert bad == 0          # every rejected event has an identical, earlier, kept twin
