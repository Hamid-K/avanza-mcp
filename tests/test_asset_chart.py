import copy
from datetime import datetime, timezone
from decimal import Decimal
import json
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from avanza_mcp.asset_chart import build_asset_chart_bundle, tradingview_links


AS_OF = "2026-10-06T12:00:00Z"
DAY = "2026-10-05"
EPOCH = int(datetime(2026, 10, 5, 10, tzinfo=timezone.utc).timestamp())


def bundle(**kwargs):
    return build_asset_chart_bundle(as_of=AS_OF, **kwargs)


def bar(timestamp=EPOCH, **overrides):
    return {"timestamp": timestamp, "open": 100, "high": 110, "low": 95, "close": 105, "volume": 20, **overrides}


def transaction(**overrides):
    return {"id": "tx-1", "account": {"id": "acc-1"}, "orderbook": {"id": "ob-1"}, "type": "BUY", "tradeDate": DAY, "volume": {"value": 2}, "priceInTransactionCurrency": {"value": 105}, "amount": {"value": 210}, **overrides}


def stop(**overrides):
    return {"stop_loss_id": "stop-1", "account_id": "acc-1", "tenant_session_id": "tenant-1", "orderbook_id": "ob-1", "side": "SELL", "status": "ACTIVE", "trigger_type": "LESS_OR_EQUAL", "trigger_value": 90, "trigger_value_type": "MONETARY", "currency": "USD", **overrides}


def private_bundle(**kwargs):
    return bundle(orderbook_id="ob-1", account_id="acc-1", tenant_session_id="tenant-1", metadata={"currency": "USD"}, **kwargs)


@pytest.mark.parametrize("symbol", ["NYSE:BRK.B", "LSE:BA.", "OMXSTO:VOLV_B", "NASDAQ:BF-B", "CBOT:ZB1!", "NYSE:ABC^A"])
def test_tradingview_links_preserve_punctuation_and_fixed_https_host(symbol):
    links = tradingview_links(symbol)
    assert links["tradingview_symbol"] == symbol
    assert urlsplit(links["tradingview_symbol_url"]).hostname == "www.tradingview.com"
    assert unquote(urlsplit(links["tradingview_symbol_url"]).path) == f"/symbols/{symbol.replace(':', '-')}/"
    assert "%3A" in links["tradingview_chart_url"]
    assert parse_qs(urlsplit(links["tradingview_chart_url"]).query) == {"symbol": [symbol]}


@pytest.mark.parametrize("symbol", [None, "AAPL", "https://evil.example/", "NASDAQ:AAPL/../../x", "NASDAQ:AAPL?evil=1", "NASDAQ:AAPL#bad", "NASDAQ:AAPL%2Fbad", "NASDAQ:AAPL:OTHER", "NASDAQ:AAPL\nX", "NASDAQ:<script>", "NASDAQ:AA PL", "NASDAQ:..", {"symbol": "NASDAQ:AAPL"}, True])
def test_tradingview_links_reject_ambiguous_or_unsafe_symbols(symbol):
    assert tradingview_links(symbol) == {"tradingview_symbol": None, "tradingview_symbol_url": None, "tradingview_chart_url": None}


@pytest.mark.parametrize("timestamp", [EPOCH, EPOCH * 1000, str(EPOCH), str(EPOCH * 1000), "2026-10-05T10:00:00Z", "2026-10-05T12:00:00+02:00", datetime(2026, 10, 5, 10, tzinfo=timezone.utc)])
def test_intraday_timestamp_units_and_iso_offsets(timestamp):
    result = bundle(chart_payload={"points": [bar(timestamp)], "resolution": "MINUTE"})
    point = result["chart"]["points"][0]
    assert point["time"] == EPOCH
    assert point["timestamp"] == EPOCH
    assert point["date"] == DAY
    assert result["chart"]["available"] is True


