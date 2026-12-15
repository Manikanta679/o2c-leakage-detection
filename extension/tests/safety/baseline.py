"""Fingerprint of legacy data files that git does not track (git-ignored, so git cannot
detect changes to them). Used by the safety tests and by `capture_baseline()`.

Fingerprint = size + mtime_ns for every legacy data file, plus SHA-256 for the SQLite DB.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from config.settings import LEGACY_DB_PATH, PROJECT_ROOT

BASELINE_FILE = Path(__file__).resolve().parents[1] / "fixtures" / "legacy_baseline.json"
WATCH_GLOBS = ("data/raw/**/*", "data/clean/*", "powerbi/*.pbix", "powerbi/model/*")


def sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def fingerprint() -> dict:
    files = {}
    for pattern in WATCH_GLOBS:
        for p in sorted(PROJECT_ROOT.glob(pattern)):
            if p.is_file():
                st = p.stat()
                files[p.relative_to(PROJECT_ROOT).as_posix()] = {
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                }
    return {"files": files, "legacy_db_sha256": sha256(LEGACY_DB_PATH)}


def capture_baseline() -> dict:
    fp = fingerprint()
    BASELINE_FILE.write_text(json.dumps(fp, indent=2, sort_keys=True), encoding="utf-8")
    return fp


def load_baseline() -> dict:
    return json.loads(BASELINE_FILE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    fp = capture_baseline()
    print(f"Captured {len(fp['files'])} files; DB sha256={fp['legacy_db_sha256']}")
