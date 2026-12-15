"""Stage 0 safety tests.

1. The legacy SQLite DB is only ever opened read-only.
2. No existing project file is modified.
3. Everything generated is restricted to extension/.
"""

from __future__ import annotations

import sqlite3
import subprocess
import tempfile
from pathlib import Path

import pytest

from config import settings
from config.settings import EXTENSION_ROOT, LEGACY_DB_PATH, PROJECT_ROOT, ConfigError
from o2c_ext.common.legacy_readonly import connect_legacy_readonly, readonly_uri
from tests.safety import baseline

pytestmark = pytest.mark.skipif(
    not LEGACY_DB_PATH.is_file(), reason="legacy SQLite database not present"
)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
    ).stdout


# ---------------------------------------------------------------- 1. read-only access

def test_uri_uses_mode_ro():
    assert readonly_uri().endswith("?mode=ro")


def test_reads_work_and_connection_is_query_only():
    con = connect_legacy_readonly()
    try:
        assert con.execute("SELECT COUNT(*) FROM fact_order").fetchone()[0] > 0
        assert con.execute("PRAGMA query_only").fetchone()[0] == 1
    finally:
        con.close()


@pytest.mark.parametrize(
    "stmt",
    [
        "CREATE TABLE zz_should_fail (x INTEGER)",
        "INSERT INTO dim_order_type VALUES ('zz')",
        "UPDATE fact_order SET order_value = 0",
        "DELETE FROM fact_order",
        "DROP TABLE dim_order_type",
    ],
)
def test_write_attempts_fail(stmt):
    con = connect_legacy_readonly()
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute(stmt)
    finally:
        con.close()


def test_connection_cannot_disable_query_only_to_write_the_file():
    """Even if query_only is switched off, mode=ro at file level still blocks writes."""
    con = sqlite3.connect(readonly_uri(), uri=True)  # mode=ro only, no PRAGMA
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("CREATE TABLE zz_should_fail (x INTEGER)")
    finally:
        con.close()


def test_helper_does_not_create_missing_database(tmp_path):
    missing = tmp_path / "nope.db"
    with pytest.raises(FileNotFoundError):
        connect_legacy_readonly(missing)
    assert not missing.exists()


def test_legacy_db_bytes_unchanged_after_read_and_failed_writes():
    before = baseline.sha256(LEGACY_DB_PATH)
    con = connect_legacy_readonly()
    con.execute("SELECT COUNT(*) FROM fact_event").fetchone()
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM fact_event")
    con.close()
    assert baseline.sha256(LEGACY_DB_PATH) == before


# ---------------------------------------------------------------- 2. no existing file modified

def test_legacy_ignored_files_match_stage0_baseline():
    """Git cannot see git-ignored files (DB, raw CSVs, Power BI model CSVs, .pbix).
    Compare against the fingerprint captured at the start of Stage 0."""
    expected = baseline.load_baseline()
    actual = baseline.fingerprint()
    assert actual["legacy_db_sha256"] == expected["legacy_db_sha256"]
    assert actual["files"] == expected["files"]


def test_no_tracked_file_modified_or_deleted():
    changed = _git("diff", "--name-only", "HEAD").split()
    assert changed == [], f"Tracked files modified: {changed}"


def test_all_git_changes_are_inside_extension():
    status = _git("status", "--porcelain", "--untracked-files=all")
    outside = []
    for line in status.splitlines():
        path = line[3:].strip().strip('"')
        if " -> " in path:                     # rename
            path = path.split(" -> ")[-1]
        if not path.startswith("extension/"):
            outside.append(line)
    assert outside == [], f"Changes outside extension/: {outside}"


# ---------------------------------------------------------------- 3. outputs restricted to extension/

def test_all_configured_output_paths_inside_extension():
    s = settings.load_settings(env_file=Path(tempfile.gettempdir()) / "no_such.env")
    for p in (s.duckdb_path, s.local_blob_root, s.local_docstore_root,
              s.quarantine_dir, s.reports_dir):
        assert settings.is_inside_extension(p), p
        assert p.relative_to(EXTENSION_ROOT).parts[0] in settings.WRITABLE_DIRS


@pytest.mark.parametrize(
    "parts",
    [
        ("..", "data", "clean", "x.db"),
        ("..", "powerbi", "model", "x.csv"),
        ("..", "docs", "x.md"),
        ("config", "x.yaml"),      # inside extension/, but not a data-output dir
        ("src", "x.py"),
    ],
)
def test_output_path_refuses_unsafe_locations(parts):
    with pytest.raises(ConfigError):
        settings.output_path(*parts)


def test_output_path_accepts_allowed_dirs():
    for d in settings.WRITABLE_DIRS:
        assert settings.is_inside_extension(settings.output_path(d, "x.bin"))


def test_gitignore_excludes_secrets_and_generated_data():
    must_be_ignored = [
        "extension/.env",
        "extension/.venv/Scripts/python.exe",
        "extension/lakehouse/o2c_extension.duckdb",
        "extension/lakehouse/silver/orders.parquet",
        "extension/local_cloud/blob/o2c-raw/OTC_Cases_92k.csv",
        "extension/local_cloud/docstore/fx.json",
        "extension/quarantine_out/events_rejected.csv",
    ]
    for p in must_be_ignored:
        r = subprocess.run(
            ["git", "check-ignore", "-q", p], cwd=PROJECT_ROOT, capture_output=True
        )
        assert r.returncode == 0, f"{p} is NOT git-ignored"


def test_env_example_has_placeholders_only():
    text = (EXTENSION_ROOT / ".env.example").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("MONGODB_URI"):
            value = line.split("=", 1)[1].split("#", 1)[0].strip()
            assert value.startswith("<") and value.endswith(">"), line
    assert "AccountKey=" not in text and "mongodb+srv://" not in text
    assert "CONNECTION_STRING" not in text and "sig=" not in text and "SharedAccessSignature" not in text
    url = next(l for l in text.splitlines() if l.startswith("AZURE_STORAGE_ACCOUNT_URL=")).split("=", 1)[1]
    assert url.startswith("https://") and "?" not in url and "@" not in url        # public address only, no secret


# ---------------------------------------------------------------- config sanity

def test_default_settings_are_local_first_and_connect_nowhere(monkeypatch):
    # extension/.env (Azure settings) may have been loaded into the process by other test modules
    for v in ("BLOB_BACKEND", "DOCSTORE_BACKEND", "FX_SOURCE", "AZURE_STORAGE_ACCOUNT_URL",
              "AZURE_RAW_CONTAINER", "AZURE_INTERACTIVE_BROWSER_LOGIN"):
        monkeypatch.delenv(v, raising=False)
    s = settings.load_settings(env_file=Path(tempfile.gettempdir()) / "no_such.env")
    assert s.blob_backend == "local_fs"
    assert s.docstore_backend == "local_json"
    assert s.fx_source == "csv"


def test_business_and_dq_rules_load():
    br = settings.load_business_rules()
    assert br["metrics"]["snapshot_date"] == "2024-10-28"
    assert len(br["activities"]) == 16
    assert len(br["payment_terms"]) == 10
    assert len(br["delivery_blocks"]) == 10
    assert len(br["sales_org_currency"]) == 17
    assert len(settings.load_dq_rules()) >= 15
