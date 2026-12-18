"""Read-only chart fetching and strict tenant-bound overlay integration."""

import pytest

from avanza.constants import Resolution
from avanza.models.chart_data import ChartData

from avanza_mcp.asset_chart import build_asset_chart_bundle
from avanza_mcp.config import ACCOUNT_PERFORMANCE_PERIOD_CHOICES
from avanza_mcp.core.kernel import TradingKernel
from avanza_mcp.market_data import instrument_chart_summary_from_payload, map_account_performance_period
from avanza_mcp.mcp.catalog import MCP_TOOLS


@pytest.fixture
def kernel(monkeypatch, tmp_path):
    monkeypatch.setattr("avanza_mcp.config.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("avanza_mcp.config.PAPER_SESSION_FILE", tmp_path / "paper.json")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")
    result = TradingKernel()
    result.init_kernel_state()
    monkeypatch.setattr(
        "avanza_mcp.external.tradingview_data.tradingview_scan_with_field_fallback",
        lambda **kwargs: ({"rows": [{"symbol": kwargs["symbols"][0], "description": "Example company",
                                    "currency": "USD", "earnings_release_date": "2026-08-01",
                                    "earnings_release_next_date": "2026-11-01"}]}, []),
    )
    yield result
    result.shutdown_event.set()


class ChartBroker:
    def __init__(self):
        self.calls = []

    def get_chart_data(self, book, period, resolution):
        self.calls.append((book, period.value, resolution.value))
        return {"ohlc": [{"timestamp": 1788220800000, "open": 10, "high": 12, "low": 9, "close": 11, "volume": 5},
                         {"timestamp": 1788307200000, "open": 11, "high": 13, "low": 10, "close": 12, "volume": 6}]}


def session(kernel, broker, account_id, label):
    return kernel.register_tenant_session(broker, {"accounts": [{"id": account_id, "name": label}]}, None, [], [], label=label)


@pytest.fixture
def provider_chart_payload():
    return {
        "ohlc": [{"timestamp": 1788220800000, "open": 10, "high": 12, "low": 9, "close": 11, "totalVolumeTraded": 5}],
        "metadata": {"resolution": {"chartResolution": "day", "availableResolutions": ["hour", "day", "week"]}},
        "from": "2026-09-01", "to": "2026-09-02", "previousClosingPrice": 10,
    }


@pytest.mark.parametrize("as_model", [False, True])
@pytest.mark.parametrize("effective,available,calendar", [
    ("day", ["hour", "day", "week"], True),
    ("week", ["day", "week", "month"], True),
    ("month", ["day", "week", "month"], True),
    ("quarter", ["month", "quarter"], True),
    ("hour", ["minute", "hour", "day"], False),
])
def test_real_nested_provider_resolution_in_dict_and_installed_model(provider_chart_payload, as_model, effective, available, calendar):
    provider_chart_payload["metadata"]["resolution"] = {"chartResolution": effective, "availableResolutions": available}
    payload = ChartData.model_validate(provider_chart_payload) if as_model else provider_chart_payload
    summary = instrument_chart_summary_from_payload(payload, orderbook_id="1234", period="ONE_MONTH", resolution="MINUTE")
    assert summary["resolution"] == effective.upper()
    assert summary["requested_resolution"] == "MINUTE"
    assert summary["available_resolutions"] == [value.upper() for value in available]
    assert summary["from"] == "2026-09-01" and summary["to"] == "2026-09-02"
    assert summary["previous_closing_price"] == 10
    result = build_asset_chart_bundle(chart_payload=summary, orderbook_id="1234")
    assert result["chart"]["resolution"] == effective.upper()
    assert result["chart"]["available_resolutions"] == summary["available_resolutions"]
    assert isinstance(result["chart"]["points"][0]["time"], str if calendar else int)
    assert result["coverage"]["chart"]["complete"] is True


