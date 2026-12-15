"""Tiny source-file builders for Bronze tests (all written inside the test sandbox)."""

from __future__ import annotations

from pathlib import Path

from o2c_ext.bronze.schema import CASES, EVENTS


def q(v: str) -> str:
    return '"' + v.replace('"', '""') + '"'


def write_events(path: Path, rows: list[tuple], header=EVENTS.header, bom=False) -> Path:
    lines = [";".join(q(h) for h in header)]
    for r in rows:
        lines.append(";".join(q(x) for x in r))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig" if bom else "utf-8")
    return path


EV_ROWS = [
    ("100", "Create Sales Order", "2024-01-01 08:00:00.000", "Manual", "User 1"),
    ("100", "Create Invoice", "2024-01-05 09:00:00.000", "Automated", "User 2"),
    ("200", "Create Sales Order", "2024-01-02 08:00:00.000", "Manual", "User 1"),
]


def case_row(order_id: str, value: str = "100.5") -> tuple:
    return (order_id, "Agriculture", value, "Co", "ACME LTD. - 0000001", "Germany", "External customer",
            "No block", "Standard Item", "Fertilizers", "30 days from date of invoice", "1",
            "Germany", "Normal Order", "Yes", "Yes", "No", "No")


def write_cases(path: Path, rows: list[tuple], header=CASES.header) -> Path:
    lines = [";".join(q(h) for h in header)] + [";".join(q(x) for x in r) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


FX_TEXT = (
    "Date,USD,GBP,\n"
    "2024-01-05,1.0921,0.8621,\n"
    "2024-01-04,1.0953,0.86278,\n"
    "2024-01-03,1.0919,0.8647,\n"
    "2024-01-02,1.0956,0.86645,\n"
)
