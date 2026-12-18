"""Synthetic, offline examples for historical price-path evidence."""

from datetime import UTC, datetime
from decimal import Inexact, localcontext
from itertools import permutations
import json

import pytest

from avanza_mcp.market_data import instrument_chart_summary_from_payload
from avanza_mcp.review_path import review_price_path


_SCOPE = {"tenant_session_id": "demo", "account_id": "example", "orderbook_id": "book", "sale_id": "lot"}
_AS_OF = datetime(2026, 3, 10, 21, tzinfo=UTC)


def _bar(day, low, close):
    stamp = datetime.fromisoformat(day).replace(tzinfo=UTC)
    return {"timestamp": int(stamp.timestamp()) * 1000, "open": 100, "high": 110, "low": low, "close": close}


def _case():
    chart = instrument_chart_summary_from_payload(
        {"from": "2026-03-05", "to": "2026-03-10", "metadata": {"resolution": {"chartResolution": "day"}},
         "ohlc": [_bar("2026-03-05", 40, 100), _bar("2026-03-06", 96, 98),
                  _bar("2026-03-09", 90, 91), _bar("2026-03-10", 95, 99)]},
        orderbook_id="book", period="ONE_MONTH", resolution="DAY",
    )
    request = {
        **_SCOPE, "market": "NYSE", "sale_price": "100.00", "sold_at": "2026-03-05T16:00:00-05:00",
        "through": "2026-03-10T20:00Z",
        "stages": [{"stage_id": "a", "threshold_drop_percent": "10", "allocation_id": "slice-a"}],
        "chart_source": {"tool": "avanza_instrument_chart", "tenant_session_id": "demo", "orderbook_id": "book",
                         "adjustment": "UNADJUSTED", "session": "REGULAR", "timestamp_basis": "UTC_DATE",
                         "complete": True, "observed_at": "2026-03-10T20:30Z"},
        "evidence": [],
        "evidence_coverage": {**_SCOPE, "from": "2026-03-05T20:00Z", "through": "2026-03-10T20:00Z",
                              "observed_at": "2026-03-10T20:30Z", "fills_complete": True,
                              "active_history_complete": True},
    }
    return chart, request


def _fill(at):
    return {**_SCOPE, "stage_id": "a", "allocation_id": "slice-a", "kind": "FILL", "at": at,
            "evidence_id": "execution", "side": "BUY", "tool": "avanza_transactions"}


def _active():
    return {**_SCOPE, "stage_id": "a", "allocation_id": "slice-a", "kind": "ACTIVE", "at": "2026-03-09T20:01Z",
            "evidence_id": "continuous-history", "side": "BUY", "tool": "avanza_open_orders", "continuous": True,
            "valid_from": "2026-03-09T13:30Z", "valid_through": "2026-03-09T20:00Z"}


def test_first_crossing_survives_rebound_and_later_fill():
    chart, request = _case()
    request["evidence"] = [_fill("2026-03-10T15:00Z")]
    result = review_price_path(chart, request, as_of=_AS_OF)
    assert result["blockers"] == ["UNSERVED_CROSSING"]
    assert result["observations_verified"] is True
    assert result["post_sale_low"]["low"] == "90"  # not the pre-sale low
    assert result["max_drawdown_percent"] == "10"
    stage, = result["stages"]
    assert stage["first_crossing"] == {"date": "2026-03-09", "open_at": "2026-03-09T13:30:00+00:00",
                                       "close_at": "2026-03-09T20:00:00+00:00"}
    assert stage["rebound"]["date"] == result["last_complete_bar"]["date"] == "2026-03-10"
    assert stage["coverage"] == "UNSERVED" and stage["evidence_id"] is None
    assert stage["subsequent_fill_id"] == "execution"
    assert result["trade_authority"] is result["broker_mutation"] is False
    assert "points" not in json.dumps(result, allow_nan=False)


def test_chart_stage_and_evidence_permutations_preserve_observation_and_provenance():
    chart, request = _case()
    request["stages"].append({"stage_id": "b", "threshold_drop_percent": "4", "allocation_id": "slice-b"})
    request["evidence"] = [_active(), {**_fill("2026-03-06T14:30Z"), "stage_id": "b", "allocation_id": "slice-b"}]
    expected = review_price_path(chart, request, as_of=_AS_OF)
    assert expected["status"] == "OBSERVED" and not expected["blockers"]
    active, filled = expected["stages"]
    assert active["coverage"] == "ACTIVE_THROUGH_WINDOW" and active["evidence_id"] == "continuous-history"
    assert filled["coverage"] == "FILLED_BEFORE_WINDOW" and filled["evidence_id"] == "execution"
    assert filled["first_crossing"]["open_at"] == "2026-03-06T14:30:00+00:00"  # before US DST
    assert active["first_crossing"]["open_at"] == "2026-03-09T13:30:00+00:00"
    for points in permutations(chart["points"]):
        reversed_rows = {**request, "stages": request["stages"][::-1], "evidence": request["evidence"][::-1]}
        assert review_price_path({**chart, "points": list(points)}, reversed_rows, as_of=_AS_OF) == expected
    chart["points"][0]["high"] = 111  # pre-sale detail affects provenance but not the observations
    changed = review_price_path(chart, request, as_of=_AS_OF)
    assert changed["digest"] != expected["digest"] and changed["stages"] == expected["stages"]


