"""Synthetic, offline native captures and content-bound comparison."""

from collections import Counter
from datetime import datetime, timezone
from itertools import permutations

import pytest

from avanza_mcp.mcp.server import mcp_tools_catalog
from avanza_mcp.review_contract import digest
from avanza_mcp.review_delta import packet_evidence, verify_capture
from tests.test_position_strategy_audit import ACCOUNT, audit, kernel, prepared, stop
from tests.test_mcp_review import review


NOW = datetime(2026, 3, 10, 20, 30, tzinfo=timezone.utc)
START = "2026-03-05"


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def trade(txid, side, at="2026-03-05T21:00:00Z", book="1001", volume=1):
    return {"transactionId": txid, "account": {"id": ACCOUNT}, "orderbook": {"id": book}, "type": side,
            "tradeDate": at, "volume": {"value": volume}, "status": "BOOKED",
            "priceInTradedCurrency": {"value": 100, "unit": "USD"}}


def make_review(kernel, monkeypatch, books=("1001", "1002")):
    for module in ("bridge", "portfolio_review", "sessions", "snapshots"):
        monkeypatch.setattr("avanza_mcp.core." + module + ".datetime", Clock)
    broker, ctx = prepared(kernel, books=books)
    broker.orders["fundOrders"] = []
    broker.overview = {"accounts": [{"id": ACCOUNT, "buyingPower": {"value": 1000, "unit": "SEK"}}]}
    broker.tx = {"transactions": [], "transactionsAfterFiltering": 0, "transactionsFilter": {
        "dateRange": {"from": START, "to": "2026-03-10"}, "accountIds": None, "isin": None,
        "transactionTypes": ["BUY", "SELL"], "includeClosedAccounts": False, "includeCancelled": False,
    }}
    broker.get_overview = lambda: broker._read("overview", broker.overview)
    broker.get_transactions_details = lambda **kwargs: broker._read("transactions", broker.tx)
    scope = {"tenant_session_id": ctx.session_id, "account_id": ACCOUNT, "transactions_from": START}
    return broker, ctx, scope


def capture(kernel, scope, **options):
    return kernel.execute_mcp_tool("avanza_portfolio_review", {**scope, **options})


def test_consolidated_startup_and_explicit_review_catalog(kernel, monkeypatch):
    broker, ctx, scope = make_review(kernel, monkeypatch)
    args = {k: v for k, v in scope.items() if k != "transactions_from"}
    before = kernel.execute_mcp_tool("avanza_status", args)
    compact = kernel.execute_mcp_tool("avanza_status", {**args, "review_startup": True})
    assert compact["sessions"][0]["session_id"] == ctx.session_id and compact["sessions"][0]["auth_valid"]
    assert compact["authorization_state"] == before["live_authorization"]["authorization_state"] == "NONE"
    assert compact["contract_features"] == before["contract_features"]
    assert compact["paper_trading_enabled"] is True and not compact["read_write"]
    assert "paper_session_file" not in compact and not broker.calls
    profile = {row["name"]: row for row in mcp_tools_catalog(review_only=True)}
    assert set(compact["available_tools"]) <= profile.keys()
    for name in ("avanza_validate_review_packet", "avanza_portfolio_review", "avanza_review_price_path"):
        assert set(scope) <= set(profile[name]["inputSchema"]["required"])
        assert profile[name]["annotations"]["readOnlyHint"]


def test_full_capture_preserves_all_audit_facts_and_reads_once(kernel, monkeypatch):
    broker, ctx, scope = make_review(kernel, monkeypatch)
    baseline = audit(kernel, context=ctx)
    broker.calls.clear()
    current = capture(kernel, scope)
    assert broker.calls == Counter(dict.fromkeys(("portfolio", "stoplosses", "open_orders", "overview", "transactions"), 1))
    assert current["audit_complete"] == baseline["complete"] is True
    assert current["blockers"] == [] and current["book_count"] == current["returned_count"] == 2
    assert not current["snapshot_atomic"] and not current["trade_authority"] and not current["governance_review_eligible"]
    for row, original in zip(current["rows"], baseline["position_strategy"]["positions"], strict=True):
        assert row["orderbook_id"] == original["orderbook_id"] and row["holding"] == original["holding"]
        assert row["protected_antal"] == original["broker_sell_protection"]["protected_antal"]
        assert row["strategy_status"] == original["position_strategy_status"]
        assert row["protection_status"] == original["position_protection_status"]
        assert row["orders"][0]["remaining"] == original["open_buy_volume"]
        assert {s["stop_loss_id"] for s in row["stops"] if s["side"] == "SELL"} == {
            s["stop_loss_id"] for s in original["active_sell_rows"]}
        assert row["held_after_all_sells"] in ("0", "0.0") and not row["blockers"]
    assert verify_capture(current, as_of=NOW, max_age_seconds=60) == []
    broker.stops.reverse()
    broker.orders["orders"].reverse()
    broker.portfolio["withOrderbook"].reverse()
    repeat = capture(kernel, scope, view="changes", previous_fingerprint=current["evidence_fingerprint"])
    assert repeat["evidence_fingerprint"] == current["evidence_fingerprint"]
    assert repeat["changes"]["unchanged_count"] == 2 and repeat["rows"] == []
    assert all(v == 2 for v in broker.calls.values())
    with pytest.raises(ValueError, match="complete"):
        verify_capture(repeat, as_of=NOW, max_age_seconds=60)