def test_day_points_preserve_explicit_exchange_date_and_requested_resolution():
    result = bundle(chart_payload={"points": [bar("2026-10-04T22:30:00Z", date=DAY)], "requested_resolution": "DAY", "from": EPOCH * 1000, "to": "2026-10-06"})
    assert result["chart"]["points"][0]["time"] == DAY
    assert result["chart"]["requested_resolution"] == "DAY"
    assert result["chart"]["resolution"] == "DAY"
    assert result["chart"]["from"] == DAY
    assert result["chart"]["to"] == "2026-10-06"


@pytest.mark.parametrize("resolution", ["WEEK", "MONTH", "QUARTER"])
@pytest.mark.parametrize("actual_resolution_supplied", [False, True])
def test_calendar_bars_use_dates_without_collapsing_requested_resolution(resolution, actual_resolution_supplied):
    payload = {
        "requested_resolution": resolution,
        "points": [bar("2026-10-06T10:00:00Z", date="2026-10-06"), bar("2026-10-04T22:30:00Z", date=DAY)],
        "from": EPOCH * 1000,
        "to": "2026-10-06T10:00:00Z",
    }
    if actual_resolution_supplied:
        payload["resolution"] = resolution
    result = bundle(chart_payload=payload)
    chart = result["chart"]
    assert chart["requested_resolution"] == resolution
    assert chart["resolution"] == resolution
    assert [point["time"] for point in chart["points"]] == [DAY, "2026-10-06"]
    assert chart["points"][0]["date"] == DAY
    assert chart["points"][0]["timestamp"] == int(datetime(2026, 10, 4, 22, 30, tzinfo=timezone.utc).timestamp())
    assert chart["from"] == DAY
    assert chart["to"] == "2026-10-06"


@pytest.mark.parametrize("effective,requested,time", [("day", "hour", DAY), ("hour", "week", EPOCH), ("week", "minute", DAY), ("month", "day", DAY), ("quarter", "day", DAY)])
def test_effective_resolution_controls_bar_times_and_preserves_requested_choice(effective, requested, time):
    result = bundle(chart_payload={
        "resolution": effective, "requested_resolution": requested,
        "available_resolutions": ["hour", "day", "week", "month", "quarter"],
        "points": [bar()],
    })
    assert result["chart"]["resolution"] == effective.upper()
    assert result["chart"]["requested_resolution"] == requested.upper()
    assert result["chart"]["points"][0]["time"] == time
    assert result["chart"]["available_resolutions"] == ["HOUR", "DAY", "WEEK", "MONTH", "QUARTER"]
    assert any("provider returned" in warning for warning in result["warnings"])
    assert result["coverage"]["chart"]["complete"] is True


@pytest.mark.parametrize("available,expected", [
    (None, []), ("day", []), ({"day": True}, []),
    (["day", " DAY ", "week", "five_minutes", None, {}, True, 1], ["DAY", "WEEK", "FIVE_MINUTES"]),
])
def test_available_resolutions_are_explicit_canonical_and_do_not_mutate_input(available, expected):
    payload = {"resolution": "day", "requested_resolution": "day", "available_resolutions": available, "points": [bar()]}
    before = copy.deepcopy(payload)
    result = bundle(chart_payload=payload)
    assert result["chart"]["available_resolutions"] == expected
    assert result["chart"]["resolution"] == "DAY"
    assert result["chart"]["requested_resolution"] == "DAY"
    assert payload == before
    json.dumps(result, allow_nan=False)


def test_missing_resolution_choices_are_not_fabricated():
    result = bundle(chart_payload={"resolution": "DAY", "points": [bar()]})
    assert result["chart"]["available_resolutions"] == []
    assert result["chart"]["requested_resolution"] is None
    assert bundle()["chart"]["available_resolutions"] == []


