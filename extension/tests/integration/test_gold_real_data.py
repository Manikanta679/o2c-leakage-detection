"""Gold built on a COPY of the real Silver DuckDB and reconciled with the legacy SQLite marts (read-only).

Skipped when the real Silver layer has not been built.
"""

from __future__ import annotations

import hashlib
import shutil
import uuid

import duckdb
import pytest

from config.settings import LEGACY_DB_PATH, load_settings, output_path
from o2c_ext.common.legacy_readonly import connect_legacy_readonly
from o2c_ext.gold.build import build_gold
from o2c_ext.gold.verify import verify_gold

SRC = load_settings().duckdb_path


def _ready() -> bool:
    if not (SRC.is_file() and LEGACY_DB_PATH.is_file()):
        return False
    try:
        c = duckdb.connect(str(SRC), read_only=True)
        n = c.execute("SELECT count(*) FROM silver.events").fetchone()[0]
        c.close()
        return n > 0
    except duckdb.Error:
        return False


pytestmark = [pytest.mark.reconciliation, pytest.mark.skipif(not _ready(), reason="real Silver layer not built")]


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def gold():
    base = output_path("local_cloud", "_test_runs", "goldreal_" + uuid.uuid4().hex)
    base.mkdir(parents=True)
    copy = base / "copy.duckdb"
    shutil.copy2(SRC, copy)
    con = duckdb.connect(str(copy))
    upstream = ("bronze.events", "bronze.cases", "silver.events", "silver.cases", "silver.fx_rates_csv", "quality.quarantine")
    fp = lambda: [con.execute(f"SELECT count(*), sum(hash(t)) FROM {t} t").fetchone() for t in upstream]
    legacy_sha = _sha(LEGACY_DB_PATH)
    before = fp()
    result = build_gold(con)
    after = fp()
    legacy = connect_legacy_readonly()
    checks = verify_gold(con, legacy)
    legacy.close()
    yield con, result, checks, before == after, legacy_sha == _sha(LEGACY_DB_PATH)
    con.close()
    shutil.rmtree(base, ignore_errors=True)
    try:
        base.parent.rmdir()
    except OSError:
        pass


def test_row_counts(gold):
    _, res, _, _, _ = gold
    assert res.rows["fact_event"] == 893_834 and res.rows["fact_order"] == 91_746
    assert res.rows["mart_order_kpi"] == 91_746 and res.rows["mart_segment_region"] == 47
    assert res.rows["dim_fx_rate"] == 221_267 and res.rows["dim_calendar"] == 1_127


def test_every_check_including_legacy_comparison_passes(gold):
    _, _, checks, _, _ = gold
    assert len(checks) >= 70
    assert [c.name for c in checks if not c.passed] == []


def test_headline_numbers_match_the_documented_legacy_results(gold):
    con, _, _, _, _ = gold
    assert con.execute("SELECT orders, order_value_eur, orders_with_cash, weighted_actual_dso, weighted_best_possible_dso "
                       "FROM gold.mart_headline").fetchone() == (91_746, 652_887_949.61, 66_106, 44.14, 54.48)
    assert con.execute("SELECT orders_flagged, cash_locked_eur FROM gold.mart_leak_impact ORDER BY rank_hint").fetchall() == [
        (18_915, 1_067_276.0), (22_474, 4_471_867.73), (6_482, 1_929_989.82), (56_046, 96_879_846.53)]


def test_duplicate_impact_is_only_the_event_counts(gold):
    con, _, _, _, _ = gold
    legacy = connect_legacy_readonly()
    try:
        l_inv, l_rew = legacy.execute("SELECT sum(invoice_event_count), sum(rework_event_count) FROM fact_order").fetchone()
    finally:
        legacy.close()
    g_inv, g_rew = con.execute("SELECT sum(invoice_event_count), sum(rework_event_count) FROM gold.fact_order").fetchone()
    assert (l_inv - g_inv, l_rew - g_rew) == (135, 50)


def test_upstream_layers_and_legacy_database_unchanged(gold):
    _, _, _, upstream_same, legacy_same = gold
    assert upstream_same and legacy_same