def test_delta_is_local_except_for_shared_constraints_and_lost_receipts(kernel, monkeypatch):
    broker, ctx, scope = make_review(kernel, monkeypatch)
    baseline = capture(kernel, scope)
    previous = baseline["evidence_fingerprint"]
    broker.orders["orders"][0]["price"] += 1
    changed = capture(kernel, scope, view="changes", previous_fingerprint=previous)
    assert changed["changes"]["reasons"] == {"1001": ["EVIDENCE_CHANGED"]}
    assert [r["orderbook_id"] for r in changed["rows"]] == ["1001"]
    broker.overview["accounts"][0]["buyingPower"]["value"] += 1
    account = capture(kernel, scope, view="changes", previous_fingerprint=previous)
    assert all("ACCOUNT_CHANGED" in reasons for reasons in account["changes"]["reasons"].values())
    assert account["returned_count"] == 2
    ctx.account_snapshots.clear()
    unknown = capture(kernel, scope, view="changes", previous_fingerprint=previous)
    assert unknown["view"] == "full" and not unknown["changes"]["baseline_found"] and len(unknown["rows"]) == 2


def test_no_duplicate_reanalysis_from_reordered_error_and_unregistered_rows(kernel, monkeypatch):
    broker, ctx, scope = make_review(kernel, monkeypatch, ("1001",))
    broker.stops += [stop(suffix="x", status="ERROR"), stop(suffix="z", status="ERROR"),
                     stop(suffix="y"), stop(suffix="w")]
    first = review(kernel, ctx, orderbook_id="1001")
    prior = capture(kernel, scope)
    for ordering in permutations(broker.stops[2:]):
        broker.stops[2:] = ordering
        current = review(kernel, ctx, orderbook_id="1001", previous_fingerprint=first["evidence_fingerprint"])
        assert current["unchanged"] and current["review_required"] and current["stop_errors"] == first["stop_errors"]
    unchanged = capture(kernel, scope, view="changes", previous_fingerprint=prior["evidence_fingerprint"])
    assert unchanged["changes"]["reasons"] == {"1001": ["REVIEW_REQUIRED"]}
    assert {"STOP_FAILED", "STOP_METADATA_MISSING", "SELL_EXPOSURE_BREACH"} <= set(unchanged["rows"][0]["blockers"])


def test_reconciliation_preserves_flat_sales_and_unknown_or_partial_orders(kernel, monkeypatch):
    broker, _, scope = make_review(kernel, monkeypatch)
    broker.tx.update(transactions=[trade("s", "SELL", book="1003"), trade("b", "BUY", book="1004")],
                     transactionsAfterFiltering=2)
    broker.orders["orders"][0].update(status="PARTIALLY_FILLED", filledVolume=2)
    broker.orders["orders"][1].update(status="FAILED")
    del broker.orders["fundOrders"]
    result = capture(kernel, scope)
    assert result["fund_orders"] is None and "FUND_ORDERS_UNAVAILABLE" in result["blockers"]
    partial, failed, sale, buy = result["rows"]
    assert partial["orders"][0]["remaining"] == 1 and partial["orders"][0]["filled"] == 2
    assert failed["orders"][0]["remaining"] is None and "ORDER_FAILED" in failed["blockers"]
    assert sale["holding"] == 0 and sale["trades"][0]["transaction_id"] == "s"
    assert buy["trades"][0]["side"] == "BUY"
    assert not result["audit_complete"]


def test_capture_never_hides_invalid_sources_or_wrong_accounts(kernel, monkeypatch):
    broker, ctx, scope = make_review(kernel, monkeypatch)
    for bad in ({"tenant_session_id": ""}, {"account_id": "foreign"}, {"refresh": False},
                {"previous_fingerprint": "wrong"}, {"orderbook_id": "1001"}, {"view": "typo"}):
        with pytest.raises(ValueError):
            capture(kernel, scope, **bad)
    assert not broker.calls
    broker.tx["hasMore"] = True
    with pytest.raises(ValueError, match="truncated"):
        capture(kernel, scope)
    broker.tx["hasMore"] = False
    broker.portfolio["withOrderbook"][0]["accountId"] = "foreign"
    with pytest.raises(ValueError, match="account"):
        capture(kernel, scope)
    broker.portfolio["withOrderbook"][0].pop("accountId")
    broker.stops[0]["accountId"] = "foreign"
    with pytest.raises(ValueError, match="account"):
        capture(kernel, scope)
    assert ctx.account_snapshots[ACCOUNT].stoploss_refreshed_at is None


