from datetime import date

import pytest

from avanza_mcp.performance_attribution import (
    build_account_cost_attribution,
    summarize_cash_events,
)
from avanza_mcp.frozen_holdings_attribution import build_frozen_holdings_attribution


def point(day: str, relative: float, value: float) -> dict:
    return {
        "date": day,
        "timestamp": 0,
        "development_relative": {"value": relative, "unit": "%"},
        "account_value": {"value": value, "unit": "SEK"},
    }


def test_cost_attribution_reproduces_actual_path_and_adds_back_costs():
    result = build_account_cost_attribution(
        account_id="acc-1",
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", -1.0, 990.0),
            point("2026-05-08", -2.0, 980.0),
        ],
        transaction_rows=[
            {
                "Trade Date": "2026-05-07T10:00:00",
                "Type": "BUY",
                "Amount": "1000 SEK",
                "Commission": "10 SEK",
                "ISIN": "US0000000001",
            }
        ],
        cash_event_rows=[],
        start_date=date(2026, 5, 6),
        fx_fee_rate=0.0025,
        include_daily=True,
        top_cost_days=5,
    )

    assert result["returns"]["actual_percent"] == pytest.approx(-2.0)
    assert result["returns"]["zero_commission_percent"] == pytest.approx(-1.01010101)
    assert result["returns"]["zero_commission_plus_modeled_fx_percent"] == pytest.approx(-0.76262626)
    assert result["costs"]["posted_commission_sek"] == pytest.approx(10.0)
    assert result["costs"]["modeled_fx_sek"] == pytest.approx(2.5)
    assert result["monthly"][0]["month"] == "2026-05"
    assert len(result["daily"]) == 2


def test_first_performance_date_trade_counts_as_cost_without_return_interval():
    points = [
        point("2026-01-31", 0.0, 1000.0),
        point("2026-02-01", -1.0, 990.0),
        point("2026-02-02", -2.0, 980.0),
    ]
    later_trade = {
        "Trade Date": "2026-02-01",
        "Type": "SELL",
        "Amount": "500 SEK",
        "Commission": "5 SEK",
        "ISIN": "US0000000001",
    }
    arguments = {
        "account_id": "acc-1",
        "performance_points": points,
        "cash_event_rows": [],
        "start_date": date(2026, 1, 31),
        "fx_fee_rate": 0.0025,
        "include_daily": True,
        "top_cost_days": 2,
    }
    comparison = build_account_cost_attribution(transaction_rows=[later_trade], **arguments)
    result = build_account_cost_attribution(
        transaction_rows=[
            {
                "Trade Date": "2026-01-31",
                "Type": "BUY",
                "Amount": "1000 SEK",
                "Commission": "20 SEK",
                "ISIN": "US0000000002",
            },
            later_trade,
        ],
        **arguments,
    )

    assert result["costs"]["turnover_sek"] == pytest.approx(1500.0)
    assert result["costs"]["posted_commission_sek"] == pytest.approx(25.0)
    assert result["costs"]["modeled_fx_sek"] == pytest.approx(3.75)
    assert len(result["monthly"]) == 2
    assert result["monthly"][0]["month"] == "2026-01"
    assert result["monthly"][0]["performance_days"] == 0
    assert result["monthly"][0]["commission_sek"] == pytest.approx(20.0)
    assert result["monthly"][0]["modeled_fx_sek"] == pytest.approx(2.5)
    assert result["monthly"][1]["month"] == "2026-02"
    assert result["monthly"][1]["performance_days"] == 2
    assert result["monthly"][1]["commission_sek"] == pytest.approx(5.0)
    assert result["monthly"][1]["modeled_fx_sek"] == pytest.approx(1.25)
    assert result["top_cost_days"][0]["date"] == "2026-01-31"
    assert result["top_cost_days"][0]["cost_only"] is True
    assert result["daily"] == comparison["daily"]
    assert result["returns"] == comparison["returns"]