def test_decimal_comparison_preserves_both_sides_of_recorded_boundary():
    chart, request = _case()
    request["stages"].append({"stage_id": "b", "threshold_drop_percent": "10.000000000000000001"})
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        hit, miss = review_price_path(chart, request, as_of=_AS_OF)["stages"]
    assert hit["first_crossing"]["date"] == "2026-03-09"
    assert miss["first_crossing"] is None and miss["coverage"] == "NO_CROSSING"


def test_same_session_sale_does_not_assign_the_daily_low_to_the_rest_of_the_day():
    chart, request = _case()
    request["sold_at"] = "2026-03-05T20:59:59.999999Z"
    result = review_price_path(chart, request, as_of=_AS_OF)
    assert "SALE_SESSION_AMBIGUOUS" in result["blockers"] and not result["observations_verified"]
    assert result["post_sale_low"]["date"] == "2026-03-09"
    stage, = result["stages"]
    assert stage["first_crossing"] is None and stage["first_observed_crossing"]["date"] == "2026-03-09"
    assert stage["coverage"] == "UNVERIFIED"


def test_missing_bar_before_observed_hit_does_not_establish_first_crossing():
    chart, request = _case()
    del chart["points"][1]
    chart["point_count"] -= 1
    result = review_price_path(chart, request, as_of=_AS_OF)
    assert result["gaps"] == ["2026-03-06"]
    assert result["blockers"] == ["MISSING_CHART_SESSIONS"]
    stage, = result["stages"]
    assert stage["first_crossing"] is None and stage["coverage"] == "UNVERIFIED"


def test_unknown_source_attributes_retain_only_unverified_observations():
    chart, request = _case()
    for field in ("adjustment", "session", "timestamp_basis", "complete"):
        del request["chart_source"][field]
    result = review_price_path(chart, request, as_of=_AS_OF)
    assert result["blockers"] == ["CHART_ADJUSTMENT_UNKNOWN", "CHART_COMPLETENESS_UNPROVEN",
                                  "CHART_SESSION_UNKNOWN", "CHART_TIMESTAMP_BASIS_UNKNOWN"]
    assert not result["observations_verified"] and result["last_complete_bar"]["close"] == "99"
    assert result["stages"][0]["coverage"] == "UNVERIFIED"


@pytest.mark.parametrize("field,value", [
    ("resolution", "WEEK"), ("requested_resolution", "HOUR"), ("warnings", ["fallback"]),
    ("truncated", True), ("point_count", 8), ("points_omitted", True), ("from", None),
    ("orderbook_id", "other"), ("tenant_session_id", "other"), ("account_id", "other"),
])
def test_unsupported_chart_or_mixed_scope_is_not_credited(field, value):
    chart, request = _case()
    result = review_price_path({**chart, field: value}, request, as_of=_AS_OF)
    assert result["status"] == "BLOCKED" and not result["observations_verified"]
    assert all(stage["first_crossing"] is None for stage in result["stages"])


@pytest.mark.parametrize("patch", [
    {"timestamp": "2026-03-09"}, {"timestamp": "2026-03-09T00:00:00"}, {"timestamp": "2026-03-09T15:00Z"},
    {"timestamp": "2026-03-09T00:00:00.0000001Z"}, {"timestamp": True}, {"date": "2026-03-08"},
    {"account_id": "other"}, {"complete": False}, {"low": 95}, {"close": 0}, {"low": "NaN"},
])
def test_ambiguous_malformed_or_conflicting_bar_fails_closed(patch):
    chart, request = _case()
    chart["points"][2].update(patch)
    result = review_price_path(chart, request, as_of=_AS_OF)
    assert result["status"] == "BLOCKED" and result["post_sale_low"] is None


