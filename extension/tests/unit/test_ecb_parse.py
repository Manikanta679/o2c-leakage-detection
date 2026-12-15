"""Validation/parsing of ECB SDMX-JSON responses (mocked payloads)."""

from __future__ import annotations

import copy

import pytest

from o2c_ext.ingestion.ecb_api import (
    EcbEmptyResultError,
    EcbMissingDataError,
    EcbResponseError,
    parse_exr_response,
)
from tests.unit.ecb_helpers import make_payload, sample_payload

S, E = "2024-01-02", "2024-01-05"


def rows_of(parsed):
    return {(r.currency, r.rate_date): r.units_per_eur for r in parsed.rows}


def test_real_sample_is_parsed_through_structure_not_request_order():
    # The real response lists GBP before USD although we requested USD first.
    p = parse_exr_response(sample_payload(), ["USD", "GBP"], S, E)
    r = rows_of(p)
    assert len(p.rows) == 8 and p.invalid_observations == 0 and p.missing_currencies == []
    assert r[("GBP", "2024-01-02")] == 0.86645
    assert r[("USD", "2024-01-02")] == 1.0956
    assert r[("USD", "2024-01-05")] == 1.0921
    assert p.per_currency["USD"] == {"count": 4, "first": "2024-01-02", "last": "2024-01-05"}


def test_rows_sorted_by_currency_then_date():
    p = parse_exr_response(sample_payload(), ["GBP", "USD"], S, E)
    keys = [(r.currency, r.rate_date) for r in p.rows]
    assert keys == sorted(keys)


@pytest.mark.parametrize("bad", [None, 0, -1.5, "1.09", True, float("inf")])
def test_invalid_observation_values_skipped_and_counted(bad):
    pl = make_payload({"USD": {"2024-01-02": 1.1, "2024-01-03": bad, "2024-01-05": 1.2}})
    # json.dumps cannot carry inf; emulate via a direct python payload (parser handles floats)
    p = parse_exr_response(pl, ["USD"], S, E)
    assert p.invalid_observations == 1
    assert sorted(d for (_, d) in rows_of(p)) == ["2024-01-02", "2024-01-05"]


def test_all_observations_invalid_is_empty_result():
    pl = make_payload({"USD": {"2024-01-02": None, "2024-01-05": 0}})
    with pytest.raises(EcbEmptyResultError):
        parse_exr_response(pl, ["USD"], S, E)


def test_no_series_is_empty_result():
    pl = sample_payload()
    pl["dataSets"][0]["series"] = {}
    with pytest.raises(EcbEmptyResultError):
        parse_exr_response(pl, ["USD", "GBP"], S, E)


def test_series_without_observations_is_empty_result():
    pl = make_payload({"USD": {}})
    with pytest.raises(EcbEmptyResultError):
        parse_exr_response(pl, ["USD"], S, E)


def test_missing_currency_strict_vs_partial():
    pl = make_payload({"USD": {"2024-01-02": 1.1, "2024-01-05": 1.2}})
    with pytest.raises(EcbMissingDataError) as ei:
        parse_exr_response(pl, ["USD", "GBP"], S, E)
    assert "GBP" in str(ei.value)
    p = parse_exr_response(pl, ["USD", "GBP"], S, E, allow_partial=True)
    assert p.missing_currencies == ["GBP"] and len(p.rows) == 2


def test_coverage_gap_at_start_or_end():
    late_start = make_payload({"USD": {"2024-01-20": 1.1, "2024-02-01": 1.2}})
    with pytest.raises(EcbMissingDataError):
        parse_exr_response(late_start, ["USD"], "2024-01-02", "2024-02-02")
    early_end = make_payload({"USD": {"2024-01-02": 1.1, "2024-01-05": 1.2}})
    with pytest.raises(EcbMissingDataError):
        parse_exr_response(early_end, ["USD"], "2024-01-02", "2024-02-28")
    # weekend/holiday sized gaps are fine
    ok_pl = make_payload({"USD": {"2024-01-04": 1.1, "2024-01-26": 1.2}})
    assert parse_exr_response(ok_pl, ["USD"], "2024-01-01", "2024-01-31").observations == 2
    parse_exr_response(late_start, ["USD"], "2024-01-02", "2024-02-02", allow_partial=True)


def mutate(fn):
    pl = copy.deepcopy(sample_payload())
    fn(pl)
    return pl


@pytest.mark.parametrize(
    "fn",
    [
        lambda p: p.pop("dataSets"),
        lambda p: p.pop("structure"),
        lambda p: p["structure"]["dimensions"].pop("series"),
        lambda p: p["structure"]["dimensions"].pop("observation"),
        lambda p: p.update(dataSets=[]),
        lambda p: p.update(dataSets="x"),
        lambda p: p["dataSets"][0].update(series=[1]),
        lambda p: p["structure"]["dimensions"]["series"].pop(1),                  # CURRENCY dim gone
        lambda p: p["structure"]["dimensions"]["series"][2]["values"].__setitem__(0, {"id": "USD"}),   # denom != EUR
        lambda p: p["structure"]["dimensions"]["series"][3]["values"].__setitem__(0, {"id": "SP01"}),  # not spot
        lambda p: p["structure"]["dimensions"]["series"][0]["values"].__setitem__(0, {"id": "M"}),     # not daily
        lambda p: p["dataSets"][0]["series"].update({"9:9:9:9:9": {"observations": {"0": [1.0]}}}),
        lambda p: p["dataSets"][0]["series"].update({"abc": {"observations": {"0": [1.0]}}}),
        lambda p: p["dataSets"][0]["series"].update({"0:0:0": {"observations": {"0": [1.0]}}}),
        lambda p: p["dataSets"][0]["series"]["0:0:0:0:0"].update(observations=[1, 2]),
        lambda p: p["dataSets"][0]["series"]["0:0:0:0:0"]["observations"].update({"99": [1.0]}),
        lambda p: p["dataSets"][0]["series"]["0:0:0:0:0"]["observations"].update({"x": [1.0]}),
        lambda p: p["dataSets"][0]["series"]["0:0:0:0:0"]["observations"].update({"0": []}),
        lambda p: p["dataSets"][0]["series"]["0:0:0:0:0"]["observations"].update({"0": 1.0}),
        lambda p: p["structure"]["dimensions"]["observation"][0]["values"].__setitem__(0, {"id": "2024-W01"}),
        lambda p: p["structure"]["dimensions"]["observation"][0]["values"].__setitem__(0, {"id": "2023-12-31"}),
    ],
)
def test_structurally_invalid_payloads_raise_response_error(fn):
    with pytest.raises(EcbResponseError):
        parse_exr_response(mutate(fn), ["USD", "GBP"], S, E)


def test_unrequested_currency_in_response_rejected():
    pl = make_payload({"USD": {"2024-01-02": 1.1, "2024-01-05": 1.2},
                       "JPY": {"2024-01-02": 150.0, "2024-01-05": 151.0}})
    with pytest.raises(EcbResponseError):
        parse_exr_response(pl, ["USD"], S, E)


def test_non_dict_payload():
    for bad in (None, [], "x", 5):
        with pytest.raises(EcbResponseError):
            parse_exr_response(bad, ["USD"], S, E)


def test_invalid_request_arguments():
    with pytest.raises(ValueError):
        parse_exr_response(sample_payload(), ["EUR"], S, E)