def test_first_date_cost_is_not_counted_twice_when_points_share_that_date():
    arguments = dict(
        account_id="acc-1",
        performance_points=[
            point("2026-01-31", 0.0, 1000.0),
            point("2026-01-31", 0.0, 1000.0),
            point("2026-01-31", 0.0, 1000.0),
            point("2026-02-01", -1.0, 990.0),
        ],
        cash_event_rows=[],
        start_date=date(2026, 1, 31),
        fx_fee_rate=0.0025,
        include_daily=True,
        top_cost_days=2,
    )
    comparison = build_account_cost_attribution(transaction_rows=[], **arguments)
    result = build_account_cost_attribution(
        transaction_rows=[
            {
                "Trade Date": "2026-01-31",
                "Type": "BUY",
                "Amount": "1000 SEK",
                "Commission": "20 SEK",
                "ISIN": "US0000000002",
            }
        ],
        **arguments,
    )

    assert result["costs"]["turnover_sek"] == pytest.approx(1000.0)
    assert result["costs"]["posted_commission_sek"] == pytest.approx(20.0)
    assert result["costs"]["modeled_fx_sek"] == pytest.approx(2.5)
    assert result["monthly"][0]["commission_sek"] == pytest.approx(20.0)
    assert sum(row["commission_sek"] for row in result["top_cost_days"]) == pytest.approx(20.0)
    assert result["daily"] == comparison["daily"]
    assert result["returns"] == comparison["returns"]


def test_cost_attribution_deduplicates_exact_transaction_rows():
    row = {
        "Trade Date": "2026-05-07",
        "Type": "SELL",
        "Amount": "500 SEK",
        "Commission": "5 SEK",
        "ISIN": "SE0000000001",
    }
    result = build_account_cost_attribution(
        account_id="acc-1",
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", -1.0, 990.0),
        ],
        transaction_rows=[row, dict(row)],
        cash_event_rows=[],
        start_date=None,
        fx_fee_rate=0.0025,
        include_daily=False,
        top_cost_days=1,
    )

    assert result["costs"]["raw_transaction_rows"] == 2
    assert result["costs"]["deduplicated_transaction_rows"] == 1
    assert result["costs"]["posted_commission_sek"] == pytest.approx(5.0)
    assert "daily" not in result


def test_cost_attribution_reports_missing_commission_as_lower_bound():
    result = build_account_cost_attribution(
        account_id="acc-1",
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", -1.0, 990.0),
        ],
        transaction_rows=[
            {
                "Trade Date": "2026-05-07",
                "Type": "SELL",
                "Amount": "500 SEK",
                "Commission": "None",
                "ISIN": "SE0000000001",
            }
        ],
        cash_event_rows=[],
        start_date=None,
        fx_fee_rate=0.0025,
        include_daily=False,
        top_cost_days=0,
    )

    assert result["status"] == "COMPLETE_COMMISSION_LOWER_BOUND_WITH_MODELED_FX"
    assert result["costs"]["missing_commission_rows"] == 1
    assert result["costs"]["missing_commission_notional_sek"] == pytest.approx(500.0)


def test_zero_commission_is_not_reported_as_missing():
    result = build_account_cost_attribution(
        account_id="acc-1",
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", -1.0, 990.0),
        ],
        transaction_rows=[
            {
                "Trade Date": "2026-05-07",
                "Type": "SELL",
                "Amount": "500 SEK",
                "Commission": 0,
                "ISIN": "SE0000000001",
            }
        ],
        cash_event_rows=[],
        start_date=None,
        fx_fee_rate=0.0025,
        include_daily=False,
        top_cost_days=0,
    )

    assert result["costs"]["missing_commission_rows"] == 0


def test_cash_event_summary_separates_external_flows():
    summary = summarize_cash_events(
        [
            {"Type": "DEPOSIT", "Amount": "100 SEK"},
            {"Type": "WITHDRAW", "Amount": "-40 SEK"},
            {"Type": "DIVIDEND", "Amount": "5 SEK"},
        ]
    )

    assert summary["net_external_flow_sek"] == pytest.approx(60.0)
    assert summary["amounts_sek"]["DIVIDEND"] == pytest.approx(5.0)


def test_cost_attribution_rejects_invalid_inputs():
    with pytest.raises(ValueError, match="fx_fee_rate"):
        build_account_cost_attribution(
            account_id="acc-1",
            performance_points=[point("2026-05-06", 0.0, 1000.0), point("2026-05-07", 1.0, 1010.0)],
            transaction_rows=[],
            cash_event_rows=[],
            start_date=None,
            fx_fee_rate=0.5,
            include_daily=False,
            top_cost_days=1,
        )