@pytest.mark.parametrize("scalar,expected", [(None, "HOUR"), ("DAY", "DAY"), ("day", "DAY"), (Resolution.DAY, "DAY"), ("five_minutes", "FIVE_MINUTES")])
def test_legacy_scalar_resolution_remains_supported(provider_chart_payload, scalar, expected):
    provider_chart_payload["metadata"]["resolution"] = scalar
    summary = instrument_chart_summary_from_payload(provider_chart_payload, orderbook_id="1234", period="ONE_MONTH", resolution="hour")
    assert summary["resolution"] == expected
    assert summary["requested_resolution"] == "HOUR"
    assert summary["available_resolutions"] == []


@pytest.mark.parametrize("invalid", [{}, [], {"chartResolution": {}}, {"chartResolution": "unknown"}, {"chartResolution": True}])
def test_invalid_resolution_metadata_never_stringifies_objects(provider_chart_payload, invalid):
    provider_chart_payload["metadata"]["resolution"] = invalid
    summary = instrument_chart_summary_from_payload(provider_chart_payload, orderbook_id="1234", period="ONE_MONTH", resolution="WEEK")
    assert summary["resolution"] == "WEEK"
    assert summary["available_resolutions"] == []
    result = build_asset_chart_bundle(chart_payload=summary)
    assert result["chart"]["points"][0]["time"] == "2026-09-01"
    assert result["coverage"]["chart"]["complete"] is False
    assert any("resolution metadata is invalid" in warning for warning in result["warnings"])


@pytest.mark.parametrize("available,expected", [
    (None, []), ("day", []), ({"day": True}, []),
    (["day", "DAY", "week", Resolution.HOUR, "five_minutes", None, {}, True, 1, "unknown"], ["DAY", "WEEK", "HOUR", "FIVE_MINUTES"]),
])
def test_provider_resolution_choices_are_canonical_deduplicated_and_optional(provider_chart_payload, available, expected):
    provider_chart_payload["metadata"]["resolution"]["availableResolutions"] = available
    summary = instrument_chart_summary_from_payload(provider_chart_payload, orderbook_id="1234", period="ONE_MONTH", resolution="DAY")
    assert summary["available_resolutions"] == expected
    assert summary["resolution"] == "DAY"


def test_nested_resolution_reaches_bundle_and_keeps_period_resolution_cache_keys(kernel, monkeypatch):
    class NestedChartBroker(ChartBroker):
        def get_chart_data(self, book, period, resolution):
            payload = super().get_chart_data(book, period, resolution)
            available = ["hour", "day", "week"] if period.value == "ONE_MONTH" else ["day", "week", "month"]
            payload["metadata"] = {"resolution": {"chartResolution": "day", "availableResolutions": available}}
            return payload

    broker = NestedChartBroker()
    kernel.load_active_state_from_tenant(session(kernel, broker, "account-one", "One"))
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {"currency": "USD"})
    arguments = {"orderbook_id": "1234", "period": "ONE_MONTH", "resolution": "hour"}
    first = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", arguments)
    again = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", arguments)
    assert first["chart"]["resolution"] == "DAY"
    assert first["chart"]["requested_resolution"] == "HOUR"
    assert first["chart"]["available_resolutions"] == ["HOUR", "DAY", "WEEK"]
    assert first["chart"]["points"][0]["time"] == "2026-09-01"
    assert first["chart"] == again["chart"]
    assert first["coverage"]["private_markers"]["requested"] is False
    third = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {**arguments, "period": "THREE_MONTHS"})
    assert third["chart"]["period"] == "THREE_MONTHS"
    assert third["chart"]["available_resolutions"] == ["DAY", "WEEK", "MONTH"]
    fourth = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {**arguments, "resolution": "WEEK"})
    assert fourth["chart"]["requested_resolution"] == "WEEK"
    assert broker.calls == [("1234", "ONE_MONTH", "HOUR"), ("1234", "THREE_MONTHS", "HOUR"), ("1234", "ONE_MONTH", "WEEK")]