def test_duplicate_bar_and_unsupported_adjustment_are_not_reconciled_by_guessing():
    chart, request = _case()
    chart["points"].append(chart["points"][2].copy())
    chart["point_count"] += 1
    assert "DUPLICATE_CHART_SESSION" in review_price_path(chart, request, as_of=_AS_OF)["blockers"]
    request["chart_source"]["adjustment"] = "SPLIT_ADJUSTED"
    assert "UNSUPPORTED_CHART_ADJUSTMENT" in review_price_path(chart, request, as_of=_AS_OF)["blockers"]


@pytest.mark.parametrize("record,code", [
    (_fill("2026-03-05T21:00Z"), "INVALID_FILL_EVIDENCE"),
    (_fill("2026-03-09T13:30:00.000001Z"), "INTRABAR_FILL_AMBIGUOUS"),
    (_fill("2026-03-09T20:00Z"), "INTRABAR_FILL_AMBIGUOUS"),
    ({**_active(), "continuous": False}, "INVALID_ACTIVE_EVIDENCE"),
    ({**_active(), "status": "CANCELLED"}, "INVALID_ACTIVE_EVIDENCE"),
    ({**_active(), "valid_from": "2026-03-09T13:31Z"}, "PARTIAL_ACTIVE_WINDOW"),
    ({**_active(), "valid_through": "2026-03-09T19:59Z"}, "PARTIAL_ACTIVE_WINDOW"),
    ({**_active(), "at": "2026-03-09T19:59Z"}, "INVALID_ACTIVE_EVIDENCE"),
    ({**_active(), "sale_id": "another"}, "PATH_SCOPE_MISMATCH"),
    ({**_active(), "account_id": "another"}, "PATH_SCOPE_MISMATCH"),
    ({**_active(), "allocation_id": "another"}, "UNPROVEN_LOT_ALLOCATION"),
    ({**_active(), "side": "SELL"}, "UNPROVEN_LOT_ALLOCATION"),
])
def test_unreliable_service_cannot_resolve_crossing(record, code):
    chart, request = _case()
    request["evidence"] = [record]
    result = review_price_path(chart, request, as_of=_AS_OF)
    assert code in result["blockers"]
    stage, = result["stages"]
    assert stage["coverage"] == "UNVERIFIED" and stage["evidence_id"] is None
    assert stage["first_crossing"]["date"] == "2026-03-09"


def test_coverage_absence_and_duplicates_are_not_proof_of_service_or_non_service():
    chart, request = _case()
    del request["evidence_coverage"]
    assert review_price_path(chart, request, as_of=_AS_OF)["blockers"] == ["CROSSING_COVERAGE_UNKNOWN"]
    request["evidence"] = [_active(), _active()]
    result = review_price_path(chart, request, as_of=_AS_OF)
    assert "AMBIGUOUS_COVERAGE_EVIDENCE" in result["blockers"]
    assert result["stages"][0]["coverage"] == "UNVERIFIED"


def test_nasdaq_thanksgiving_and_early_close_are_evaluated_in_new_york():
    chart, request = _case()
    chart.update({"from": "2026-11-25", "to": "2026-11-27", "point_count": 1,
                  "points": [{**_bar("2026-11-27", 98, 102), "date": "2026-11-27"}]})
    request.update(market="NASDAQ", sold_at="2026-11-25T21:00Z", through="2026-11-27T18:00Z")
    request["chart_source"]["observed_at"] = request["through"]
    del request["evidence_coverage"]
    as_of = datetime(2026, 11, 27, 18, tzinfo=UTC)
    result = review_price_path(chart, request, as_of=as_of)
    assert not result["blockers"] and not result["gaps"]
    assert result["last_complete_bar"]["close_at"] == "2026-11-27T18:00:00+00:00"
    request["through"] = "2026-11-27T17:59:59.999999Z"
    partial = review_price_path(chart, request, as_of=as_of)
    assert "INCOMPLETE_CHART_BAR" in partial["blockers"] and partial["last_complete_bar"] is None


@pytest.mark.parametrize("change", [
    {"sold_at": "2025-12-31T21:00Z"}, {"market": "UNKNOWN"}, {"through": "2026-03-10T20:00"},
    {"through": "2026-03-10T22:00Z"}, {"sale_price": 100}, {"sale_price": "0"}, {"stages": []},
    {"sold_at": "2026-03-05T16:00:00-04:60"}, {"through": "2026-03-10T20:00-00:00"},
    {"stages": [{"stage_id": "x", "threshold_drop_percent": "100"}]}, {"account_id": "*"},
])
def test_unknown_calendar_scope_clock_or_decision_cannot_establish_a_path(change):
    chart, request = _case()
    result = review_price_path(chart, {**request, **change}, as_of=_AS_OF)
    assert result["blockers"] and not result["observations_verified"]
    assert result["post_sale_low"] is None