def test_frozen_holdings_reconstructs_start_volume_and_cash_flow_adjusted_path():
    result = build_frozen_holdings_attribution(
        account_id="acc-1",
        start_date=date(2026, 5, 6),
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", 1.0, 1050.0),
            point("2026-05-08", 2.0, 1100.0),
        ],
        portfolio_rows=[{"orderbook_id": "1", "stock": "Example", "volume": 10}],
        transaction_rows=[
            {"Trade Date": "2026-05-07", "Type": "BUY", "Volume": 2, "Order Book ID": "1"},
            {"Trade Date": "2026-05-07", "Type": "SELL", "Volume": 1, "Order Book ID": "1"},
        ],
        cash_event_rows=[
            {"Trade Date": "2026-05-07", "Type": "DEPOSIT", "Amount": "50 SEK"},
            {"Trade Date": "2026-05-08", "Type": "DIVIDEND", "Amount": "5 SEK"},
        ],
        chart_points_by_orderbook={
            "1": [
                {"date": "2026-05-06", "close": 100},
                {"date": "2026-05-07", "close": 110},
                {"date": "2026-05-08", "close": 120},
            ]
        },
        include_daily=True,
        portfolio_as_of=date(2026, 5, 8),
        transaction_history_through=date(2026, 5, 8),
        price_currency_by_orderbook={"1": "SEK"},
    )

    assert result["status"] == "COMPLETE"
    assert result["reconstruction"]["reconstructed_start_instrument_count"] == 1
    assert result["reconstruction"]["start_holdings_value_sek"] == pytest.approx(900.0)
    assert result["reconstruction"]["start_cash_residual_sek"] == pytest.approx(100.0)
    assert result["daily"][0]["external_flow_sek"] == pytest.approx(50.0)
    assert result["daily"][1]["dividends_sek"] == pytest.approx(5.0)
    assert result["returns"]["frozen_starting_holdings_percent"] == pytest.approx(18.08333333)


def test_frozen_holdings_fails_closed_on_unknown_cash_event_and_missing_chart():
    result = build_frozen_holdings_attribution(
        account_id="acc-1",
        start_date=date(2026, 5, 6),
        performance_points=[point("2026-05-06", 0.0, 1000.0), point("2026-05-07", 1.0, 1010.0)],
        portfolio_rows=[{"orderbook_id": "1", "stock": "Example", "volume": 10}],
        transaction_rows=[],
        cash_event_rows=[{"Trade Date": "2026-05-07", "Type": "UNKNOWN", "Amount": "10 SEK"}],
        chart_points_by_orderbook={},
        include_daily=False,
        portfolio_as_of=date(2026, 5, 7),
        transaction_history_through=date(2026, 5, 7),
        price_currency_by_orderbook={"1": "SEK"},
    )

    assert result["status"] == "BLOCKED_INCOMPLETE_HISTORY"
    assert {item["issue"] for item in result["issues"]} == {"missing_chart_history", "Unsupported non-zero cash event type: UNKNOWN"}
    assert result["returns"]["frozen_starting_holdings_percent"] is None
    assert result["reconstruction"]["start_cash_residual_sek"] is None


def frozen_inputs():
    return {
        "account_id": "fixture-account",
        "start_date": date(2026, 5, 6),
        "performance_points": [point("2026-05-06", 0, 1000), point("2026-05-08", 10, 1100)],
        "portfolio_rows": [{"orderbook_id": "1", "volume": 10}],
        "transaction_rows": [],
        "cash_event_rows": [],
        "chart_points_by_orderbook": {"1": [{"date": "2026-05-06", "close": 100}, {"date": "2026-05-08", "close": 110}]},
        "include_daily": True,
        "portfolio_as_of": date(2026, 5, 8),
        "transaction_history_through": date(2026, 5, 8),
        "price_currency_by_orderbook": {"1": "SEK"},
    }


def test_frozen_holdings_converts_native_prices_with_dated_fx():
    inputs = frozen_inputs()
    inputs["portfolio_rows"][0]["volume"] = 100
    inputs["performance_points"] = [point("2026-05-06", 0, 100000), point("2026-05-08", 9, 109000)]
    inputs["price_currency_by_orderbook"] = {"1": "USD"}
    inputs["fx_history_by_currency"] = {"USD": [{"date": "2026-05-06", "close": 9}, {"date": "2026-05-08", "close": 9}]}
    result = build_frozen_holdings_attribution(**inputs)
    assert result["status"] == "COMPLETE"
    assert result["reconstruction"]["start_cash_residual_sek"] == pytest.approx(10000)
    assert result["returns"]["frozen_starting_holdings_percent"] == pytest.approx(9)
    inputs["fx_history_by_currency"]["USD"][1]["close"] = 10
    result = build_frozen_holdings_attribution(**inputs)
    assert result["returns"]["frozen_starting_holdings_percent"] == pytest.approx(20)