def test_provider_intraday_resolution_does_not_collapse_bars_to_requested_calendar_dates():
    result = bundle(chart_payload={
        "resolution": "hour", "requested_resolution": "day", "available_resolutions": ["hour", "day"],
        "points": [bar(EPOCH), bar(EPOCH + 3600)],
    })
    assert [point["time"] for point in result["chart"]["points"]] == [EPOCH, EPOCH + 3600]
    assert result["coverage"]["chart"]["duplicate_count"] == 0


def test_sort_dedup_null_points_and_prefer_full_ohlc():
    result = bundle(chart_payload={"resolution": "MINUTE", "period": "ONE_MONTH", "points": [bar(EPOCH + 120, close=110), None, bar(EPOCH), {"timestamp": EPOCH * 1000, "close": 106}, bar(EPOCH + 60, close=None), bar("invalid"), bar(EPOCH - 60, close=100)]})
    assert [row["time"] for row in result["chart"]["points"]] == [EPOCH - 60, EPOCH, EPOCH + 120]
    assert result["chart"]["points"][1]["close"] == 105
    coverage = result["coverage"]["chart"]
    assert coverage["skipped_count"] == 3
    assert coverage["duplicate_count"] == 1
    assert coverage["complete"] is False
    assert result["chart"]["price_change_percent"] == pytest.approx(10)
    assert result["chart"]["period"] == "ONE_MONTH"
    assert result["chart"]["adjustment"] == "UNKNOWN"


def test_date_only_and_close_only_bars_remain_line_data():
    result = bundle(chart_payload={"points": [{"date": DAY, "close": "105.25"}]})
    assert result["chart"]["points"][0] == {"time": DAY, "timestamp": int(datetime(2026, 10, 5, tzinfo=timezone.utc).timestamp()), "date": DAY, "open": None, "high": None, "low": None, "close": 105.25, "volume": None}
    assert result["coverage"]["chart"]["ohlc_count"] == 0
    assert result["coverage"]["chart"]["line_only_count"] == 1


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), True, "not-a-number", {}, None])
def test_nonfinite_or_invalid_close_is_omitted(bad):
    result = bundle(chart_payload={"points": [bar(close=bad)]})
    assert result["chart"]["available"] is False
    assert result["chart"]["points"] == []
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("overrides", [{"open": float("nan")}, {"high": 101}, {"low": 111}, {"high": 80, "low": 90}])
def test_invalid_ohlc_does_not_fabricate_candles(overrides):
    result = bundle(chart_payload={"points": [bar(**overrides)]})
    point = result["chart"]["points"][0]
    assert point["close"] == 105
    assert all(point[key] is None for key in ("open", "high", "low"))
    assert any("invalid OHLC" in warning for warning in result["warnings"])


def test_zero_prices_and_bad_volume_do_not_create_invalid_percentages():
    result = bundle(chart_payload={"resolution": "MINUTE", "points": [{"timestamp": EPOCH, "close": 0, "volume": float("inf")}, {"timestamp": EPOCH + 60, "close": 10, "volume": -1}]})
    assert result["chart"]["price_change_percent"] is None
    assert [point["volume"] for point in result["chart"]["points"]] == [None, None]
    json.dumps(result, allow_nan=False)


def test_chart_and_metadata_identity_mismatch_fail_closed():
    result = bundle(orderbook_id="ob-1", chart_payload={"orderbook_id": "foreign", "points": [bar()]}, metadata={"orderbook_id": "foreign", "name": "Foreign name", "currency": "EUR"})
    assert result["instrument"]["name"] is None
    assert result["chart"]["available"] is False
    assert any("identity mismatch" in warning for warning in result["warnings"])


def test_tv_only_instrument_has_links_without_fabricated_native_prices():
    result = bundle(tv_symbol="NYSE:BRK.B", metadata={"name": "Berkshire Hathaway", "ticker": "BRK.B", "currency": "USD"})
    assert result["instrument"]["orderbook_id"] is None
    assert result["instrument"]["display_symbol"] == "BRK.B"
    assert result["instrument"]["tradingview_chart_url"]
    assert result["chart"]["available"] is False


