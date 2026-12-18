"""Synthetic review projections must never replace a fresh account checkpoint."""

from collections import Counter
import json

import pytest

from tests.test_position_strategy_audit import (
    ACCOUNT, SOURCES, SyntheticBroker, attach, audit, kernel, position, prepared, stop,
)


def review(app, context, **options):
    return app.execute_mcp_tool("avanza_review_evidence", {
        "tenant_session_id": context.session_id, "account_id": ACCOUNT, **options,
    })


def test_fingerprint_rechecks_broker_and_never_promotes_a_projection(kernel):
    broker, ctx = prepared(kernel, books=("1001", "1002"))
    full = audit(kernel, context=ctx, compact=True)
    index = review(kernel, ctx)
    selected = review(kernel, ctx, orderbook_id=1001)
    digest = selected["evidence_fingerprint"]
    repeated = review(kernel, ctx, orderbook_ids=["1001"], previous_fingerprint=digest)
    assert index["view"] == "ACCOUNT_EXCEPTIONS" and "positions" not in index
    assert index["position_count"] == 2 and index["issues"] == {}
    assert len(json.dumps(index)) < len(json.dumps(full)) / 2
    assert selected["view"] == "INSTRUMENTS" and selected["position_count"] == 1
    row, = selected["positions"]
    assert row["orderbook_id"] == "1001" and row["holding"] == 10
    assert row["active_sell_volume"] == 10 and row["open_buy_volume"] == 3
    assert row["strategy_target_coverage_status"] == "MATCHED"
    assert row["campaign_status"] == "CURRENT"
    assert row["campaign_compliance"] == full["position_strategy"]["positions"][0].get("campaign_compliance")
    assert repeated["view"] == "UNCHANGED" and repeated["unchanged"]
    assert "positions" not in repeated and repeated["returned_position_count"] == 0
    assert index["evidence_fingerprint"] != digest
    for result in (index, selected, repeated):
        assert result["scoped_complete"] and not result["review_required"]
        assert result["account_audit_complete"] is None and not result["governance_review_eligible"]
        assert not result["trade_authority"] and not result["broker_mutation"]
        assert result["refresh_requested"] and not result["snapshot_atomic"]
        assert all(s["as_of"] and not s["from_cache"] for s in result["sources"].values())
    assert broker.calls == Counter({source: 4 for source in SOURCES})
    broker.failures["open_orders"] = RuntimeError("synthetic outage")
    with pytest.raises(RuntimeError, match="synthetic outage"):
        review(kernel, ctx, orderbook_id=1001, previous_fingerprint=digest)


@pytest.mark.parametrize("change", ["stop", "order", "holding", "plan"])
def test_fingerprint_binds_terms_and_plan_not_only_share_totals(kernel, change):
    broker, ctx = prepared(kernel)
    before = review(kernel, ctx, orderbook_id="1001")
    if change == "stop":
        broker.stops[0]["trigger"]["value"] += 1
    elif change == "order":
        broker.orders["orders"][0]["price"] += 1
    elif change == "holding":
        broker.portfolio["withOrderbook"][0]["volume"]["value"] = 9
    else:
        registry = kernel.position_strategy_registry
        registry._data["accounts"][ACCOUNT]["positions"]["1001"]["gate"] = "Reassess the synthetic event."
        registry._save_locked()
    changed = review(kernel, ctx, orderbook_id="1001", previous_fingerprint=before["evidence_fingerprint"])
    assert not changed["unchanged"] and changed["view"] == "INSTRUMENTS"
    assert changed["evidence_fingerprint"] != before["evidence_fingerprint"]
    if change == "stop":
        assert changed["issues"]["mismatched_stop_loss_ids"] == [broker.stops[0]["id"]]
    if change == "holding":
        assert changed["issues"]["mismatched_orderbook_ids"] == ["1001"]
        assert changed["positions"][0]["holding"] == 9