@pytest.mark.parametrize("tool", ["avanza_instrument_chart", "avanza_instrument_chart_bundle"])
def test_summary_omits_points_without_changing_provider_range_or_cached_series(kernel, monkeypatch, tool):
    broker = ChartBroker()
    kernel.load_active_state_from_tenant(session(kernel, broker, "account-one", "One"))
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {"currency": "USD"})
    args = {"orderbook_id": "1234", "period": "ONE_MONTH", "resolution": "DAY"}
    with pytest.raises(ValueError, match="include_points"):
        kernel.execute_mcp_tool(tool, {**args, "include_points": "false"})
    assert not broker.calls
    summary = kernel.execute_mcp_tool(tool, {**args, "include_points": False})
    full = kernel.execute_mcp_tool(tool, args)
    series = summary.get("chart", summary)
    original = full.get("chart", full)
    assert series["point_count"] == len(original["points"]) == 2
    assert series["points_omitted"] and series["returned_point_count"] == 0 and "points" not in series
    assert (series["from"], series["to"], series["resolution"]) == (original["from"], original["to"], "DAY")
    if "chart" in full:
        assert summary["coverage"]["chart"] == full["coverage"]["chart"]
        assert summary["warnings"] == full["warnings"]
        assert broker.calls == [("1234", "ONE_MONTH", "DAY")]


def test_existing_period_and_resolution_choices_still_reach_provider_unchanged(kernel):
    broker = ChartBroker()
    for period in ACCOUNT_PERFORMANCE_PERIOD_CHOICES:
        _, period_enum = map_account_performance_period(period)
        for resolution in Resolution:
            summary = kernel.instrument_chart_snapshot(broker, "1234", period, resolution.value)
            assert summary["period"] == period
            assert summary["requested_resolution"] == resolution.value
            assert summary["resolution"] == resolution.value
            assert summary["available_resolutions"] == []
            assert broker.calls[-1] == ("1234", period_enum.value, resolution.value)


def test_symbol_only_bundle_needs_no_avanza_session(kernel):
    result = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {"tv_symbol": "NASDAQ:EXAMPLE"})
    assert result["instrument"]["tradingview_chart_url"] == "https://www.tradingview.com/chart/?symbol=NASDAQ%3AEXAMPLE"
    assert result["chart"]["available"] is False
    assert result["coverage"]["private_markers"]["requested"] is False
    assert result["instrument"]["currency"] == "USD"
    assert len(result["events"]) == 2
    assert not kernel.live_mutations_allowed()


@pytest.mark.parametrize("identity", [{"ticker": "NASDAQ:OTHER"}, {}, {"ticker": "NASDAQ:EXAMPLE", "symbol": "NASDAQ:OTHER"}])
def test_calendar_rejects_missing_or_conflicting_scanner_identity(kernel, monkeypatch, identity):
    monkeypatch.setattr(
        "avanza_mcp.external.tradingview_data.tradingview_scan_with_field_fallback",
        lambda **kwargs: ({"rows": [{**identity, "description": "Wrong stock", "currency": "EUR",
                                     "earnings_release_next_date": "2026-11-01"}]}, []),
    )
    result = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {"tv_symbol": "NASDAQ:EXAMPLE"})
    assert result["instrument"]["name"] is None
    assert result["instrument"]["currency"] is None
    assert result["events"] == []
    assert any("calendar unavailable" in warning for warning in result["warnings"])


@pytest.mark.parametrize("arguments", [{}, {"tv_symbol": "EXAMPLE"}, {"tv_symbol": "javascript:alert(1)"}, {"orderbook_id": "../../secret"}])
def test_chart_bundle_rejects_invalid_identity(kernel, arguments):
    with pytest.raises(ValueError):
        kernel.execute_mcp_tool("avanza_instrument_chart_bundle", arguments)


def test_native_prices_cached_by_period_and_not_changed_by_calendar_failure(kernel, monkeypatch):
    broker = ChartBroker()
    context = session(kernel, broker, "account-one", "One")
    kernel.load_active_state_from_tenant(context)
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {"name": "Example (EX)", "ticker": "EX", "market": "NASDAQ", "currency": "USD"})
    calendar_calls = []

    def unavailable(**kwargs):
        calendar_calls.append(kwargs)
        raise RuntimeError("Provider temporarily unavailable")

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_scan_with_field_fallback", unavailable)
    arguments = {"orderbook_id": "1234"}
    first = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", arguments)
    again = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", arguments)
    assert first["chart"]["available"] and first["chart"]["as_of"] == again["chart"]["as_of"]
    assert len(broker.calls) == 1
    assert len(calendar_calls) == 1
    assert any("calendar unavailable" in warning for warning in first["warnings"])
    first["chart"]["points"].clear()
    assert len(again["chart"]["points"]) == 2
    kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {**arguments, "period": "ONE_YEAR"})
    assert len(broker.calls) == 2