def test_upcoming_dates_are_not_snapped_to_chart_bars_and_are_estimates():
    result = bundle(chart_payload={"points": [bar()]}, tv_symbol="NASDAQ:EXAMPLE", tv_analytics={"as_of": "2026-10-05T18:00:00Z", "events": {"next_earnings_date": "2026-10-12", "next_earnings_time": "after_market_close"}})
    event = result["events"][0]
    assert event["event_date"] == "2026-10-12"
    assert event["event_at"] is None
    assert event["time_precision"] == "DATE"
    assert event["status"] == "UPCOMING"
    assert event["verification"] == "ESTIMATED"
    assert event["details"]["reported_time"] == "after_market_close"
    assert event["details"]["issuer_confirmed"] is False
    assert event["as_of"] == "2026-10-05T18:00:00Z"
    assert result["coverage"]["events"]["complete"] is False


@pytest.mark.parametrize("nested", [False, True])
def test_scanner_supports_previous_report_and_next_report(nested):
    scanner = {"earnings_release_date": int(datetime(2026, 7, 15, tzinfo=timezone.utc).timestamp()) * 1000, "earnings_release_next_date": "2026-10-15", "earnings_release_next_time": "before_market_open"}
    result = bundle(tv_symbol="NASDAQ:EXAMPLE", tv_analytics={"analytics": scanner} if nested else scanner)
    assert [(event["event_date"], event["status"]) for event in result["events"]] == [("2026-07-15", "HISTORICAL"), ("2026-10-15", "UPCOMING")]
    assert all(event["verification"] == "ESTIMATED" and event["event_at"] is None for event in result["events"])
    assert [event["details"]["report_phase"] for event in result["events"]] == ["LAST", "NEXT"]


def test_scanner_release_timestamp_is_only_used_when_it_matches_report_date():
    result = bundle(tv_analytics={"earnings_release_next_date": DAY, "earnings_release_next_time": EPOCH})
    assert result["events"][0]["event_at"] == "2026-10-05T10:00:00Z"
    mismatched = bundle(tv_analytics={"earnings_release_next_date": "2026-10-15", "earnings_release_next_time": EPOCH})
    assert mismatched["events"][0]["event_at"] is None


def test_foreign_tv_analytics_symbol_cannot_produce_dates():
    result = bundle(tv_symbol="NASDAQ:EXAMPLE", tv_analytics={"symbol": "NYSE:FOREIGN", "events": {"next_earnings_date": "2026-10-12"}, "analytics": {"earnings_release_date": DAY}})
    assert result["events"] == []
    assert result["coverage"]["tradingview_events"]["partial"] is True


def test_public_events_preserve_precise_source_clock_and_reject_unsafe_url():
    result = bundle(public_events=[{"id": "report", "kind": "EARNINGS", "event_at": "2026-10-07T00:30:00+02:00", "source": "ISSUER", "verification": "ISSUER_CONFIRMED", "source_url": "https://issuer.example/report"}, {"kind": "REPORT", "date": DAY, "source_url": "javascript:alert(1)", "estimated": True}])
    report = next(event for event in result["events"] if event["kind"] == "EARNINGS")
    assert report["event_date"] == "2026-10-07"
    assert report["event_at"] == "2026-10-06T22:30:00Z"
    assert report["timezone"] == "UTC+02:00"
    assert report["verification"] == "ISSUER_CONFIRMED"
    assert result["events"][0]["source_url"] is None
    assert result["events"][0]["verification"] == "ESTIMATED"


def test_naive_issuer_clock_needs_timezone_to_claim_exact_instant():
    result = bundle(public_events=[{"kind": "REPORT", "event_at": "2026-10-07T16:30:00"}, {"kind": "REPORT", "event_at": "2026-10-08T16:30:00", "timezone": "Europe/Stockholm"}])
    assert result["events"][0]["event_at"] is None
    assert result["events"][0]["timezone"] == "UNKNOWN"
    assert result["events"][1]["event_at"] == "2026-10-08T14:30:00Z"