def test_unchanged_review_still_returns_every_issue_and_scoped_error(kernel):
    broker, ctx = prepared(kernel, books=("1001", "1002"))
    broker.portfolio["withOrderbook"].append(position("1003", day_percent=9))
    broker.stops.extend([stop(book, status="ERROR", suffix="-error") for book in ("1001", "1002")])
    index = review(kernel, ctx)
    assert index["issues"]["missing_orderbook_ids"] == ["1003"]
    assert index["issues"]["event_review_orderbook_ids"] == ["1003"]
    assert len(index["stop_errors"]) == 2 and index["review_required"]
    first = review(kernel, ctx, orderbook_ids=["1001", "9999"])
    same = review(kernel, ctx, orderbook_ids=["9999", "1001"], previous_fingerprint=first["evidence_fingerprint"])
    assert same["unchanged"] and same["review_required"] and not same["scoped_complete"]
    assert same["issues"]["not_found_orderbook_ids"] == ["9999"]
    assert [row["orderbook_id"] for row in same["stop_errors"]] == ["1001"]
    assert [row["orderbook_id"] for row in same["positions"]] == ["1001"]


def test_review_rejects_implicit_ambiguous_stale_or_oversized_scope_before_reads(kernel):
    broker = SyntheticBroker()
    ctx = attach(kernel, broker)
    valid = {"account_id": ACCOUNT, "tenant_session_id": ctx.session_id}
    for args in (
        {}, {"account_id": ACCOUNT}, {"tenant_session_id": ctx.session_id},
        {**valid, "session_id": "different"}, {**valid, "account_id": "wrong"},
        {**valid, "orderbook_ids": []}, {**valid, "orderbook_id": True},
        {**valid, "orderbook_ids": list(range(1, 22))}, {**valid, "refresh": False},
        {**valid, "orderbook_id": "1001", "orderbook_ids": ["1001"]},
        {**valid, "previous_fingerprint": "z" * 64}, {**valid, "previous_fingerprint": None},
    ):
        with pytest.raises(ValueError):
            kernel.execute_mcp_tool("avanza_review_evidence", args)
    ctx.auth_valid = False
    with pytest.raises(RuntimeError, match="expired"):
        review(kernel, ctx)
    assert not broker.calls


def test_review_bindings_distinguish_tenants_and_restore_active_scope(kernel):
    first = attach(kernel, SyntheticBroker(), label="Tenant A")
    second = attach(kernel, SyntheticBroker(), label="Tenant B", activate=False)
    original = review(kernel, first)
    other = review(kernel, second, previous_fingerprint=original["evidence_fingerprint"])
    assert other["tenant_session_id"] == second.session_id and not other["unchanged"]
    assert kernel.active_session_id == first.session_id


def test_live_sections_scope_quotes_and_paper_without_loading_omitted_data(kernel, monkeypatch):
    broker = SyntheticBroker([position("1001"), position("1002"), position("1001", account="foreign")])
    ctx = attach(kernel, broker)
    quotes = []
    def quote(book):
        quotes.append(book)
        return {"last": 101}
    monkeypatch.setattr(kernel, "quote_payload_for_order_book", quote)
    holdings = [
        {"account_id": account, "orderbook_id": book, "name": name, "side": "BUY"}
        for account, book, name in [(ACCOUNT, "1001", "First"), (ACCOUNT, "1002", "Second"), ("other", "1001", "First")]
    ]
    kernel.paper_session = {
        "positions": holdings, "trades": holdings,
        "orders": [{"instrument": p["name"], "kind": "Order", "status": "ACTIVE", "request": {
            "order_book_id": p["orderbook_id"], "account_id": p["account_id"], "order_type": "buy",
        }} for p in holdings],
    }
    args = {"tenant_session_id": ctx.session_id, "account_id": ACCOUNT, "refresh": True}
    paper = ["paper_orders", "paper_positions", "paper_trades"]
    named = kernel.execute_mcp_tool("avanza_live_snapshot", {**args, "sections": paper, "instrument_name": "first"})
    assert not broker.calls and not quotes
    assert named["paper_positions"] == named["paper_trades"] == [holdings[0]]
    assert named["paper_orders"] == [kernel.paper_session["orders"][0]]
    selected = kernel.execute_mcp_tool("avanza_live_snapshot", {
        **args, "sections": ["portfolio", "realtime_quotes", *paper], "orderbook_id": 1002, "side": "BUY",
    })
    assert quotes == ["1002"] and broker.calls == Counter(portfolio=1)
    assert [row["order_book_id"] for row in selected["realtime_quotes"]] == ["1002"]
    assert [row["orderbook_id"] for row in selected["portfolio"]["positions"]] == ["1002"]
    assert selected["paper_positions"] == selected["paper_trades"] == [holdings[1]]
    assert selected["paper_orders"] == [kernel.paper_session["orders"][1]]
    assert set(selected["omitted_sections"]) == {"capabilities", "stoplosses", "open_orders"}
    assert not set(selected["omitted_sections"]) & selected.keys()
    assert not selected["live_trading_allowed_for_account"] and not selected["read_write"]
    with pytest.raises(ValueError, match="does not belong"):
        kernel.execute_mcp_tool("avanza_live_snapshot", {**args, "sections": paper, "account_id": "other"})


