from datetime import date

import pytest

from avanza_mcp.performance_attribution import (
    build_account_cost_attribution,
    native_cost_collection,
)
from avanza_mcp.frozen_holdings_attribution import build_frozen_holdings_attribution


def point(day: str, relative: float, value: float) -> dict:
    return {
        "date": day,
        "timestamp": 0,
        "development_relative": {"value": relative, "unit": "%"},
        "account_value": {"value": value, "unit": "SEK"},
    }


def booking(identifier="trade-1", *, day="2026-05-07", kind="SELL", amount=500, commission=5,
            currency="SEK", isin="SE0000000001", **fields):
    return {
        "id": identifier, "account": {"id": "acc-1"}, "tradeDate": day, "type": kind,
        "amount": {"value": amount, "unit": currency},
        "commission": None if commission is None else {"value": commission, "unit": "SEK"},
        "isin": isin, "intraday": False, "cancelled": False, **fields,
    }


def cost_report(trades=(), cash=(), points=None):
    return build_account_cost_attribution(
        account_id="acc-1", performance_points=points or [
            point("2026-05-06", 0.0, 1000.0), point("2026-05-07", -1.0, 990.0),
        ],
        transaction_rows=list(trades), cash_event_rows=list(cash), start_date=None,
        fx_fee_rate=0.0025, include_daily=True, top_cost_days=5,
    )


def test_cost_attribution_reproduces_actual_path_and_adds_back_costs():
    result = build_account_cost_attribution(
        account_id="acc-1",
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", -1.0, 990.0),
            point("2026-05-08", -2.0, 980.0),
        ],
        transaction_rows=[
            booking(day="2026-05-07T10:00:00", kind="BUY", amount=-1000, commission=10, isin="US0000000001")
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
    later_trade = booking("later-sell", day="2026-02-01", isin="US0000000001")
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
            booking("first-buy", day="2026-01-31", kind="BUY", amount=-1000, commission=20, isin="US0000000002"),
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
        transaction_rows=[booking(day="2026-01-31", kind="BUY", amount=-1000, commission=20, isin="US0000000002")],
        **arguments,
    )

    assert result["costs"]["turnover_sek"] == pytest.approx(1000.0)
    assert result["costs"]["posted_commission_sek"] == pytest.approx(20.0)
    assert result["costs"]["modeled_fx_sek"] == pytest.approx(2.5)
    assert result["monthly"][0]["commission_sek"] == pytest.approx(20.0)
    assert sum(row["commission_sek"] for row in result["top_cost_days"]) == pytest.approx(20.0)
    assert result["daily"] == comparison["daily"]
    assert result["returns"] == comparison["returns"]


def test_cost_attribution_deduplicates_only_the_same_native_transaction():
    row = booking()
    result = build_account_cost_attribution(
        account_id="acc-1",
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", -1.0, 990.0),
        ],
        transaction_rows=[row, dict(row), dict(row, id="trade-2")],
        cash_event_rows=[],
        start_date=None,
        fx_fee_rate=0.0025,
        include_daily=False,
        top_cost_days=1,
    )

    assert result["costs"]["raw_transaction_rows"] == 3
    assert result["costs"]["deduplicated_transaction_rows"] == 2
    assert result["costs"]["posted_commission_sek"] == pytest.approx(10.0)
    assert result["costs"]["turnover_sek"] == pytest.approx(1000.0)
    assert "daily" not in result