def test_exact_packet_receipt_requires_independent_fresh_identity(kernel, monkeypatch):
    broker, _, scope = make_review(kernel, monkeypatch, ("1001",))
    initial = capture(kernel, scope)
    evidence = packet_evidence(initial, "c" * 64, blockers=[])
    packet = {"schema_version": 1, "packet_id": "draft", "revision": 1,
              "tenant_session_id": scope["tenant_session_id"], "account_id": ACCOUNT,
              "evidence_fingerprint": evidence["evidence_fingerprint"], "evidence_as_of": initial["captured_at"],
              "valid_until": "2026-03-10T20:45:00Z", "analyst_model": "google-vertex/gemini-4-neon:high",
              "source_ids": ["capture"], "constraints": ["Review only"], "preconditions": ["Current receipt"],
              "unresolved_risks": [], "decisions": [{"orderbook_id": "1001", "disposition": "NO_ACTION_DECISION",
              "reason": "Fixture", "next_gate": "Next session", "actions": []}]}
    args = {**scope, "packet": packet, "receipt_sha256": initial["receipt_sha256"], "dependency_fingerprint": "c" * 64}
    tool = "avanza_validate_review_packet"
    result = kernel.execute_mcp_tool(tool, args)
    assert result["ready_for_review"] and not result["review_accepted"] and result["packet_digest"] == digest(packet)
    assert not result["trade_authority"] and broker.calls["open_orders"] == 2
    broker.stops[0]["trigger"]["value"] += 1
    with pytest.raises(ValueError, match="receipt"):
        kernel.execute_mcp_tool(tool, args)
    assert broker.calls["portfolio"] == 3
    assert not kernel.live_trading_allowed_for_session


def test_native_daily_path_requires_sale_and_provider_provenance(kernel, monkeypatch):
    broker, _, scope = make_review(kernel, monkeypatch, ("1001",))
    broker.tx.update(transactions=[trade("sold", "SELL")], transactionsAfterFiltering=1)
    metadata = {"session": "REGULAR", "currency": "USD", "timestampBasis": "UTC_DATE",
                "adjustment": "UNADJUSTED", "complete": True, "resolution": "DAY"}
    broker.get_chart_data = lambda *_: {
        "from": START, "to": "2026-03-10", "metadata": metadata,
        "ohlc": [{"timestamp": f"2026-03-{day}T00:00:00Z", "open": 100, "high": 110, "low": low, "close": 98}
                 for day, low in (("06", 97), ("09", 90), ("10", 95))],
    }
    args = {**scope, "orderbook_id": "1001", "sale_id": "sold", "market": "NYSE", "through": "2026-03-10T20:00Z",
            "stages": [{"stage_id": "recorded", "threshold_drop_percent": "10"}]}
    tool = "avanza_review_price_path"
    result = kernel.execute_mcp_tool(tool, args)
    assert result["first_8pct_review_alarm"]["crossed"] and not result["first_8pct_review_alarm"]["creates_order_stage"]
    assert result["stages"][0]["first_crossing"]["date"] == "2026-03-09"
    assert result["blockers"] == ["CROSSING_COVERAGE_UNKNOWN"] and not result["trade_authority"]
    broker.tx["transactions"].append(trade("later", "BUY", "2026-03-06T16:00:00Z"))
    broker.tx["transactionsAfterFiltering"] = 2
    stage = {**args["stages"][0], "allocation_id": "recorded-link", "fill_id": "later", "allocated_quantity": "1"}
    matched = kernel.execute_mcp_tool(tool, {**args, "stages": [stage]})
    assert matched["stages"][0]["coverage"] == "FILLED_BEFORE_WINDOW"
    with pytest.raises(ValueError, match="insufficiently"):
        kernel.execute_mcp_tool(tool, {**args, "stages": [{**stage, "allocated_quantity": "2"}]})
    metadata["currency"] = "SEK"
    assert "CHART_CURRENCY_UNVERIFIED" in kernel.execute_mcp_tool(tool, args)["blockers"]
    with pytest.raises(ValueError, match="booked sale"):
        kernel.execute_mcp_tool(tool, {**args, "orderbook_id": "9999"})
    with pytest.raises(ValueError, match="Unsupported"):
        kernel.execute_mcp_tool(tool, {**args, "sale_price": "1"})