def test_dividend_ex_date_and_payment_date_are_separate():
    result = bundle(public_events=[{"id": "div-1", "kind": "DIVIDEND", "ex_date": "2026-10-05", "payment_date": "2026-10-20", "label": "Dividend"}])
    assert [(event["kind"], event["event_date"], event["label"]) for event in result["events"]] == [("DIVIDEND_EX_DATE", "2026-10-05", "Dividend ex-date"), ("DIVIDEND_PAYMENT", "2026-10-20", "Dividend payment")]
    assert len({event["id"] for event in result["events"]}) == 2


def test_generic_dividend_never_becomes_inferred_ex_date():
    result = bundle(public_events=[{"kind": "DIVIDEND", "date": DAY}])
    assert result["events"][0]["kind"] == "DIVIDEND"
    assert result["events"][0]["details"]["date_type"] == "UNKNOWN"


def test_public_event_stream_cannot_bypass_private_scope_gate():
    result = bundle(public_events=[{"kind": "BUY", "date": DAY, "details": {"volume": 99}}, {"kind": "REPORT", "date": DAY, "account_id": "foreign"}, None, {"kind": "REPORT", "date": "invalid"}, {"kind": "DIVIDEND_PAYMENT", "date": DAY, "source": "AVANZA_TRANSACTIONS"}, {"kind": "DIVIDEND_PAYMENT", "date": DAY, "details": {"account_id": "private-account"}}])
    assert result["events"] == []
    assert result["coverage"]["public_events"]["skipped_count"] == 6


@pytest.mark.parametrize("scope", [{}, {"account_id": "acc-1"}, {"tenant_session_id": "tenant-1"}])
def test_private_markers_require_both_account_and_tenant(scope):
    result = bundle(orderbook_id="ob-1", transactions=[transaction()], stoploss_rows=[stop()], **scope)
    assert result["events"] == []
    assert result["levels"] == []
    assert result["coverage"]["private_markers"]["status"] == "BLOCKED"


@pytest.mark.parametrize("overrides", [{"account": {"id": "foreign"}}, {"account": {"id": "acc-1", "accountId": "foreign"}}, {"account_id": "foreign"}, {"orderbook": {"id": "foreign"}}, {"tenant_session_id": "foreign"}, {"account": None}, {"orderbook": None}])
def test_private_transactions_filter_foreign_and_unidentified_rows(overrides):
    result = private_bundle(transactions=[transaction(id="foreign-secret", **overrides), transaction()])
    assert len(result["events"]) == 1
    assert result["events"][0]["details"]["source_id"] == "tx-1"
    assert "foreign-secret" not in json.dumps(result)
    assert result["coverage"]["transactions"]["filtered_count"] == 1


def test_private_envelope_supplies_missing_identity_but_not_conflicting_identity():
    result = private_bundle(transactions={"account_id": "acc-1", "orderbook_id": "ob-1", "tenant_session_id": "tenant-1", "transactions": [{"id": "scoped-display", "Type": "SELL", "Trade Date": DAY, "Volume": 1, "Price": 106}, transaction(id="foreign", account={"id": "other"})]})
    assert len(result["events"]) == 1
    assert result["events"][0]["kind"] == "SELL"
    assert result["events"][0]["details"]["volume"] == 1


def test_raw_transactions_have_stable_ids_and_dividend_is_payment_not_ex_date():
    rows = [transaction(), transaction(id="tx-2", type="SELL"), transaction(id="tx-3", type="DIVIDEND")]
    result = private_bundle(transactions=rows)
    assert {event["kind"] for event in result["events"]} == {"BUY", "SELL", "DIVIDEND_PAYMENT"}
    assert {event["id"] for event in result["events"]} == {event["id"] for event in private_bundle(transactions=list(reversed(rows)))["events"]}
    div = next(event for event in result["events"] if event["kind"] == "DIVIDEND_PAYMENT")
    assert div["details"]["date_type"] == "PAYMENT"
    assert all(event["verification"] == "BROKER_RECORDED" for event in result["events"])


