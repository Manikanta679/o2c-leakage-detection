"""ECB Data Portal client for daily euro reference rates (dataflow EXR), JSON format.

Endpoint (public, no key):
    GET {base}/EXR/D.{CUR1+CUR2+...}.EUR.SP00.A
        ?startPeriod=YYYY-MM-DD&endPeriod=YYYY-MM-DD&format=jsondata&detail=dataonly

Key dimensions: D = daily, EUR = denominator, SP00 = spot, A = average. The value is the number
of units of the foreign currency per 1 EUR, the same quote as the ECB eurofxref-hist.csv file.

Response format: SDMX-JSON. Series are keyed by dimension *indexes* ("0:1:0:0:0") and the
dimension value lists are sorted by the ECB, NOT in request order, so currencies and dates must
always be resolved through ``structure.dimensions``. See ``parse_exr_response``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

import requests

DATAFLOW = "EXR"
USER_AGENT = "o2c-extension/0.1 (data-engineering coursework)"
MAX_RESPONSE_BYTES = 8_000_000          # also keeps one MongoDB document well under its 16 MB cap
_CCY = re.compile(r"^[A-Z]{3}$")
RETRY_STATUS = {429, 500, 502, 503, 504}


class EcbApiError(Exception):
    """Base class for every ECB ingestion failure."""


class EcbNetworkError(EcbApiError):
    """Connection failure, timeout, or retryable HTTP status that kept failing."""


class EcbResponseError(EcbApiError):
    """HTTP error, non-JSON body, or JSON that is not the expected SDMX-JSON shape."""


class EcbEmptyResultError(EcbApiError):
    """The API returned no data (HTTP 404 'no results' or no observations at all)."""


class EcbMissingDataError(EcbApiError):
    """Data came back but requested currencies or date coverage are missing."""


# --------------------------------------------------------------------------- request
def validate_request(currencies, start: str, end: str) -> tuple[list[str], date, date]:
    if not currencies or isinstance(currencies, str):
        raise ValueError("currencies must be a non-empty list of ISO codes")
    ccys = sorted({str(c).strip().upper() for c in currencies})
    bad = [c for c in ccys if not _CCY.match(c) or c == "EUR"]
    if bad or len(ccys) > 40:
        raise ValueError(f"Invalid currency list (EUR is the base and not requestable): {bad or len(ccys)}")
    try:
        d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError) as e:
        raise ValueError(f"start/end must be ISO dates (YYYY-MM-DD): {start!r}, {end!r}") from e
    if d0 > d1:
        raise ValueError(f"start {start} is after end {end}")
    return ccys, d0, d1


def build_request(base_url: str, currencies, start: str, end: str) -> tuple[str, dict]:
    ccys, d0, d1 = validate_request(currencies, start, end)
    url = f"{base_url.rstrip('/')}/{DATAFLOW}/D.{'+'.join(ccys)}.EUR.SP00.A"
    params = {
        "startPeriod": d0.isoformat(),
        "endPeriod": d1.isoformat(),
        "format": "jsondata",
        "detail": "dataonly",
    }
    return url, params


def request_key(currencies, start: str, end: str) -> str:
    """Stable id of a *request* (not of the response), used to detect repeat ingestion."""
    ccys, d0, d1 = validate_request(currencies, start, end)
    canon = f"{DATAFLOW}|{','.join(ccys)}|{d0}|{d1}"
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


# --------------------------------------------------------------------------- client
@dataclass(frozen=True)
class FetchResult:
    url: str
    params: dict
    http_status: int
    content_type: str
    raw: bytes
    payload: dict
    fetched_at: str                       # ISO-8601 UTC
    payload_sha256: str = field(default="")


def _reject_constant(name: str):
    raise ValueError(f"Non-finite JSON constant {name}")


class EcbClient:
    def __init__(
        self,
        base_url: str = "https://data-api.ecb.europa.eu/service/data",
        session: Any | None = None,
        timeout: tuple[float, float] = (5.0, 30.0),
        max_retries: int = 2,
        backoff_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.base_url = base_url
        self._session = session or requests.Session()
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self._sleep = sleep
        self._now = now

    def fetch_exr(self, currencies, start: str, end: str) -> FetchResult:
        url, params = build_request(self.base_url, currencies, start, end)
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        last_problem = "unknown"
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._session.get(url, params=params, headers=headers, timeout=self.timeout)
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
                last_problem = f"{type(e).__name__}"
            except requests.exceptions.RequestException as e:
                raise EcbNetworkError(f"Request failed: {type(e).__name__}") from e
            else:
                status = resp.status_code
                if status in RETRY_STATUS:
                    last_problem = f"HTTP {status}"
                elif status == 404:
                    raise EcbEmptyResultError("ECB API returned 404 (no data for this request)")
                elif status != 200:
                    raise EcbResponseError(f"ECB API returned HTTP {status}")
                else:
                    return self._parse_ok(resp, url, params)
            if attempt < self.max_retries:
                self._sleep(self.backoff_seconds * (2 ** attempt))
        raise EcbNetworkError(f"ECB API unreachable after {self.max_retries + 1} attempts ({last_problem})")

    def _parse_ok(self, resp, url: str, params: dict) -> FetchResult:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "json" not in ctype:
            raise EcbResponseError(f"Unexpected content type: {ctype or 'missing'}")
        raw = resp.content
        if not raw:
            raise EcbEmptyResultError("ECB API returned an empty body")
        if len(raw) > MAX_RESPONSE_BYTES:
            raise EcbResponseError(f"Response too large: {len(raw)} bytes")
        try:
            payload = json.loads(raw, parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError) as e:
            raise EcbResponseError("Response body is not valid JSON") from e
        if not isinstance(payload, dict):
            raise EcbResponseError("JSON root is not an object")
        return FetchResult(
            url=url,
            params=dict(params),
            http_status=resp.status_code,
            content_type=ctype,
            raw=raw,
            payload=payload,
            fetched_at=self._now().astimezone(timezone.utc).isoformat(timespec="seconds"),
            payload_sha256=hashlib.sha256(raw).hexdigest(),
        )


# --------------------------------------------------------------------------- parsing / validation
@dataclass(frozen=True)
class RateRow:
    rate_date: str          # YYYY-MM-DD
    currency: str
    units_per_eur: float


@dataclass
class ParsedRates:
    rows: list[RateRow]
    per_currency: dict[str, dict]       # {ccy: {"count", "first", "last"}}
    invalid_observations: int           # null / non-numeric / non-positive values skipped
    missing_currencies: list[str]

    @property
    def observations(self) -> int:
        return len(self.rows)


def _dim(dims: list, dim_id: str) -> tuple[int, list]:
    for i, d in enumerate(dims):
        if isinstance(d, dict) and d.get("id") == dim_id:
            vals = d.get("values")
            if not isinstance(vals, list):
                raise EcbResponseError(f"Dimension {dim_id} has no values list")
            return i, vals
    raise EcbResponseError(f"Dimension {dim_id} not found in response structure")


def _is_rate(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def parse_exr_response(
    payload: dict,
    currencies,
    start: str,
    end: str,
    allow_partial: bool = False,
    max_edge_gap_days: int = 10,
) -> ParsedRates:
    """Validate an SDMX-JSON EXR response and flatten it to (date, currency, units_per_eur) rows.

    Structural problems raise EcbResponseError. No data at all raises EcbEmptyResultError.
    Requested currencies with no rates, or whose first/last observation is more than
    ``max_edge_gap_days`` away from the requested start/end, raise EcbMissingDataError unless
    ``allow_partial``. Individual null / non-numeric / non-positive observations are skipped and
    counted in ``invalid_observations`` (Stage 4 data-quality rules will treat them formally).
    """
    ccys, d0, d1 = validate_request(currencies, start, end)
    if not isinstance(payload, dict):
        raise EcbResponseError("Payload is not an object")
    try:
        datasets = payload["dataSets"]
        dims = payload["structure"]["dimensions"]
        series_dims = dims["series"]
        obs_dims = dims["observation"]
    except (KeyError, TypeError) as e:
        raise EcbResponseError(f"Missing SDMX-JSON section: {e}") from e
    if not isinstance(datasets, list) or not datasets or not isinstance(datasets[0], dict):
        raise EcbResponseError("dataSets missing or empty")
    series = datasets[0].get("series")
    if series is None or (isinstance(series, dict) and not series):
        raise EcbEmptyResultError("Response contains no series")
    if not isinstance(series, dict) or not isinstance(series_dims, list) or not isinstance(obs_dims, list):
        raise EcbResponseError("Unexpected series/dimension types")

    ccy_pos, ccy_vals = _dim(series_dims, "CURRENCY")
    for dim_id, expected in (("CURRENCY_DENOM", "EUR"), ("EXR_TYPE", "SP00"), ("FREQ", "D")):
        _, vals = _dim(series_dims, dim_id)
        if [v.get("id") for v in vals] != [expected]:
            raise EcbResponseError(f"{dim_id} must be only {expected}, got {[v.get('id') for v in vals]}")
    _, time_vals = _dim(obs_dims, "TIME_PERIOD")

    rows: list[RateRow] = []
    invalid = 0
    for skey, sval in series.items():
        parts = str(skey).split(":")
        if len(parts) != len(series_dims) or not all(p.isdigit() for p in parts):
            raise EcbResponseError(f"Bad series key: {skey!r}")
        idx = int(parts[ccy_pos])
        if idx >= len(ccy_vals):
            raise EcbResponseError(f"Series key {skey!r} points outside the currency list")
        ccy = ccy_vals[idx].get("id")
        if ccy not in ccys:
            raise EcbResponseError(f"Unrequested currency in response: {ccy!r}")
        obs = sval.get("observations") if isinstance(sval, dict) else None
        if not isinstance(obs, dict):
            raise EcbResponseError(f"Series {skey!r} has no observations object")
        for okey, oval in obs.items():
            if not str(okey).isdigit() or int(okey) >= len(time_vals):
                raise EcbResponseError(f"Observation index {okey!r} outside TIME_PERIOD values")
            try:
                d = date.fromisoformat(time_vals[int(okey)]["id"])
            except (KeyError, TypeError, ValueError) as e:
                raise EcbResponseError(f"Bad TIME_PERIOD value at index {okey}") from e
            if not (d0 <= d <= d1):
                raise EcbResponseError(f"Observation date {d} outside requested {d0}..{d1}")
            if not isinstance(oval, list) or not oval:
                raise EcbResponseError(f"Observation {okey} is not a non-empty list")
            if not _is_rate(oval[0]):
                invalid += 1
                continue
            rows.append(RateRow(d.isoformat(), ccy, float(oval[0])))

    if not rows and invalid == 0:
        raise EcbEmptyResultError("Response contains series but no observations")

    rows.sort(key=lambda r: (r.currency, r.rate_date))
    per: dict[str, dict] = {}
    for r in rows:
        e = per.setdefault(r.currency, {"count": 0, "first": r.rate_date, "last": r.rate_date})
        e["count"] += 1
        e["last"] = r.rate_date
    missing = [c for c in ccys if c not in per]

    problems = [f"no valid rates for {c}" for c in missing]
    gap = timedelta(days=max_edge_gap_days)
    for c, e in per.items():
        if date.fromisoformat(e["first"]) - d0 > gap:
            problems.append(f"{c}: first rate {e['first']} is >{max_edge_gap_days}d after start {d0}")
        if d1 - date.fromisoformat(e["last"]) > gap:
            problems.append(f"{c}: last rate {e['last']} is >{max_edge_gap_days}d before end {d1}")
    if not rows:
        raise EcbEmptyResultError("Response contained no valid rates")
    if problems and not allow_partial:
        raise EcbMissingDataError("; ".join(problems))
    return ParsedRates(rows, per, invalid, missing)
