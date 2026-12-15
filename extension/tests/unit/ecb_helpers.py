"""Builders for mocked ECB SDMX-JSON responses and a fake HTTP session. No network anywhere."""

from __future__ import annotations

import json
from pathlib import Path

import requests

SAMPLE = Path(__file__).resolve().parents[1] / "fixtures" / "ecb_exr_sample.json"


def sample_payload() -> dict:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def make_payload(series: dict[str, dict[str, object]]) -> dict:
    """series = {"USD": {"2024-01-02": 1.09, ...}}. Value lists are sorted like the real ECB
    output (currencies and dates alphabetical), NOT in the order given."""
    ccys = sorted(series)
    dates = sorted({d for s in series.values() for d in s})
    out_series = {}
    for ci, c in enumerate(ccys):
        out_series[f"0:{ci}:0:0:0"] = {
            "observations": {str(dates.index(d)): [v] for d, v in series[c].items()}
        }
    return {
        "header": {"id": "test", "test": True, "prepared": "2024-01-01T00:00:00Z", "sender": {"id": "ECB"}},
        "dataSets": [{"action": "Replace", "series": out_series}],
        "structure": {"dimensions": {
            "series": [
                {"id": "FREQ", "values": [{"id": "D"}]},
                {"id": "CURRENCY", "values": [{"id": c} for c in ccys]},
                {"id": "CURRENCY_DENOM", "values": [{"id": "EUR"}]},
                {"id": "EXR_TYPE", "values": [{"id": "SP00"}]},
                {"id": "EXR_SUFFIX", "values": [{"id": "A"}]},
            ],
            "observation": [{"id": "TIME_PERIOD", "values": [{"id": d} for d in dates]}],
        }},
    }


class FakeResponse:
    def __init__(self, status=200, body: bytes | dict | None = b"", content_type="application/vnd.sdmx.data+json;version=1.0.0-wd"):
        self.status_code = status
        self.headers = {"Content-Type": content_type} if content_type else {}
        self.content = json.dumps(body).encode() if isinstance(body, dict) else (body or b"")


def ok(payload: dict) -> FakeResponse:
    return FakeResponse(200, payload)


class FakeSession:
    """Plays back a list of responses / exceptions, one per call, and records the calls."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[dict] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, BaseException):
            raise item
        return item


TIMEOUT = requests.exceptions.ReadTimeout("slow")
CONN = requests.exceptions.ConnectionError("down")