@pytest.mark.parametrize("dates", [{"tradeDate": DAY}, {"transactionDate": DAY}, {"transactionDate": "2026-10-05T10:00:00Z"}, {"time": EPOCH}, {"transactionTime": EPOCH * 1000}])
def test_raw_transaction_nested_instrument_and_date_aliases(dates):
    row = transaction(orderbook=None, instrument={"orderbook": {"id": "ob-1"}}, tradeDate=None, **{key: value for key, value in dates.items() if key != "tradeDate"})
    if "tradeDate" in dates:
        row["tradeDate"] = dates["tradeDate"]
    result = private_bundle(transactions=[row])
    assert result["events"][0]["event_date"] == DAY
    assert result["coverage"]["transactions"]["event_count"] == 1


def test_transaction_native_price_and_amount_units_are_not_chart_currency():
    result = private_bundle(transactions=[transaction(priceInTransactionCurrency={"value": 1000, "unit": "SEK"}, amount={"value": 2000, "unit": "SEK"})])
    details = result["events"][0]["details"]
    assert details["price_currency"] == "SEK"
    assert details["amount_currency"] == "SEK"
    assert details["currency"] == "SEK"


def test_private_failure_envelopes_remain_incomplete_even_with_empty_arrays():
    result = private_bundle(transactions={"transactions": [], "complete": False}, stoploss_rows={"items": [], "complete": False})
    assert result["coverage"]["private_markers"]["status"] == "UNAVAILABLE"
    assert result["coverage"]["private_markers"]["complete"] is False


@pytest.mark.parametrize("shape", ["list", "transactions", "items"])
def test_supported_history_shapes_keep_scoped_trades_and_dividend_payments(shape):
    rows = [transaction(), transaction(id="dividend", type="DIVIDEND"), transaction(id="foreign-secret", account={"id": "another-account"})]
    history = rows if shape == "list" else {shape: rows}
    result = private_bundle(transactions=history, stoploss_rows=[])
    assert {event["kind"] for event in result["events"]} == {"BUY", "DIVIDEND_PAYMENT"}
    assert result["coverage"]["transactions"]["event_count"] == 2
    assert result["coverage"]["transactions"]["filtered_count"] == 1
    assert result["coverage"]["private_markers"]["status"] == "PARTIAL"
    assert "foreign-secret" not in json.dumps(result)


@pytest.mark.parametrize("history", [{"transactions": None}, {"transactions": {}}, {"items": "not-an-array"}, {"transactionGroups": []}, {"transaction_details": []}])
def test_invalid_history_shapes_cannot_claim_complete_empty_history(history):
    result = private_bundle(transactions=history, stoploss_rows=[])
    assert result["events"] == []
    assert result["coverage"]["transactions"]["complete"] is False
    assert result["coverage"]["private_markers"]["status"] == "UNAVAILABLE"
    assert any("AVANZA_TRANSACTIONS" in warning for warning in result["warnings"])


@pytest.mark.parametrize("failure", [{"complete": False}, {"ok": False}, {"truncation_risk": True}])
def test_incomplete_history_flags_preserve_valid_markers_without_completeness(failure):
    result = private_bundle(transactions={"items": [transaction()], **failure}, stoploss_rows=[])
    assert len(result["events"]) == 1
    assert result["events"][0]["kind"] == "BUY"
    assert result["coverage"]["private_markers"]["status"] == "PARTIAL"
    assert result["coverage"]["private_markers"]["complete"] is False