def test_cost_attribution_reports_missing_commission_as_lower_bound():
    result = build_account_cost_attribution(
        account_id="acc-1",
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", -1.0, 990.0),
        ],
        transaction_rows=[
            booking(commission=None)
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
    assert result["costs"]["total_commission_sek"] is None


def test_zero_commission_is_not_reported_as_missing():
    result = build_account_cost_attribution(
        account_id="acc-1",
        performance_points=[
            point("2026-05-06", 0.0, 1000.0),
            point("2026-05-07", -1.0, 990.0),
        ],
        transaction_rows=[
            booking(commission=0)
        ],
        cash_event_rows=[],
        start_date=None,
        fx_fee_rate=0.0025,
        include_daily=False,
        top_cost_days=0,
    )

    assert result["costs"]["missing_commission_rows"] == 0
    assert result["costs"]["total_commission_sek"] == 0


def test_cash_event_summary_separates_external_flows():
    summary = cost_report(cash=[
        booking("deposit", kind="DEPOSIT", amount=100),
        booking("withdrawal", kind="WITHDRAW", amount=-40),
        booking("dividend", kind="DIVIDEND", amount=5),
    ])["cash_events"]

    assert summary["net_external_flow_sek"] == pytest.approx(60.0)
    assert summary["amounts_sek"]["DIVIDEND"] == pytest.approx(5.0)


@pytest.mark.parametrize(("changes", "message"), [
    ({"id": None}, "transaction ID"),
    ({"id": "one", "transactionId": "two"}, "transaction ID"),
    ({"account": {"name": "acc-1"}}, "account ID"),
    ({"accountId": "another-account"}, "account ID"),
    ({"cancelled": True}, "Cancelled"),
    ({"cancelDate": "2026-05-07"}, "Cancelled"),
    ({"status": "CANCELLED"}, "cancelled"),
    ({"amount": {"value": False, "unit": "SEK"}}, "value"),
    ({"tradeDate": "not-a-date"}, "isoformat"),
])
def test_cost_rejects_ambiguous_evidence(changes, message):
    with pytest.raises(ValueError, match=message):
        cost_report([dict(booking(), **changes)])


@pytest.mark.parametrize("outside", ["2026-05-05", "2026-05-08"])
def test_cost_window_excludes_lookback_rows_but_keeps_both_endpoints(outside):
    trades = [booking("first", day="2026-05-06"), booking("last", currency="USD")]
    cash = [booking("deposit", day="2026-05-06", kind="DEPOSIT"), booking("dividend", kind="DIVIDEND")]
    result = cost_report(
        [*trades, booking("outside-trade", day=outside, commission=99)],
        [*cash, booking("outside-cash", day=outside, kind="WITHDRAW", currency="USD")],
    )
    assert result == cost_report(trades, cash)
    assert result["costs"]["raw_transaction_rows"] == result["cash_events"]["raw_rows"] == 2
    assert result["costs"]["total_turnover_sek"] is None
    assert result["cash_events"]["net_external_flow_sek"] == 500


def test_cost_window_rejects_malformed_in_window_cash():
    with pytest.raises(ValueError, match="Invalid native amount"):
        cost_report(cash=[booking(kind="DEPOSIT", amount=False)])


@pytest.mark.parametrize("as_cash", [False, True])
def test_conflicting_native_identity_aborts_the_report(as_cash):
    row = booking()
    with pytest.raises(ValueError, match="Conflicting"):
        if as_cash:
            cost_report([row], cash=[dict(row, type="WITHDRAW")])
        else:
            cost_report([row, dict(row, amount={"value": 500, "unit": "EUR"})])


def test_later_intraday_chart_points_do_not_recharge_bookings():
    points = [point("2026-05-06", 0, 1000), point("2026-05-07", 10, 1100),
              point("2026-05-07", -1, 990), point("2026-05-07", 0, 1000)]
    result = cost_report([booking(isin="US0000000001")], points=points)
    assert [row["commission_sek"] for row in result["daily"]] == [5]
    assert result["monthly"][0]["performance_days"] == 1
    assert result["costs"]["turnover_sek"] == 500
    assert result["costs"]["posted_commission_sek"] == result["monthly"][0]["commission_sek"] == 5
    assert result["costs"]["modeled_fx_sek"] == result["monthly"][0]["modeled_fx_sek"] == 1.25
    assert result["returns"]["zero_commission_plus_modeled_fx_percent"] == pytest.approx(0.625)


def test_native_foreign_and_provisional_amounts_do_not_enter_sek_model():
    rows = [
        booking("usd", currency="USD", amount=20, isin="US0000000001", currencyRate={"value": 10, "unit": "SEK"}),
        booking("intra-day-1", currency="EUR", amount=7, commission=None, intraday=True,
                isin="DE0000000001", currencyRate={"value": 11, "unit": "SEK/EUR"}),
        booking("sek", amount=200, isin="US0000000001"),
        booking("unit-missing", currency="", amount=12, commission=None),
    ]
    rows[0]["commission"] = {"value": 2, "unit": "USD"}
    result = cost_report(rows)
    costs = result["costs"]
    assert result["status"] == "PARTIAL_UNVERIFIED_SEK_TURNOVER"
    assert costs["turnover_sek"] == 200 and costs["modeled_fx_sek"] == pytest.approx(0.5)
    assert costs["posted_commission_sek"] == 5
    assert costs["missing_commission_rows"] == 2 and costs["unresolved_commission_rows"] == 3
    assert costs["unresolved_turnover_rows"] == 3 and costs["provisional_rows"] == 1
    assert costs["unresolved_turnover_by_native_currency"] == {"USD": 20, "EUR": 7}
    assert costs["total_turnover_sek"] is None and costs["total_commission_sek"] is None
    assert costs["missing_commission_notional_sek"] is None
    assert result["returns"]["cost_addbacks_complete_for_model"] is False


@pytest.mark.parametrize(("direction", "quote"), [("SEK/USD", 10), ("USD/SEK", 0.1)])
def test_verified_booking_rate_converts_once_before_fx_model(direction, quote):
    result = cost_report([booking(currency="USD", amount=20, isin="US0000000001",
                                  currencyRate={"unit": direction, "value": quote})])
    assert result["costs"]["turnover_sek"] == pytest.approx(200)
    assert result["costs"]["modeled_fx_sek"] == pytest.approx(0.5)
    assert result["costs"]["posted_commission_sek"] == 5


def test_missing_isin_does_not_certify_zero_fx_exposure():
    result = cost_report([booking(isin="")])
    assert result["costs"]["total_turnover_sek"] == 500
    assert result["costs"]["missing_fx_classification_rows"] == 1
    assert result["returns"]["cost_addbacks_complete_for_model"] is False


def test_foreign_cash_and_foreign_accounts_do_not_become_sek_flows():
    row = booking("cash", kind="DEPOSIT", amount=12, currency="USD")
    other = dict(row, account={"id": "other"}, amount={"value": 1000, "unit": "SEK"})
    summary = cost_report(cash=[other, row, dict(row), dict(row, id="cash2")])["cash_events"]
    assert summary["counts"] == {"DEPOSIT": 2}
    assert summary["net_external_flow_sek"] is None
    assert summary["amounts_sek"] == {"DEPOSIT": None}
    assert summary["unresolved_amount_rows"] == {"DEPOSIT": 2}


@pytest.mark.parametrize("payload", [
    {}, {"items": None}, {"items": [], "transactions": []}, {"items": [], "error": "unavailable"},
    {"items": [None]}, {"items": [], "hasMore": True}, {"items": [], "transactionsAfterFiltering": 1},
    {"items": [booking(), booking()]}, {"items": [], "complete": False},
    {"items": [], "transactionsFilter": {"accountIds": ["other"], "transactionTypes": ["BUY", "SELL"],
                                         "dateRange": {"from": "2026-05-06", "to": "2026-05-07"}}},
])
def test_cost_history_rejects_unknown_partial_or_capped_collections(payload):
    with pytest.raises(ValueError):
        native_cost_collection(payload, limit=2, account_id="acc-1", types=["BUY", "SELL"],
                               start=date(2026, 5, 6), end=date(2026, 5, 7))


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