def test_private_overlay_scope_restores_active_session_and_blocks_foreign_account(kernel, monkeypatch):
    first = session(kernel, ChartBroker(), "account-one", "One")
    second = session(kernel, ChartBroker(), "account-two", "Two")
    kernel.load_active_state_from_tenant(first)
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {"name": "Example", "ticker": "EX", "market": "NASDAQ", "currency": "USD"})
    seen = []

    def transactions(avanza, account_id, **kwargs):
        seen.append((kernel.active_session_id, account_id, avanza))
        return {"raw_payload": {"transactions": [
            {"id": "tx-one", "account": {"id": "account-two"}, "instrument": {"orderbook": {"id": "1234"}}, "type": "BUY", "date": "2026-09-01", "volume": 2, "price": 11},
            {"id": "foreign", "account": {"id": "account-one"}, "instrument": {"orderbook": {"id": "1234"}}, "type": "BUY", "date": "2026-09-01"},
        ]}, "truncation_risk": False}

    monkeypatch.setattr(kernel, "transactions_snapshot", transactions)
    monkeypatch.setattr(kernel, "stoploss_snapshot", lambda *args, **kwargs: {"stoplosses": []})
    args = {"orderbook_id": "1234", "include_private_markers": True,
            "tenant_session_id": second.session_id, "account_id": "account-two"}
    result = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", args)
    assert kernel.active_session_id == first.session_id
    assert seen == [(second.session_id, "account-two", second.avanza)]
    trades = [event for event in result["events"] if event["kind"] == "BUY"]
    assert len(trades) == 1
    assert trades[0]["details"]["account_id"] == "account-two"
    assert "foreign" not in str(result)
    with pytest.raises(ValueError, match="does not belong"):
        kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {**args, "account_id": "account-one"})
    assert kernel.active_session_id == first.session_id
    with pytest.raises(ValueError, match="explicit"):
        kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {"orderbook_id": "1234", "include_private_markers": True})


def test_mismatched_supplied_tradingview_symbol_rejected(kernel, monkeypatch):
    context = session(kernel, ChartBroker(), "account-one", "One")
    kernel.load_active_state_from_tenant(context)
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {"ticker": "EX", "market": "NASDAQ"})
    with pytest.raises(ValueError, match="does not match"):
        kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {"orderbook_id": "1234", "tv_symbol": "NYSE:OTHER"})


def test_mcp_catalog_has_bundle_schema():
    schema = next(tool["inputSchema"] for tool in MCP_TOOLS if tool["name"] == "avanza_instrument_chart_bundle")
    assert schema["properties"]["include_private_markers"]["default"] is False
    assert schema["properties"]["period"]["default"] == "ONE_MONTH"
    assert schema["anyOf"] == [{"required": ["orderbook_id"]}, {"required": ["tv_symbol"]}]


def test_calendar_failure_cache_remains_bounded(kernel, monkeypatch):
    def unavailable(**kwargs):
        raise RuntimeError("Calendar unavailable")

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_scan_with_field_fallback", unavailable)
    for index in range(70):
        kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {"tv_symbol": f"NASDAQ:EX{index}"})
    assert len(kernel._asset_chart_read_cache) == 64