def test_conflicting_history_envelope_cannot_override_exact_row_scope():
    result = private_bundle(transactions={"tenant_session_id": "foreign-tenant", "transactions": [transaction()]}, stoploss_rows=[])
    assert result["events"] == []
    assert result["coverage"]["transactions"]["filtered_count"] == 1
    assert "foreign-tenant" not in json.dumps(result)


def test_trade_date_takes_precedence_over_posting_timestamp():
    result = private_bundle(transactions=[transaction(tradeDate=DAY, date="2026-10-06T09:00:00Z")])
    assert result["events"][0]["event_date"] == DAY
    assert result["events"][0]["event_at"] is None
    assert result["events"][0]["time_precision"] == "DATE"


def test_public_tradingview_reports_never_claim_issuer_confirmation():
    result = bundle(public_events=[{"kind": "EARNINGS", "date": DAY, "verification": "ISSUER_CONFIRMED", "source": "TRADINGVIEW_SCANNER"}])
    assert result["events"][0]["verification"] == "ESTIMATED"


def test_unexecuted_future_and_undated_transactions_do_not_become_execution_markers():
    result = private_bundle(transactions=[transaction(id="pending", status="PENDING"), transaction(id="future", tradeDate="2026-10-12"), transaction(id="undated", tradeDate=None), transaction()])
    assert len(result["events"]) == 1
    assert result["coverage"]["transactions"]["skipped_count"] == 3
    assert result["coverage"]["transactions"]["complete"] is False


def test_absolute_stop_and_percentage_summary_never_share_invented_price():
    result = private_bundle(stoploss_rows=[stop(), stop(stop_loss_id="percent", trigger_type="FOLLOW_DOWNWARDS", trigger_value_type="PERCENTAGE", trigger_value=5)])
    assert len(result["levels"]) == 1
    assert result["levels"][0]["price"] == 90
    summary = result["coverage"]["stoploss"]["percentage_triggers"][0]
    assert summary["value"] == 5
    assert "price" not in summary
    assert result["events"] == []


@pytest.mark.parametrize("overrides", [{"account_id": "other"}, {"orderbook_id": "other"}, {"tenant_session_id": "other"}, {"trigger_value": float("nan")}, {"trigger_value": -1}, {"status": "ERROR"}, {"status": "CANCELLED"}, {"valid_until": "2026-10-01"}, {"trigger_type": "FOLLOW_DOWNWARDS"}, {"currency": "EUR"}])
def test_invalid_or_foreign_stops_cannot_produce_price_levels(overrides):
    assert private_bundle(stoploss_rows=[stop(**overrides)])["levels"] == []


def test_private_marker_coverage_not_requested_missing_and_empty_are_distinct():
    not_requested = private_bundle()
    assert not_requested["coverage"]["private_markers"]["status"] == "NOT_REQUESTED"
    assert not_requested["coverage"]["private_markers"]["enabled"] is False
    missing = private_bundle(transactions={"error": "history unavailable"}, stoploss_rows={"error": "stops unavailable"})
    assert missing["coverage"]["private_markers"]["status"] == "UNAVAILABLE"
    assert missing["coverage"]["private_markers"]["complete"] is False
    empty = private_bundle(transactions=[], stoploss_rows=[])
    assert empty["coverage"]["private_markers"]["status"] == "AVAILABLE"
    assert empty["coverage"]["private_markers"]["complete"] is True
    assert empty["coverage"]["private_markers"]["available"] is False


def test_partial_sources_preserve_valid_other_sections_and_source_warnings():
    result = private_bundle(chart_payload={"points": [bar()], "as_of": "2026-10-05T18:00:00Z"}, tv_analytics={"error": "scanner unavailable"}, public_events={"error": "calendar unavailable"}, transactions={"account_id": "acc-1", "truncation_risk": True, "transactions": [transaction()]}, warnings=["upstream metadata incomplete"])
    assert result["chart"]["available"] is True
    assert len(result["events"]) == 1
    assert result["coverage"]["transactions"]["complete"] is False
    assert result["coverage"]["private_markers"]["status"] == "PARTIAL"
    assert result["sources"][0]["as_of"] == "2026-10-05T18:00:00Z"
    assert "upstream metadata incomplete" in result["warnings"]
    assert any("scanner unavailable" in warning for warning in result["warnings"])
    assert any("calendar unavailable" in warning for warning in result["warnings"])


