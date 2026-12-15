"""Compare ECB API rates (from the doc store) with the legacy ECB CSV (read-only).

Verification helper for Stage 2 only. It reads data/raw/eurofxref-hist.csv without modifying it
and does not feed any later stage.
"""

from __future__ import annotations

import csv
from pathlib import Path

from config.settings import LEGACY_RAW_DIR

from .ecb_api import RateRow


def load_csv_rates(path: Path, currencies, start: str, end: str) -> dict[tuple[str, str], float]:
    """{(date, currency): units_per_eur} for the requested currencies/dates, as legacy parsed it
    (blank and 'N/A' skipped, rate must be > 0)."""
    wanted = set(currencies)
    out: dict[tuple[str, str], float] = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        for rec in csv.DictReader(f):
            d = (rec.get("Date") or "").strip()
            if not d or not (start <= d <= end):
                continue
            for ccy in wanted:
                raw = (rec.get(ccy) or "").strip()
                if raw in ("", "N/A"):
                    continue
                try:
                    v = float(raw)
                except ValueError:
                    continue
                if v > 0:
                    out[(d, ccy)] = v
    return out


def compare_rates(api_rows: list[RateRow], csv_rates: dict, tolerance: float = 0.0) -> dict:
    api = {(r.rate_date, r.currency): r.units_per_eur for r in api_rows}
    common = api.keys() & csv_rates.keys()
    mismatches = sorted(
        ((k, api[k], csv_rates[k]) for k in common if abs(api[k] - csv_rates[k]) > tolerance),
    )
    return {
        "api_rows": len(api),
        "csv_rows": len(csv_rates),
        "compared": len(common),
        "exact_matches": len(common) - len(mismatches),
        "mismatches": mismatches,
        "only_in_api": sorted(api.keys() - csv_rates.keys()),
        "only_in_csv": sorted(csv_rates.keys() - api.keys()),
    }


def default_csv_path() -> Path:
    return LEGACY_RAW_DIR / "eurofxref-hist.csv"