@pytest.mark.parametrize("sections", [[], "portfolio", ["typo"], ["portfolio", "portfolio"], [None], None])
def test_invalid_projection_cannot_broaden_reads(kernel, sections):
    broker = SyntheticBroker()
    attach(kernel, broker)
    with pytest.raises(ValueError, match="sections"):
        kernel.execute_mcp_tool("avanza_live_snapshot", {"account_id": ACCOUNT, "sections": sections})
    assert not broker.calls


@pytest.mark.parametrize("tool", ["avanza_transactions", "avanza_instrument_transactions"])
def test_transaction_row_omission_preserves_raw_scope_and_limit_warning(kernel, tool):
    class Broker(SyntheticBroker):
        def get_transactions_details(self, **kwargs):
            return {"transactions": [
                {"account": {"id": account}, "orderbook": {"id": book}, "type": "BUY", "tradeDate": "2026-08-06"}
                for account, book in [(ACCOUNT, "1001"), (ACCOUNT, "1002"), ("other", "1001")]
            ]}
    ctx = attach(kernel, Broker())
    args = {"account_id": ACCOUNT, "tenant_session_id": ctx.session_id, "orderbook_id": "1001", "max_elements": 3}
    with pytest.raises(ValueError, match="include_rows"):
        kernel.execute_mcp_tool(tool, {**args, "include_rows": 0})
    full = kernel.execute_mcp_tool(tool, args)
    result = kernel.execute_mcp_tool(tool, {**args, "include_rows": False, "include_raw": True})
    assert result["omitted_row_count"] == len(full["transactions"]) == 1
    assert result["returned_count"] == 0 and "transactions" not in result
    assert result["truncation_risk"] and result["warning"] == full["warning"]
    assert result["raw_scope"]["foreign_rows_filtered"] == 1
    raw, = result["raw_payload"]["transactions"]
    assert raw["account"]["id"] == ACCOUNT and raw["orderbook"]["id"] == "1001"


def test_recovery_summary_retains_unresolved_issues(kernel, monkeypatch):
    ctx = attach(kernel, SyntheticBroker(stops=[stop(side="BUY")]))
    monkeypatch.setattr(kernel, "orderbook_quotes_snapshot", lambda ids, **kw: {"quotes": []})
    scope = {"tenant_session_id": ctx.session_id, "account_id": ACCOUNT}
    raw = kernel.execute_mcp_tool("avanza_recovery_reachability", scope)
    result = kernel.execute_mcp_tool("avanza_recovery_reachability", {**scope, "include_rows": False})
    assert result["omitted_row_count"] == len(raw["rows"]) == 1 and "rows" not in result
    assert result["instruments"] == raw["instruments"]
    assert not result["governance_complete"] and result["instruments"][0]["unresolved_governance_issues"]
    assert result["review_required"] and result["issue_count"] == raw["issue_count"]