def test_json_safe_output_and_no_input_mutation():
    payload = {"points": [bar(close=Decimal("105.25"))], "resolution": "DAY"}
    events = [{"kind": "REPORT", "date": DAY, "details": {"metric": float("nan"), "amount": Decimal("2.5"), "date": datetime(2026, 10, 5), "unsupported": object()}}]
    original = copy.deepcopy(payload)
    result = bundle(chart_payload=payload, public_events=events)
    assert payload == original
    assert isinstance(events[0]["details"]["amount"], Decimal)
    assert result["events"][0]["details"]["metric"] is None
    assert result["events"][0]["details"]["unsupported"] is None
    json.dumps(result, allow_nan=False)


def test_duplicate_transaction_ids_update_coverage_and_warn():
    result = private_bundle(transactions=[transaction(), transaction()], stoploss_rows=[])
    assert len(result["events"]) == 1
    assert result["coverage"]["transactions"]["event_count"] == 1
    assert result["coverage"]["transactions"]["duplicate_count"] == 1
    assert result["coverage"]["private_markers"]["transaction_count"] == 1
    assert result["coverage"]["private_markers"]["complete"] is False


def test_upstream_timestamps_are_preserved_on_private_and_public_events():
    source_stamp = "2026-10-05T18:00:00Z"
    result = private_bundle(transactions={"transactions": [transaction()], "as_of": source_stamp}, stoploss_rows={"stoplosses": [stop()], "as_of": source_stamp}, public_events={"events": [{"kind": "REPORT", "date": DAY}], "as_of": source_stamp})
    assert all(event["as_of"] == source_stamp for event in result["events"])
    assert result["levels"][0]["as_of"] == source_stamp


def test_nested_scanner_identity_mismatch_and_zero_dates_do_not_emit_events():
    foreign = bundle(tv_symbol="NASDAQ:EXAMPLE", tv_analytics={"symbol": "NASDAQ:EXAMPLE", "analytics": {"symbol": "NYSE:FOREIGN", "earnings_release_next_date": "2026-10-12"}})
    assert foreign["events"] == []
    assert bundle(tv_analytics={"earnings_release_next_date": "0"})["events"] == []


def test_duplicate_stop_ids_and_public_provider_counts_remain_explicit():
    result = private_bundle(stoploss_rows=[stop(), stop()], transactions=[], public_events=[{"kind": "EARNINGS", "date": DAY, "source": "TRADINGVIEW"}])
    assert result["coverage"]["stoploss"]["level_count"] == 1
    assert result["coverage"]["stoploss"]["duplicate_count"] == 1
    assert result["coverage"]["private_markers"]["complete"] is False
    assert result["coverage"]["tradingview_events"]["event_count"] == 0
    assert result["coverage"]["public_events"]["event_count"] == 1


def test_malformed_analytics_cannot_break_valid_prices():
    result = bundle(chart_payload={"points": [bar()]}, tv_analytics="provider failure")
    assert result["chart"]["available"] is True
    assert result["coverage"]["tradingview_events"]["partial"] is True
    assert any("invalid payload" in warning for warning in result["warnings"])


@pytest.mark.parametrize("payload", ["failure", [], {"error": "failed"}, {"points": "bad"}])
def test_malformed_chart_payload_is_best_effort_unavailable(payload):
    result = bundle(chart_payload=payload, public_events=[{"kind": "REPORT", "date": DAY}])
    assert result["chart"]["available"] is False
    assert len(result["events"]) == 1