@pytest.mark.parametrize("metadata", [
    {"orderbook_id": "9999"},
    {"orderbook_id": "1234", "currency_conflicts": [{"type": "ORDERBOOK_ID_MISMATCH", "payload_orderbook_id": "9999"}]},
])
def test_metadata_identity_mismatch_cannot_link_an_unrelated_stock(kernel, monkeypatch, metadata):
    context = session(kernel, ChartBroker(), "account-one", "One")
    kernel.load_active_state_from_tenant(context)
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {
        **metadata, "name": "Wrong stock", "ticker": "WRONG", "exchange": "NYSE",
    })
    result = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {"orderbook_id": "1234"})
    assert result["chart"]["available"]
    assert result["instrument"]["name"] is None
    assert result["instrument"]["tradingview_symbol"] is None
    assert "WRONG" not in str(result)
    assert any("identity mismatch" in warning for warning in result["warnings"])


def test_missing_raw_transactions_are_unavailable_not_complete(kernel, monkeypatch):
    context = session(kernel, ChartBroker(), "account-one", "One")
    kernel.load_active_state_from_tenant(context)
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {"currency": "USD"})
    monkeypatch.setattr(kernel, "transactions_snapshot", lambda *args, **kwargs: {"transactions": []})
    monkeypatch.setattr(kernel, "stoploss_snapshot", lambda *args, **kwargs: {"stoplosses": []})
    result = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {
        "orderbook_id": "1234", "include_private_markers": True,
        "account_id": "account-one", "tenant_session_id": context.session_id,
    })
    assert result["coverage"]["transactions"]["complete"] is False
    assert result["coverage"]["private_markers"]["complete"] is False
    assert any("transaction markers unavailable" in warning for warning in result["warnings"])


def test_intraday_private_history_uses_chart_start_date(kernel, monkeypatch):
    context = session(kernel, ChartBroker(), "account-one", "One")
    kernel.load_active_state_from_tenant(context)
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {"currency": "USD"})
    from_dates = []

    def transactions(*args, **kwargs):
        from_dates.append(kwargs["transactions_from"].isoformat())
        return {"raw_payload": {"transactions": []}, "complete": True}

    monkeypatch.setattr(kernel, "transactions_snapshot", transactions)
    monkeypatch.setattr(kernel, "stoploss_snapshot", lambda *args, **kwargs: {"stoplosses": []})
    result = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {
        "orderbook_id": "1234", "period": "ONE_YEAR", "resolution": "HOUR", "include_private_markers": True,
        "account_id": "account-one", "tenant_session_id": context.session_id,
    })
    assert from_dates == ["2026-09-01"]
    assert result["chart"]["resolution"] == "HOUR"
    assert not any("past 31 days" in warning for warning in result["warnings"])


def test_dividend_and_alternate_transaction_dates_reach_marker_normalization(kernel, monkeypatch):
    requested_types = []

    class TransactionsBroker(ChartBroker):
        def get_transactions_details(self, **kwargs):
            requested_types.extend(kind.value for kind in kwargs["transaction_details_types"])
            scope = {"account": {"id": "account-one"}, "orderbook": {"id": "1234"}}
            return {"transactions": [
                {**scope, "id": "dividend", "type": "DIVIDEND", "transactionDate": "2026-09-03", "amount": 5},
                {**scope, "id": "buy", "type": "BUY", "time": "2026-09-04T12:00:00Z", "volume": 1, "price": 12},
                {**scope, "id": "old", "type": "BUY", "time": "2025-09-04T12:00:00Z", "volume": 1},
            ]}

    context = session(kernel, TransactionsBroker(), "account-one", "One")
    kernel.load_active_state_from_tenant(context)
    monkeypatch.setattr(kernel, "orderbook_metadata_for_quote", lambda *args, **kwargs: {"currency": "USD"})
    monkeypatch.setattr(kernel, "stoploss_snapshot", lambda *args, **kwargs: {"stoplosses": []})
    result = kernel.execute_mcp_tool("avanza_instrument_chart_bundle", {
        "orderbook_id": "1234", "include_private_markers": True,
        "account_id": "account-one", "tenant_session_id": context.session_id,
    })
    assert set(requested_types) == {"BUY", "SELL", "DIVIDEND"}
    assert {event["kind"] for event in result["events"]} == {"BUY", "DIVIDEND_PAYMENT"}
    assert {event["event_date"] for event in result["events"]} == {"2026-09-03", "2026-09-04"}
    assert "TRANSACTION:" in result["events"][0]["id"]