def test_frozen_inventory_bridges_trades_after_performance_end():
    inputs = frozen_inputs()
    inputs["portfolio_rows"][0]["volume"] = 7
    inputs["portfolio_as_of"] = inputs["transaction_history_through"] = date(2026, 5, 9)
    inputs["transaction_rows"] = [{"Trade Date": "2026-05-09", "Type": "SELL", "Volume": 3, "Order Book ID": "1"}]
    result = build_frozen_holdings_attribution(**inputs)
    assert result["status"] == "COMPLETE"
    assert result["reconstruction"]["start_holdings_value_sek"] == pytest.approx(1000)
    assert result["returns"]["frozen_starting_holdings_percent"] == pytest.approx(10)


@pytest.mark.parametrize("change,issue", [
    ({"portfolio_as_of": None}, "missing_or_invalid_inventory_as_of"),
    ({"transaction_history_through": date(2026, 5, 7)}, "inventory_history_horizon_not_verified"),
    ({"price_currency_by_orderbook": {}}, "missing_price_currency"),
    ({"price_currency_by_orderbook": {"1": "USD"}}, "missing_historical_fx"),
    ({"fx_history_by_currency": {"USD": [{"date": "2026-05-06", "close": float("inf")}]}, "price_currency_by_orderbook": {"1": "USD"}}, "invalid_historical_fx"),
])
def test_frozen_missing_contract_suppresses_all_benchmark_values(change, issue):
    inputs = frozen_inputs()
    inputs.update(change)
    result = build_frozen_holdings_attribution(**inputs)
    assert result["status"] == "BLOCKED_INCOMPLETE_HISTORY"
    assert issue in {item["issue"] for item in result["issues"]}
    assert result["returns"]["frozen_starting_holdings_percent"] is None
    assert result["returns"]["frozen_minus_actual_percentage_points"] is None
    assert result["reconstruction"]["start_holdings_value_sek"] is None
    assert result["daily"] == []


@pytest.mark.parametrize("bad_point", [
    {"date": "2026-05-06", "close": float("nan")},
    {"date": "2026-05-06", "close": 0},
    {"date": "2026-05-06", "close": 100, "high": 90},
    {"date": "2026-05-06", "close": 100, "low": 110},
    {"date": "not-a-date", "close": 100},
    {"date": "2026-05-06"},
])
def test_frozen_invalid_chart_is_not_certified(bad_point):
    inputs = frozen_inputs()
    inputs["chart_points_by_orderbook"]["1"][0] = bad_point
    result = build_frozen_holdings_attribution(**inputs)
    assert "invalid_chart_history" in {item["issue"] for item in result["issues"]}
    assert result["returns"]["frozen_starting_holdings_percent"] is None


def test_frozen_cash_events_between_performance_points_are_not_lost():
    inputs = frozen_inputs()
    inputs["cash_event_rows"] = [{"Trade Date": "2026-05-07", "Type": "DEPOSIT", "Amount": "50 SEK"}]
    result = build_frozen_holdings_attribution(**inputs)
    assert result["daily"][0]["external_flow_sek"] == 50
    assert result["returns"]["frozen_starting_holdings_percent"] == pytest.approx(10)


def test_frozen_unsupported_corporate_event_after_window_blocks_inventory():
    inputs = frozen_inputs()
    inputs["portfolio_as_of"] = inputs["transaction_history_through"] = date(2026, 5, 9)
    inputs["cash_event_rows"] = [{"Trade Date": "2026-05-09", "Type": "UNKNOWN", "Volume": 2, "Amount": "0 SEK"}]
    result = build_frozen_holdings_attribution(**inputs)
    assert "unsupported_inventory_event" in {item["issue"] for item in result["issues"]}
    assert result["daily"] == []


def test_frozen_account_value_requires_sek_units():
    inputs = frozen_inputs()
    inputs["performance_points"][1]["account_value"]["unit"] = "USD"
    result = build_frozen_holdings_attribution(**inputs)
    assert "account_value_currency_not_verified_sek" in {item["issue"] for item in result["issues"]}
    assert result["returns"]["frozen_starting_holdings_percent"] is None
