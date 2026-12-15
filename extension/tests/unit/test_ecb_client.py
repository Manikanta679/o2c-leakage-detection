"""ECB request building and HTTP client behaviour, with mocked sessions only."""

from __future__ import annotations

import hashlib

import pytest
import requests

from o2c_ext.ingestion.ecb_api import (
    EcbClient,
    EcbEmptyResultError,
    EcbNetworkError,
    EcbResponseError,
    MAX_RESPONSE_BYTES,
    build_request,
    request_key,
)
from tests.unit.ecb_helpers import CONN, TIMEOUT, FakeResponse, FakeSession, ok, sample_payload

BASE = "https://data-api.ecb.europa.eu/service/data"


@pytest.fixture(autouse=True)
def no_live_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("A test tried to use the real network")
    monkeypatch.setattr(requests.Session, "request", boom)


def client(session, **kw):
    sleeps: list[float] = []
    c = EcbClient(base_url=BASE, session=session, sleep=sleeps.append, **kw)
    c.sleeps = sleeps
    return c


# ----------------------------------------------------------------- request building
def test_build_request_url_and_params():
    url, params = build_request(BASE + "/", ["usd", "GBP", "USD"], "2024-01-02", "2024-01-05")
    assert url == f"{BASE}/EXR/D.GBP+USD.EUR.SP00.A"
    assert params == {"startPeriod": "2024-01-02", "endPeriod": "2024-01-05",
                      "format": "jsondata", "detail": "dataonly"}


@pytest.mark.parametrize(
    "ccys,start,end",
    [([], "2024-01-01", "2024-01-02"), ("USD", "2024-01-01", "2024-01-02"),
     (["EUR"], "2024-01-01", "2024-01-02"), (["US"], "2024-01-01", "2024-01-02"),
     (["US1"], "2024-01-01", "2024-01-02"), (["USD"], "2024-02-01", "2024-01-02"),
     (["USD"], "01/02/2024", "2024-01-02"), (["USD"], "2024-01-01", None),
     (["USD"], "2024-13-01", "2024-14-01")],
)
def test_invalid_requests_rejected(ccys, start, end):
    with pytest.raises(ValueError):
        build_request(BASE, ccys, start, end)


def test_request_key_stable_order_independent_and_range_sensitive():
    a = request_key(["USD", "GBP"], "2024-01-01", "2024-02-01")
    assert a == request_key(["gbp", "usd", "USD"], "2024-01-01", "2024-02-01")
    assert a != request_key(["USD", "GBP"], "2024-01-01", "2024-02-02")
    assert a != request_key(["USD"], "2024-01-01", "2024-02-01")


# ----------------------------------------------------------------- success path
def test_fetch_success_returns_original_payload_and_hash():
    sess = FakeSession(ok(sample_payload()))
    res = client(sess).fetch_exr(["USD", "GBP"], "2024-01-02", "2024-01-05")
    assert res.payload == sample_payload()
    assert res.payload_sha256 == hashlib.sha256(res.raw).hexdigest()
    assert res.http_status == 200 and "json" in res.content_type
    call = sess.calls[0]
    assert call["url"].endswith("/EXR/D.GBP+USD.EUR.SP00.A")
    assert call["headers"]["Accept"] == "application/json"
    assert call["timeout"] == (5.0, 30.0)
    assert "@" not in call["headers"]["User-Agent"]          # no personal contact data sent


# ----------------------------------------------------------------- retries / network errors
@pytest.mark.parametrize("first", [TIMEOUT, CONN, FakeResponse(503), FakeResponse(429), FakeResponse(500)])
def test_transient_failure_then_success(first):
    sess = FakeSession(first, ok(sample_payload()))
    c = client(sess)
    assert c.fetch_exr(["USD"], "2024-01-02", "2024-01-05").http_status == 200
    assert len(sess.calls) == 2 and c.sleeps == [1.0]


def test_exponential_backoff_and_give_up():
    sess = FakeSession(TIMEOUT)
    c = client(sess, max_retries=3, backoff_seconds=0.5)
    with pytest.raises(EcbNetworkError) as ei:
        c.fetch_exr(["USD"], "2024-01-02", "2024-01-05")
    assert len(sess.calls) == 4
    assert c.sleeps == [0.5, 1.0, 2.0]
    assert "ReadTimeout" in str(ei.value)


def test_persistent_5xx_becomes_network_error():
    with pytest.raises(EcbNetworkError):
        client(FakeSession(FakeResponse(503))).fetch_exr(["USD"], "2024-01-02", "2024-01-05")


def test_other_request_exception_not_retried():
    sess = FakeSession(requests.exceptions.InvalidURL("bad"))
    with pytest.raises(EcbNetworkError):
        client(sess).fetch_exr(["USD"], "2024-01-02", "2024-01-05")
    assert len(sess.calls) == 1


# ----------------------------------------------------------------- bad HTTP / bodies
def test_404_means_empty_result_and_is_not_retried():
    sess = FakeSession(FakeResponse(404, b"No results found"))
    with pytest.raises(EcbEmptyResultError):
        client(sess).fetch_exr(["USD"], "2030-01-02", "2030-01-05")
    assert len(sess.calls) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 406, 418])
def test_client_errors_not_retried(status):
    sess = FakeSession(FakeResponse(status, b"nope"))
    with pytest.raises(EcbResponseError):
        client(sess).fetch_exr(["USD"], "2024-01-02", "2024-01-05")
    assert len(sess.calls) == 1


def test_non_json_content_type():
    with pytest.raises(EcbResponseError):
        client(FakeSession(FakeResponse(200, b"<html></html>", "text/html"))).fetch_exr(
            ["USD"], "2024-01-02", "2024-01-05")


def test_missing_content_type():
    with pytest.raises(EcbResponseError):
        client(FakeSession(FakeResponse(200, b"{}", None))).fetch_exr(["USD"], "2024-01-02", "2024-01-05")


@pytest.mark.parametrize("body", [b"{not json", b"\xff\xfe\x00", b"[1,2,3]", b'"str"', b'{"a": NaN}',
                                  b'{"a": Infinity}'])
def test_invalid_json_bodies(body):
    with pytest.raises(EcbResponseError):
        client(FakeSession(FakeResponse(200, body))).fetch_exr(["USD"], "2024-01-02", "2024-01-05")


def test_empty_body_is_empty_result():
    with pytest.raises(EcbEmptyResultError):
        client(FakeSession(FakeResponse(200, b""))).fetch_exr(["USD"], "2024-01-02", "2024-01-05")


def test_oversized_response_rejected():
    big = b'{"x":"' + b"a" * MAX_RESPONSE_BYTES + b'"}'
    with pytest.raises(EcbResponseError):
        client(FakeSession(FakeResponse(200, big))).fetch_exr(["USD"], "2024-01-02", "2024-01-05")


def test_invalid_request_never_hits_network():
    sess = FakeSession(ok(sample_payload()))
    with pytest.raises(ValueError):
        client(sess).fetch_exr(["EUR"], "2024-01-02", "2024-01-05")
    assert sess.calls == []
