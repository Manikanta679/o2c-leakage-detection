"""The ONLY sanctioned way for the extension to open the legacy SQLite database.

The connection uses SQLite URI ``mode=ro`` (so the file is never created or written) and
additionally sets ``PRAGMA query_only = ON``. Any write attempt raises sqlite3.OperationalError.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from config.settings import LEGACY_DB_PATH


def readonly_uri(db_path: Path | str = LEGACY_DB_PATH) -> str:
    p = Path(db_path).resolve()
    return f"{p.as_uri()}?mode=ro"


def connect_legacy_readonly(db_path: Path | str = LEGACY_DB_PATH) -> sqlite3.Connection:
    """Open a SQLite database strictly read-only. Raises if the file does not exist."""
    p = Path(db_path)
    if not p.is_file():
        raise FileNotFoundError(f"SQLite database not found (will not create it): {p}")
    con = sqlite3.connect(readonly_uri(p), uri=True)
    con.execute("PRAGMA query_only = ON")
    return con
