"""Offline integration coverage for focused, cached, and compact MCP audits."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import socket
from urllib.error import HTTPError

import pytest

from avanza_mcp.core.kernel import TradingKernel
from avanza_mcp.mcp.catalog import MCP_TOOLS
from avanza_mcp.position_strategy_registry import (
    PositionStrategyRegistry,
    build_position_strategy_live_states,
    position_strategy_live_fingerprint,
)
from avanza_mcp.records import position_mcp_dict, stop_loss_mcp_dict
from avanza_mcp.rendering import open_order_items, open_order_mcp_dict
from avanza_mcp.stoploss_strategy_registry import StopLossStrategyRegistry


TOOL = "avanza_position_strategy_audit"
ACCOUNT = "synthetic-account-a"
SOURCES = ("portfolio", "stoplosses", "open_orders")
STAMP_FIELDS = {
    "portfolio": "portfolio_refreshed_at",
    "stoplosses": "stoploss_refreshed_at",
    "open_orders": "open_orders_refreshed_at",
}


@pytest.fixture
def kernel(monkeypatch, tmp_path):
    monkeypatch.setattr("avanza_mcp.config.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("avanza_mcp.config.PAPER_SESSION_FILE", tmp_path / "paper.json")
    monkeypatch.setattr("avanza_mcp.core.snapshots.ACCOUNT_READ_CACHE_SECONDS", 2.0)
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")
    monkeypatch.setenv("AVANZA_MCP_SESSION_BACKEND", "file")

    def reject_network(*args, **kwargs):
        raise AssertionError("Audit integration tests must not contact external services")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    result = TradingKernel()
    result.init_kernel_state()
    yield result
    result.shutdown_event.set()


def position(book="1001", *, account=ACCOUNT, volume=10, day_percent=1):
    return {
        "account": {"id": account, "name": "Synthetic account"},
        "instrument": {"name": f"Synthetic company {book}", "orderbook": {"id": book}},
        "volume": {"value": volume, "unit": "shares"},
        "value": {"value": volume * 100, "unit": "SEK"},
        "averageAcquiredPrice": {"value": 90, "unit": "SEK"},
        "lastTradingDayPerformance": {
            "relative": {"value": day_percent, "unit": "%"},
            "absolute": {"value": 10, "unit": "SEK"},
        },
        "isRealtime": True,
    }


def stop(book="1001", *, account=ACCOUNT, side="SELL", volume=10, status="ACTIVE", suffix=""):
    return {
        "id": f"synthetic-stop-{account}-{book}-{side}{suffix}",
        "account": {"id": account, "name": "Synthetic account"},
        "orderbook": {"id": book, "name": f"Synthetic company {book}"},
        "status": status,
        "trigger": {
            "type": "LESS_OR_EQUAL",
            "value": 95,
            "valueType": "MONETARY",
            "validUntil": "2099-12-31",
        },
        "order": {
            "type": side, "volume": volume, "price": 94,
            "priceType": "MONETARY", "validDays": 1,
        },
    }


def order(book="1001", *, account=ACCOUNT, side="BUY", volume=3, status="OPEN", suffix=""):
    return {
        "orderId": f"synthetic-order-{account}-{book}-{side}{suffix}",
        "account": {"id": account, "name": "Synthetic account"},
        "orderbook": {"id": book, "name": f"Synthetic company {book}"},
        "type": side, "volume": volume, "price": 90,
        "validUntil": "2099-12-31", "status": status,
    }


class SyntheticBroker:
    def __init__(self, positions=(), stops=(), orders=()):
        self.portfolio = {"withOrderbook": list(positions), "withoutOrderbook": []}
        self.stops = list(stops)
        self.orders = {"orders": list(orders)}
        self.calls = Counter()
        self.failures = {}

    def _read(self, source, payload):
        self.calls[source] += 1
        if source in self.failures:
            raise self.failures[source]
        return deepcopy(payload)

    def get_accounts_positions(self):
        return self._read("portfolio", self.portfolio)

    def get_all_stop_losses(self):
        return self._read("stoplosses", self.stops)

    def get_orders(self):
        return self._read("open_orders", self.orders)


def attach(kernel, broker, *, accounts=(ACCOUNT,), label="Synthetic tenant", activate=True):
    context = kernel.register_tenant_session(
        broker,
        {"accounts": [{"id": account, "name": f"Synthetic {index}"} for index, account in enumerate(accounts)]},
        None, [], [], label=label,
    )
    context.account_snapshots.clear()
    if activate:
        kernel.load_active_state_from_tenant(context)
    return context


def reviewed_plan(state):
    has_sell = state["active_sell_count"] > 0
    plan = {
        "live_state": state,
        "instrument": state["stock"] or "Synthetic company",
        "ticker": "SYNTH", "venue": "SYNTHETIC",
        "strategy_class": "CORE_COMPOUNDER", "horizon": "12-36m",
        "thesis": "Offline synthetic reviewed thesis.",
        "gate": "Review synthetic event evidence before any action.",
        "audit_status": "VALID_CURRENT_PLAN",
        "recommendation": "Retain the reviewed synthetic plan.",
        "priority": "A", "bucket": "CORE_RESTORATION", "stance": "KEEP",
        "next_gate": "Read-only synthetic review.",
        "protection_classification": "CALIBRATED_STOP_PROFIT_LADDER" if has_sell else "CORE_HOLD_EXCEPTION",
        "protection_reason": "The synthetic plan records the exact reviewed protection choice.",
        "proposed_correction": None,
        "source_snapshot_at": "2026-01-02T00:00:00+00:00",
    }
    if has_sell:
        plan["protection_target_antal"] = state["active_sell_volume"]
        plan["retained_core_antal"] = max(0, state["holding"] - state["active_sell_volume"])
    else:
        plan["no_stop_exception_evidence"] = {
            "decision_at": "2026-01-02T00:00:00+00:00",
            "evidence_as_of": "2026-01-01T00:00:00+00:00",
            "next_review_at": "2099-01-01T00:00:00+00:00",
            "valid_until": "2099-12-31T00:00:00+00:00",
            "gap_risk_statement": "This synthetic holding has no mechanical SELL protection.",
            "evidence_source_ids": ["offline-test-review"],
            "protection_choice": "DELIBERATELY_UNPROTECTED_CORE",
        }
    return plan


def seed_metadata(kernel, broker, context, *, account=ACCOUNT, approved_campaign=True):
    positions = [position_mcp_dict(row, "Yes") for row in broker.portfolio.get("withOrderbook", [])]
    stops = [stop_loss_mcp_dict(row) for row in broker.stops if row["status"] == "ACTIVE"]
    orders = [open_order_mcp_dict(row) for row in open_order_items(broker.orders)]
    states = build_position_strategy_live_states(account, positions, stops, orders)
    kernel.position_strategy_registry.register_many_existing(
        [reviewed_plan(state) for state in states], tenant_session_id=context.session_id, source="offline_test",
    )
    if approved_campaign:
        registry = kernel.position_strategy_registry
        for state in states:
            if state["active_sell_count"] <= 0:
                continue
            entry = registry._data["accounts"][account]["positions"][state["orderbook_id"]]
            entry["campaign"] = {
                "campaign_id": f"synthetic-approved-{account}-{state['orderbook_id']}",
                "approved_baseline_antal": state["holding"],
                "frozen_core_floor_antal": state["holding"] - state["active_sell_volume"],
                "cumulative_sale_allowance_antal": state["active_sell_volume"],
                "sale_consumed_before_history_antal": 0,
                "approval_source_id": "offline-synthetic-campaign-fixture",
            }
            entry["campaign_status"] = "CURRENT"
        registry._save_locked()
    kernel.stoploss_strategy_registry.register_many_existing(
        [
            {"row": row,
             "strategy_intent": "TACTICAL_HARVEST" if row["side"] == "SELL" else "CORE_RESTORATION",
             "strategy_reason": "Exact synthetic stop review."}
            for row in stops if row["account_id"] == account
        ],
        tenant_session_id=context.session_id, source="offline_test",
    )


def prepared(kernel, *, books=("1001",)):
    broker = SyntheticBroker(
        [position(book) for book in books],
        [stop(book, side=side, volume=10 if side == "SELL" else 2) for book in books for side in ("BUY", "SELL")],
        [order(book) for book in books],
    )
    context = attach(kernel, broker)
    seed_metadata(kernel, broker, context)
    return broker, context


def audit(kernel, *, account=ACCOUNT, context=None, **options):
    arguments = {"account_id": account, **options}
    if context is not None:
        arguments["tenant_session_id"] = context.session_id
    return kernel.execute_mcp_tool(TOOL, arguments)


def test_reachability_refresh_does_not_explain_changed_exposure(kernel, monkeypatch):
    broker = SyntheticBroker([position()], [stop(side="BUY", volume=2)])
    context = attach(kernel, broker)
    seed_metadata(kernel, broker, context)
    monkeypatch.setattr(kernel, "orderbook_quotes_snapshot",
                        lambda ids, **kw: {"quotes": [{"orderbook_id": b, "last": 100} for b in ids]})
    tool = "avanza_recovery_reachability"
    scope = {"account_id": ACCOUNT}
    before = kernel.execute_mcp_tool(tool, scope)
    assert before["governance_complete"]
    broker.portfolio["withOrderbook"][0]["volume"]["value"] = 9
    changed = kernel.execute_mcp_tool(tool, scope)
    assert changed["complete"] and not changed["governance_complete"]
    assert "POSITION_PLAN_LIVE_EVIDENCE_STALE" in changed["instruments"][0]["unresolved_governance_issues"]
    broker.stops.clear()
    empty = kernel.execute_mcp_tool(tool, scope)
    assert empty["instruments"] == [] and empty["active_buy_count"] == 0


@pytest.mark.parametrize("source", ["held", "stop", "side"])
def test_audit_cannot_infer_zero_from_missing_quantity_or_side(kernel, source):
    broker, _ = prepared(kernel)
    if source == "held":
        del broker.portfolio["withOrderbook"][0]["volume"]
    elif source == "stop":
        broker.stops[0]["order"]["volume"] = 0
    else:
        del broker.stops[0]["order"]["type"]
    with pytest.raises(ValueError, match="quantity|side"):
        audit(kernel)


def test_partial_regular_sell_uses_only_outstanding_shares(kernel):
    broker = SyntheticBroker([position(volume=6)], orders=[
        {**order(side="SELL", volume=10, status="PARTIALLY_FILLED"), "filledVolume": 4}
    ])
    attach(kernel, broker)
    exact = kernel.exact_position_exposure(broker, ACCOUNT, {"1001"})
    assert exact["1001"]["open_sell_volume"] == 6
    assert canonical_rows(audit(kernel))["1001"]["open_sell_volume"] == 6


def canonical_rows(result):
    return {row["orderbook_id"]: row for row in result["position_strategy"]["positions"]}


def assert_monitor_only(result, *, scope, requested):
    assert result["audit_scope"] == scope
    assert result["requested_orderbook_ids"] == requested
    assert result["account_audit_complete"] is None
    assert result["governance_complete"] is False
    assert result["governance_review_eligible"] is False
    assert result["broker_mutation"] is False


def assert_source_metadata(result, *, cached, counts, returned=None):
    assert set(result["sources"]) == set(SOURCES)
    for name in SOURCES:
        source = result["sources"][name]
        assert source["available"] is True
        assert source["from_cache"] is cached
        assert isinstance(source["age_ms"], int) and source["age_ms"] >= 0
        assert datetime.fromisoformat(source["as_of"]).tzinfo is not None
        assert source["account_row_count"] == counts[name]
        assert source["returned_row_count"] == (returned or counts)[name]
    assert set(result["timings_ms"]) == {*SOURCES, "total"}
    assert all(isinstance(value, (int, float)) and value >= 0 for value in result["timings_ms"].values())


def test_audit_schema_exposes_bounded_scope_and_explicit_monitor_options():
    schema = next(tool["inputSchema"] for tool in MCP_TOOLS if tool["name"] == TOOL)
    properties = schema["properties"]
    assert set(properties["orderbook_id"]["type"]) == {"string", "integer"}
    assert properties["orderbook_ids"]["minItems"] == 1
    assert properties["orderbook_ids"]["maxItems"] == 100
    assert set(properties["orderbook_ids"]["items"]["type"]) == {"string", "integer"}
    assert properties["refresh"]["type"] == "boolean" and properties["refresh"]["default"] is True
    assert properties["compact"]["type"] == "boolean" and properties["compact"]["default"] is False
    assert "account_id" in schema["required"]


def test_post_fill_position_audit_retains_campaign_history_without_claiming_protection(kernel):
    broker = SyntheticBroker([position(volume=24)], [stop(volume=6)], [])
    context = attach(kernel, broker)
    seed_metadata(kernel, broker, context, approved_campaign=False)
    before = build_position_strategy_live_states(
        ACCOUNT,
        [position_mcp_dict(broker.portfolio["withOrderbook"][0], "Yes")],
        [stop_loss_mcp_dict(broker.stops[0])],
        [],
    )[0]
    broker.portfolio["withOrderbook"][0]["volume"]["value"] = 18
    broker.stops.clear()
    after = build_position_strategy_live_states(
        ACCOUNT,
        [position_mcp_dict(broker.portfolio["withOrderbook"][0], "Yes")],
        [], [],
    )[0]
    plan = reviewed_plan(after)
    plan.update(
        protection_classification="REPAIR_REQUIRED",
        protection_reason="The exact filled sale removed the tactical SELL; the core needs a new decision.",
        audit_status="POST_FILL_REPAIR_REQUIRED",
        campaign_transition={
            "transition_id": "posted-sale-transition-1001",
            "source_transaction_id": "posted-sale-1001",
            "source_transaction_at": "2026-10-16",
            "source_antal": 6,
            "pre_fingerprint": position_strategy_live_fingerprint(before),
            "post_fingerprint": position_strategy_live_fingerprint(after),
            "stop_terminal_cause": "UNKNOWN",
            "evidence_source_ids": ["native:posted-sale-1001"],
        },
        verified_sell_source={
            "transaction_id": "posted-sale-1001",
            "tenant_session_id": context.session_id,
            "account_id": ACCOUNT,
            "orderbook_id": "1001",
            "executed_at": "2026-10-16",
            "antal": 6,
            "durable": True,
            "chronology_complete": True,
            "intervening_source_ids": ["posted-sale-1001"],
            "chronology_anchor": kernel.position_strategy_registry.lookup(
                ACCOUNT, "1001"
            )["updated_at"],
        },
    )
    plan.pop("no_stop_exception_evidence", None)
    kernel.position_strategy_registry.register_many_existing(
        [plan], tenant_session_id=context.session_id, source="offline_test"
    )
    result = audit(kernel, context=context, orderbook_id="1001", compact=True)
    row = canonical_rows(result)["1001"]
    assert row["position_strategy_status"] == "RECORDED"
    assert row["campaign_history_count"] == 1
    assert row["latest_campaign_transition"]["pre_fingerprint"]["holding"] == 24
    assert row["latest_campaign_transition"]["post_fingerprint"]["holding"] == 18
    assert row["position_strategy"]["campaign_status"] == "BASELINE_UNSET"
    assert row["position_protection_status"] == "REPAIR_REQUIRED"
    assert row["broker_sell_protection"]["active_sell_antal"] == 0
    assert result["position_strategy"]["campaign_baseline_unset_orderbook_ids"] == ["1001"]
    assert result["position_strategy"]["governance_complete"] is False
    assert result["scoped_complete"] is False


@pytest.mark.parametrize("compact", [False, True])
def test_legacy_active_sell_audit_reports_untracked_campaign_without_rewriting_plan(
    kernel, compact,
):
    broker = SyntheticBroker([position(volume=10)], [stop(volume=2)], [])
    context = attach(kernel, broker)
    seed_metadata(kernel, broker, context, approved_campaign=False)
    registry_path = kernel.position_strategy_registry_path
    before = registry_path.read_bytes()

    result = audit(kernel, context=context, compact=compact)
    row = canonical_rows(result)["1001"]
    campaign = result["position_strategy"]
    assert row["position_strategy_status"] == "RECORDED"
    assert row["position_protection_status"] == "VALID"
    assert row["position_strategy"]["campaign_status"] == "NOT_TRACKED"
    assert campaign["campaign_not_tracked_active_sell_count"] == 1
    assert campaign["campaign_not_tracked_active_sell_orderbook_ids"] == ["1001"]
    assert campaign["campaign_baseline_unset_count"] == 1
    assert campaign["campaign_review_complete"] is False
    assert campaign["strict_fingerprint_complete"] is True
    assert campaign["protection_complete"] is True
    assert result["account_audit_complete"] is False
    assert result["governance_review_eligible"] is False
    assert registry_path.read_bytes() == before


@pytest.mark.parametrize("compact", [False, True])
def test_full_fresh_audit_preserves_account_checkpoint_and_findings(kernel, compact):
    broker, context = prepared(kernel)
    result = audit(kernel, context=context, compact=compact)
    assert result["audit_scope"] == "ACCOUNT"
    assert result["requested_orderbook_ids"] is None
    assert result["refresh_requested"] is True
    assert result["compact"] is compact
    assert result["tenant_session_id"] == context.session_id
    assert result["account_id"] == ACCOUNT
    assert result["complete"] is result["scoped_complete"] is result["account_audit_complete"] is True
    assert result["governance_complete"] is result["scoped_governance_complete"] is result["governance_review_eligible"] is True
    assert result["review_required"] is False
    assert result["position_strategy"]["row_count"] == 1
    assert canonical_rows(result)["1001"]["position_strategy_status"] == "RECORDED"
    assert result["stoploss_strategy"]["recorded_count"] == 2
    assert result["stop_errors"] == result["order_errors"] == []
    assert result["broker_mutation"] is False and result["snapshot_atomic"] is False
    assert_source_metadata(result, cached=False, counts={"portfolio": 1, "stoplosses": 2, "open_orders": 1})
    assert broker.calls == Counter({name: 1 for name in SOURCES})
    assert kernel.paper_mode_enabled is True
    assert kernel.live_trading_allowed_for_session is False
    assert kernel.mcp_write_enabled is False


@pytest.mark.parametrize("compact", [False, True])
def test_target_counter_distinguishes_missing_decisions_no_sell_and_partial_coverage(kernel, compact):
    books = ("1011", "1012", "1013", "1014", "1015")
    broker = SyntheticBroker([position(book) for book in books],
                             [stop(book, volume=2) for book in books[:4]])
    context = attach(kernel, broker)
    seed_metadata(kernel, broker, context)
    # Book 1015 has a current explicit no-stop decision. Book 1016 has no
    # decision at all. Neither should be fabricated into a target of zero.
    broker.portfolio["withOrderbook"].append(position("1016"))
    broker.stops.pop(0)
    broker.stops[0]["order"]["volume"] = 1
    broker.stops[1]["order"]["volume"] = 3

    result = audit(kernel, context=context, compact=compact)
    summary = result["position_strategy"]
    rows = canonical_rows(result)
    expected = {"1011": "NO_ACTIVE_SELL", "1012": "UNDERCOVERED", "1013": "OVERCOVERED",
                "1014": "MATCHED", "1015": "NOT_APPLICABLE", "1016": "MISSING"}
    assert {book: r["broker_sell_protection"]["target_coverage_state"] for book, r in rows.items()} == expected
    assert rows["1011"]["broker_sell_protection"]["protection_target_antal"] == 2
    assert rows["1016"]["broker_sell_protection"]["protection_target_antal"] is None
    assert summary["broker_sell_protection"]["target_coverage_state_counts"] == dict.fromkeys(expected.values(), 1)
    assert summary["strategy_target_coverage_mismatch_orderbook_ids"] == ["1011", "1012", "1013", "1016"]
    assert summary["broker_sell_protection"]["strategy_target_mismatch_position_count"] == 4
    assert rows["1013"]["campaign_compliance"]["status"] == "LIMIT_BREACH"
    assert not summary["campaign_review_complete"] and not result["governance_review_eligible"]


def test_focused_audit_excludes_unrelated_exposure_and_closed_plans(kernel):
    broker, context = prepared(kernel, books=("1001", "1002", "1003"))
    broker.portfolio["withOrderbook"] = broker.portfolio["withOrderbook"][:2]
    broker.stops = [row for row in broker.stops if row["orderbook"]["id"] != "1003"]
    broker.orders["orders"] = [row for row in broker.orders["orders"] if row["orderbook"]["id"] != "1003"]
    broker.portfolio["withOrderbook"][1]["volume"]["value"] = 11
    broker.stops.append(stop("1002", status="ERROR", suffix="-error"))
    broker.orders["orders"].append(order("1002", status="FAILED", suffix="-failed"))
    full = audit(kernel, context=context)
    selected = audit(kernel, context=context, orderbook_id=1001)
    assert full["complete"] is False
    assert full["position_strategy"]["stale_plan_orderbook_ids"] == ["1003"]
    assert full["order_error_count"] == 1
    assert full["order_errors"][0]["remaining_volume"] is None
    assert canonical_rows(full)["1002"]["open_buy_volume"] == 3
    assert_monitor_only(selected, scope="INSTRUMENT", requested=["1001"])
    assert selected["scoped_complete"] is selected["scoped_governance_complete"] is True
    assert set(canonical_rows(selected)) == {"1001"}
    assert canonical_rows(selected)["1001"] == canonical_rows(full)["1001"]
    assert selected["position_strategy"]["stale_plan_orderbook_ids"] == []
    assert selected["stoploss_strategy"]["complete"] is True
    assert selected["stoploss_strategy"]["pruned_stop_loss_ids"] == []
    assert selected["open_order_count"] == 1
    assert selected["stop_errors"] == selected["order_errors"] == []
    assert {row["orderbook_id"] for row in selected["event_protection_screen"]["rows"]} <= {"1001"}
    assert_source_metadata(
        selected, cached=False,
        counts={"portfolio": 2, "stoplosses": 5, "open_orders": 3},
        returned={"portfolio": 1, "stoplosses": 2, "open_orders": 1},
    )
    assert broker.calls == Counter({name: 2 for name in SOURCES})

    closed = audit(kernel, orderbook_id="1003")
    assert closed["scoped_complete"] is False
    assert closed["position_strategy"]["stale_plan_orderbook_ids"] == ["1003"]
    assert closed["position_strategy"]["not_found_orderbook_ids"] == []
    assert kernel.position_strategy_registry.lookup(ACCOUNT, "1003") is not None
    assert kernel.stoploss_strategy_registry.lookup(ACCOUNT, stop("1003")["id"]) is not None


def test_unknown_scope_is_explicit_not_found_and_never_vacuous_success(kernel):
    broker, _context = prepared(kernel)
    result = audit(kernel, orderbook_id="999999")
    assert_monitor_only(result, scope="INSTRUMENT", requested=["999999"])
    assert result["complete"] is result["scoped_complete"] is result["scoped_governance_complete"] is False
    assert result["review_required"] is True
    assert result["position_strategy"]["not_found_orderbook_ids"] == ["999999"]
    assert result["position_strategy"]["not_found_count"] == 1
    assert result["position_strategy"]["stale_plan_orderbook_ids"] == []
    assert canonical_rows(result) == {}
    assert_source_metadata(
        result, cached=False,
        counts={"portfolio": 1, "stoplosses": 2, "open_orders": 1},
        returned={name: 0 for name in SOURCES},
    )
    assert broker.calls == Counter({name: 1 for name in SOURCES})


def test_scope_normalizes_integer_ids_and_deduplicates_in_input_order(kernel):
    broker, _context = prepared(kernel, books=("1001", "1002", "1003"))
    result = audit(kernel, orderbook_ids=[1002, "1001", "1002", 1003, "1001"])
    assert result["requested_orderbook_ids"] == ["1002", "1001", "1003"]
    assert set(canonical_rows(result)) == {"1001", "1002", "1003"}
    assert broker.calls == Counter({name: 1 for name in SOURCES})


@pytest.mark.parametrize("options", [
    {"orderbook_id": "1001", "orderbook_ids": ["1001"]},
    {"orderbook_ids": []}, {"orderbook_ids": None}, {"orderbook_ids": "1001"},
    {"orderbook_ids": ("1001",)}, {"orderbook_ids": {"1001": True}},
    {"orderbook_ids": ["1001"] * 101},
    *[{"orderbook_id": value} for value in (None, True, False, "", "   ", "1001 2", "x" * 129, 0, -1, 1.5, [], {})],
    *[{"orderbook_ids": [value]} for value in (None, True, False, "", "   ", "1001 2", "x" * 129, 0, -1, 1.5, [], {})],
])
def test_invalid_scope_is_rejected_before_broker_reads(kernel, options):
    broker, _context = prepared(kernel)
    with pytest.raises(ValueError, match="orderbook|orderbook ID"):
        audit(kernel, **options)
    assert not broker.calls


def test_basket_limit_accepts_exactly_one_hundred_ids(kernel):
    books = tuple(str(2000 + index) for index in range(100))
    broker, _context = prepared(kernel, books=books)
    result = audit(kernel, orderbook_ids=[int(book) for book in books], compact=True)
    assert result["requested_orderbook_ids"] == list(books)
    assert len(canonical_rows(result)) == 100
    assert broker.calls == Counter({name: 1 for name in SOURCES})


@pytest.mark.parametrize("option", ["refresh", "compact"])
@pytest.mark.parametrize("value", [None, 0, 1, "true", "false", "", [], {}])
def test_monitoring_and_compact_flags_require_actual_booleans(kernel, option, value):
    broker, _context = prepared(kernel)
    with pytest.raises(ValueError, match=f"{option} must be a boolean"):
        audit(kernel, **{option: value})
    assert not broker.calls


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("unauthorized", [False, True])
def test_every_broker_failure_propagates_instead_of_complete_result(kernel, source, unauthorized):
    broker, context = prepared(kernel)
    failure = HTTPError("https://synthetic.invalid/offline", 401, "Unauthorized", {}, None) if unauthorized else RuntimeError("Synthetic read unavailable")
    broker.failures[source] = failure
    with pytest.raises(type(failure)) as raised:
        audit(kernel, context=context, orderbook_id="1001", compact=True)
    assert raised.value is failure
    assert broker.calls[source] == 1
    if unauthorized:
        assert context.auth_valid is False
        assert context.session_id in kernel.live_refresh_auth_blocked_sessions
    response = kernel.handle_mcp_tool_call(TOOL, {"account_id": ACCOUNT, "orderbook_id": "1001"})
    assert response["ok"] is False
    assert "result" not in response
    if unauthorized:
        assert "authentication is expired" in response["error"]
    else:
        assert str(failure) in response["error"]
    assert kernel.live_trading_allowed_for_session is False


@pytest.mark.parametrize("source,field,bad_payload", [
    ("portfolio", "portfolio", None),
    ("portfolio", "portfolio", []),
    ("stoplosses", "stops", {}),
    ("stoplosses", "stops", None),
    ("open_orders", "orders", None),
    ("open_orders", "orders", "not a broker payload"),
])
def test_unexpected_source_shapes_cannot_be_a_successful_empty_audit(kernel, source, field, bad_payload):
    broker, _context = prepared(kernel)
    setattr(broker, field, bad_payload)
    with pytest.raises(RuntimeError, match="Unexpected .* response type"):
        audit(kernel, compact=True)
    assert broker.calls[source] == 1


@pytest.mark.parametrize("payload", [
    {}, {"message": "Synthetic unknown portfolio envelope"},
    {"error": "Synthetic provider failure"},
    {"withOrderbook": None}, {"withOrderbook": {}}, {"withOrderbook": "invalid"},
    {"withOrderbook": [None]}, {"withOrderbook": ["not-an-object"]},
    {"withoutOrderbook": None}, {"withoutOrderbook": {}},
    {"withOrderbook": [], "withoutOrderbook": {}},
])
def test_invalid_portfolio_envelope_fails_before_reconciliation(kernel, payload):
    broker, _context = prepared(kernel)
    broker.portfolio = payload
    with pytest.raises(RuntimeError, match="[Pp]ortfolio"):
        audit(kernel, orderbook_id="1001", compact=True)
    assert broker.calls == Counter({"portfolio": 1})


@pytest.mark.parametrize("refresh", [False, True], ids=["monitoring", "fresh"])
@pytest.mark.parametrize("source,row_factory,missing_field", [
    pytest.param("portfolio", position, None, id="portfolio-empty-object"),
    pytest.param("stoplosses", stop, None, id="stop-empty-object"),
    pytest.param("open_orders", order, None, id="order-empty-object"),
    pytest.param("portfolio", position, "account", id="portfolio-missing-account"),
    pytest.param("stoplosses", stop, "account", id="stop-missing-account"),
    pytest.param("open_orders", order, "account", id="order-missing-account"),
    pytest.param("stoplosses", stop, "status", id="stop-missing-status"),
])
def test_malformed_row_identities_cannot_pass_as_empty_or_enter_cache(kernel, refresh, source, row_factory, missing_field):
    row = row_factory()
    if missing_field is None:
        row = {}
    else:
        row.pop(missing_field)
    broker = SyntheticBroker()
    if source == "portfolio":
        broker.portfolio["withOrderbook"] = [row]
    elif source == "stoplosses":
        broker.stops = [row]
    else:
        broker.orders["orders"] = [row]
    context = attach(kernel, broker)
    message = {"portfolio": "Portfolio", "stoplosses": "Stop-loss", "open_orders": "Open-order"}[source]

    with pytest.raises(RuntimeError, match=message):
        audit(kernel, refresh=refresh, compact=True)

    snapshot = context.account_snapshots[ACCOUNT]
    assert broker.calls[source] == 1
    assert getattr(snapshot, STAMP_FIELDS[source]) is None
    if source == "portfolio":
        assert snapshot.portfolio_data is None
    elif source == "stoplosses":
        assert snapshot.stoploss_items == []
    else:
        assert snapshot.open_orders_payload is None
        assert snapshot.open_order_items == []

    response = kernel.handle_mcp_tool_call(TOOL, {"account_id": ACCOUNT, "refresh": False, "compact": True})
    assert response["ok"] is False
    assert "result" not in response
    assert message in response["error"]
    assert broker.calls[source] == 2
    assert getattr(snapshot, STAMP_FIELDS[source]) is None
    assert not kernel.position_strategy_registry_path.exists()
    assert not kernel.stoploss_strategy_registry_path.exists()


def test_malformed_saved_portfolio_cache_refetches_before_empty_audit(kernel):
    broker = SyntheticBroker()
    context = attach(kernel, broker)
    assert audit(kernel)["complete"] is True
    snapshot = context.account_snapshots[ACCOUNT]
    snapshot.portfolio_data = {"withOrderbook": [{}], "withoutOrderbook": []}
    assert kernel.cached_at_is_fresh(snapshot.portfolio_refreshed_at)

    result = audit(kernel, refresh=False, compact=True)

    assert broker.calls == Counter({"portfolio": 2, "stoplosses": 1, "open_orders": 1})
    assert snapshot.portfolio_data == broker.portfolio
    assert result["sources"]["portfolio"]["from_cache"] is False
    assert result["sources"]["portfolio"]["account_row_count"] == 0
    assert result["scoped_complete"] is True
    assert_monitor_only(result, scope="ACCOUNT", requested=None)


def test_missing_status_in_saved_stop_cache_refetches_before_empty_audit(kernel):
    broker = SyntheticBroker()
    context = attach(kernel, broker)
    assert audit(kernel)["complete"] is True
    snapshot = context.account_snapshots[ACCOUNT]
    row = stop()
    row.pop("status")
    snapshot.stoploss_items = [row]
    assert kernel.cached_at_is_fresh(snapshot.stoploss_refreshed_at)

    result = audit(kernel, refresh=False, compact=True)

    assert broker.calls == Counter({"portfolio": 1, "stoplosses": 2, "open_orders": 1})
    assert snapshot.stoploss_items == []
    assert result["sources"]["stoplosses"]["from_cache"] is False
    assert result["sources"]["stoplosses"]["account_row_count"] == 0
    assert result["scoped_complete"] is True
    assert_monitor_only(result, scope="ACCOUNT", requested=None)


@pytest.mark.parametrize("failure_kind", ["runtime", "unauthorized", "invalid_payload"])
def test_failed_order_read_invalidates_recent_cache_and_retry_refetches(kernel, failure_kind):
    broker, context = prepared(kernel)
    assert audit(kernel)["complete"] is True
    snapshot = context.account_snapshots[ACCOUNT]
    assert snapshot.open_orders_payload is not None
    if failure_kind == "invalid_payload":
        broker.orders = None
        error_type = RuntimeError
    else:
        error_type = HTTPError if failure_kind == "unauthorized" else RuntimeError
        broker.failures["open_orders"] = (
            HTTPError("https://synthetic.invalid/offline", 401, "Unauthorized", {}, None)
            if failure_kind == "unauthorized" else RuntimeError("Synthetic order read unavailable")
        )
    with pytest.raises(error_type):
        audit(kernel, refresh=True)
    assert snapshot.open_orders_refreshed_at is None
    assert snapshot.open_orders_payload is None
    broker.failures.clear()
    if failure_kind == "unauthorized":
        with pytest.raises(RuntimeError, match="authentication is expired"):
            audit(kernel, refresh=False)
        context.auth_valid = True
        context.auth_error = ""
        assert kernel.live_trading_allowed_for_session is False
    broker.orders = {"orders": [order(volume=7)]}
    retry = audit(kernel, refresh=False)
    assert broker.calls == Counter({"portfolio": 2, "stoplosses": 2, "open_orders": 3})
    assert canonical_rows(retry)["1001"]["open_buy_volume"] == 7
    assert canonical_rows(retry)["1001"]["position_strategy_mismatches"] == ["open_buy_volume"]
    assert retry["sources"]["open_orders"]["from_cache"] is False
    assert retry["sources"]["portfolio"]["from_cache"] is True
    assert retry["sources"]["stoplosses"]["from_cache"] is True
    assert retry["scoped_complete"] is False
    assert_monitor_only(retry, scope="ACCOUNT", requested=None)


@pytest.mark.parametrize("source", ["portfolio", "stoplosses"])
@pytest.mark.parametrize("failure_kind", ["runtime", "unauthorized", "invalid_payload"])
def test_failed_portfolio_or_stop_read_invalidates_cache_and_monitoring_retries(kernel, source, failure_kind):
    broker, context = prepared(kernel)
    assert audit(kernel)["complete"] is True
    snapshot = context.account_snapshots[ACCOUNT]
    assert getattr(snapshot, STAMP_FIELDS[source]) is not None
    if failure_kind == "invalid_payload":
        setattr(broker, "portfolio" if source == "portfolio" else "stops", None)
        error_type = RuntimeError
    else:
        error_type = HTTPError if failure_kind == "unauthorized" else RuntimeError
        broker.failures[source] = (
            HTTPError("https://synthetic.invalid/offline", 401, "Unauthorized", {}, None)
            if failure_kind == "unauthorized" else RuntimeError("Synthetic refresh unavailable")
        )
    with pytest.raises(error_type):
        audit(kernel, refresh=True)
    assert getattr(snapshot, STAMP_FIELDS[source]) is None
    broker.failures.clear()
    if failure_kind == "unauthorized":
        with pytest.raises(RuntimeError, match="authentication is expired"):
            audit(kernel, refresh=False)
        context.auth_valid = True
        context.auth_error = ""
        assert kernel.live_trading_allowed_for_session is False
    if source == "portfolio":
        broker.portfolio = {"withOrderbook": [position(volume=11)], "withoutOrderbook": []}
        expected_calls = {"portfolio": 3, "stoplosses": 1, "open_orders": 1}
        expected_field, expected_value = "holding", 11
    else:
        broker.stops = [stop(side="BUY", volume=2), stop(volume=9)]
        expected_calls = {"portfolio": 2, "stoplosses": 3, "open_orders": 1}
        expected_field, expected_value = "active_sell_volume", 9
    retry = audit(kernel, refresh=False, compact=True)
    assert broker.calls == Counter(expected_calls)
    assert canonical_rows(retry)["1001"][expected_field] == expected_value
    assert canonical_rows(retry)["1001"]["position_strategy_mismatches"] == [expected_field]
    assert retry["sources"][source]["from_cache"] is False
    assert all(retry["sources"][other]["from_cache"] is True for other in SOURCES if other != source)
    assert getattr(snapshot, STAMP_FIELDS[source]) is not None
    assert retry["scoped_complete"] is False
    assert_monitor_only(retry, scope="ACCOUNT", requested=None)


@pytest.mark.parametrize("payload", [[None], [False], [0], ["not-an-object"],
                                     [stop(), None], [stop("1002"), "not-an-object"]])
def test_malformed_stop_rows_invalidate_recent_cache_before_scoped_filtering(kernel, payload):
    broker, context = prepared(kernel)
    assert audit(kernel)["complete"] is True
    broker.stops = payload
    with pytest.raises(RuntimeError, match="[Ss]top-loss"):
        audit(kernel, orderbook_id="1001", compact=True)
    snapshot = context.account_snapshots[ACCOUNT]
    assert snapshot.stoploss_refreshed_at is None
    broker.stops = [stop(side="BUY", volume=2), stop(volume=9)]
    retry = audit(kernel, orderbook_id="1001", refresh=False)
    assert canonical_rows(retry)["1001"]["active_sell_volume"] == 9
    assert retry["position_strategy"]["strategy_target_coverage_mismatch_orderbook_ids"] == ["1001"]
    assert retry["sources"]["stoplosses"]["from_cache"] is False
    assert retry["scoped_complete"] is False
    assert broker.calls == Counter({"portfolio": 2, "stoplosses": 3, "open_orders": 1})


def test_default_always_refetches_but_explicit_monitoring_reuses_all_three_caches(kernel):
    broker, _context = prepared(kernel)
    first = audit(kernel)
    second = audit(kernel)
    assert broker.calls == Counter({name: 2 for name in SOURCES})
    cached = audit(kernel, refresh=False)
    assert broker.calls == Counter({name: 2 for name in SOURCES})
    assert cached["refresh_requested"] is False
    assert cached["scoped_complete"] is cached["scoped_governance_complete"] is True
    assert canonical_rows(cached) == canonical_rows(second) == canonical_rows(first)
    assert_monitor_only(cached, scope="ACCOUNT", requested=None)
    assert_source_metadata(cached, cached=True, counts={"portfolio": 1, "stoplosses": 2, "open_orders": 1})
    focused = audit(kernel, refresh=False, orderbook_id="1001", compact=True)
    assert_monitor_only(focused, scope="INSTRUMENT", requested=["1001"])
    assert focused["scoped_complete"] is True
    assert broker.calls == Counter({name: 2 for name in SOURCES})


def test_monitoring_cache_miss_still_cannot_earn_fresh_account_eligibility(kernel):
    broker, _context = prepared(kernel)
    result = audit(kernel, refresh=False)
    assert_monitor_only(result, scope="ACCOUNT", requested=None)
    assert result["scoped_complete"] is result["scoped_governance_complete"] is True
    assert_source_metadata(result, cached=False, counts={"portfolio": 1, "stoplosses": 2, "open_orders": 1})
    assert broker.calls == Counter({name: 1 for name in SOURCES})


@pytest.mark.parametrize("focused", [False, True])
@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("refresh", [False, True])
def test_expired_tenant_cannot_use_recent_caches_as_audit_evidence(kernel, focused, compact, refresh):
    broker, context = prepared(kernel)
    assert audit(kernel)["complete"] is True
    snapshot = context.account_snapshots[ACCOUNT]
    assert all(kernel.cached_at_is_fresh(getattr(snapshot, field)) for field in STAMP_FIELDS.values())
    kernel.mark_tenant_session_auth_expired(context.session_id, RuntimeError("Synthetic 401 Unauthorized"))
    options = {"refresh": refresh, "compact": compact}
    if focused:
        options["orderbook_id"] = "1001"
    with pytest.raises(RuntimeError, match="authentication is expired"):
        audit(kernel, context=context, **options)
    response = kernel.handle_mcp_tool_call(TOOL, {"account_id": ACCOUNT, **options})
    assert response["ok"] is False
    assert "result" not in response
    assert "authentication is expired" in response["error"]
    assert broker.calls == Counter({name: 1 for name in SOURCES})
    assert context.auth_valid is False
    assert context.session_id in kernel.live_refresh_auth_blocked_sessions


def test_expired_monitoring_cache_refetches_instead_of_reporting_old_holdings(kernel):
    broker, context = prepared(kernel)
    audit(kernel)
    snapshot = context.account_snapshots[ACCOUNT]
    for field in STAMP_FIELDS.values():
        setattr(snapshot, field, datetime.now(timezone.utc) - timedelta(seconds=30))
    broker.portfolio["withOrderbook"][0]["volume"]["value"] = 12
    result = audit(kernel, refresh=False)
    assert broker.calls == Counter({name: 2 for name in SOURCES})
    assert canonical_rows(result)["1001"]["holding"] == 12
    assert result["scoped_complete"] is False
    assert_source_metadata(result, cached=False, counts={"portfolio": 1, "stoplosses": 2, "open_orders": 1})
    assert_monitor_only(result, scope="ACCOUNT", requested=None)


@pytest.mark.parametrize("payload", [{"withOrderbook": []}, {"withoutOrderbook": []}, {"withOrderbook": [], "withoutOrderbook": []}])
def test_verified_empty_portfolio_is_cacheable(kernel, payload):
    broker = SyntheticBroker()
    broker.portfolio = payload
    context = attach(kernel, broker)
    first = audit(kernel)
    cached = audit(kernel, refresh=False)
    assert first["complete"] is True
    assert cached["scoped_complete"] is True
    assert canonical_rows(cached) == {}
    assert context.account_snapshots[ACCOUNT].portfolio_data == payload
    assert_source_metadata(cached, cached=True, counts={name: 0 for name in SOURCES})
    assert broker.calls == Counter({name: 1 for name in SOURCES})
    assert_monitor_only(cached, scope="ACCOUNT", requested=None)


def test_placeholder_portfolio_snapshot_does_not_mask_a_cold_broker_read(kernel):
    broker = SyntheticBroker([position()])
    context = attach(kernel, broker)
    kernel.update_tenant_account_snapshot(context, ACCOUNT, portfolio_data={})
    result = audit(kernel, refresh=False)
    assert canonical_rows(result)["1001"]["holding"] == 10
    assert result["sources"]["portfolio"]["from_cache"] is False
    assert broker.calls == Counter({name: 1 for name in SOURCES})


@pytest.mark.parametrize("payload", [[], {"orders": []}, {"buyOrders": [], "sellOrders": []}, {"accounts": []},
                                     {"accounts": [{"id": ACCOUNT, "orders": []}]},
                                     {"accounts": [{"id": ACCOUNT, "buyOrders": [], "sellOrders": []}]},
                                     {"orders": [], "accounts": []},
                                     {"accounts": [{"id": ACCOUNT, "fundOrders": []}]}])
def test_supported_empty_order_envelopes_are_cacheable(kernel, payload):
    broker = SyntheticBroker()
    broker.orders = payload
    attach(kernel, broker)
    assert audit(kernel)["complete"] is True
    cached = audit(kernel, refresh=False)
    assert cached["scoped_complete"] is True
    assert cached["open_order_count"] == 0
    assert_source_metadata(cached, cached=True, counts={name: 0 for name in SOURCES})
    assert broker.calls == Counter({name: 1 for name in SOURCES})


@pytest.mark.parametrize("payload", [
    {}, {"message": "Synthetic unknown envelope"},
    {"error": "Synthetic provider failure", "orders": []},
    {"errors": ["Synthetic provider failure"], "orders": []},
    {"orders": None}, {"orders": {}}, {"orders": "invalid"}, {"orders": [None]},
    {"buyOrders": {"id": "not-an-array"}}, {"sellOrders": ["not-an-object"]},
    {"accounts": {}}, {"accounts": None}, {"accounts": [None]},
    {"accounts": [{"id": ACCOUNT, "orders": {}}]},
    {"accounts": [{"id": ACCOUNT, "buyOrders": [None]}]},
    {"accounts": [{}]}, {"accounts": [{"id": ACCOUNT}]},
    {"accounts": [{"id": ACCOUNT, "message": "Synthetic missing order collections"}]},
    {"accounts": [{"id": ACCOUNT, "error": "Synthetic account error", "orders": []}]},
    {"accounts": [{"id": ACCOUNT, "errors": ["Synthetic account error"], "buyOrders": []}]},
    {"orders": [], "accounts": [{"id": ACCOUNT, "error": "Synthetic account error"}]},
    {"accounts": [{"id": ACCOUNT, "orders": []}, {"id": "synthetic-account-b"}]},
    [None], ["not-an-object"],
])
def test_malformed_order_envelopes_invalidate_cache_and_retry_without_stale_orders(kernel, payload):
    broker, context = prepared(kernel)
    audit(kernel)
    broker.orders = payload
    with pytest.raises(RuntimeError, match="[Oo]pen-order"):
        audit(kernel)
    snapshot = context.account_snapshots[ACCOUNT]
    assert snapshot.open_orders_refreshed_at is None
    assert snapshot.open_orders_payload is None
    broker.orders = {"buyOrders": [], "sellOrders": []}
    retry = audit(kernel, refresh=False)
    assert retry["open_order_count"] == 0
    assert canonical_rows(retry)["1001"]["open_buy_volume"] == 0
    assert retry["sources"]["open_orders"]["from_cache"] is False
    assert retry["scoped_complete"] is False
    assert broker.calls == Counter({"portfolio": 2, "stoplosses": 2, "open_orders": 3})


def test_zero_holdings_retains_buy_stop_orphan_sell_and_regular_order_exposure(kernel):
    broker = SyntheticBroker([], [stop("2001", side="BUY", volume=2), stop("2002", volume=4), stop("2999", side="BUY")],
                             [order("2003", volume=5), order("2004", status="CANCELLED")])
    attach(kernel, broker)
    result = audit(kernel, orderbook_ids=["2001", "2002", "2003", "2004"])
    rows = canonical_rows(result)
    assert set(rows) == {"2001", "2002", "2003"}
    assert all(row["holding"] == 0 for row in rows.values())
    assert rows["2001"]["active_buy_volume"] == 2 and rows["2001"]["active_buy_count"] == 1
    assert rows["2002"]["active_sell_volume"] == 4 and rows["2002"]["active_sell_count"] == 1
    assert rows["2002"]["active_sell_rows"] == [{"stop_loss_id": stop("2002")["id"], "antal": 4}]
    assert rows["2003"]["open_buy_volume"] == 5 and rows["2003"]["open_buy_count"] == 1
    assert result["position_strategy"]["not_found_orderbook_ids"] == ["2004"]
    assert result["scoped_complete"] is False
    cached = audit(kernel, orderbook_ids=["2001", "2002", "2003"], refresh=False)
    assert canonical_rows(cached) == rows
    assert_source_metadata(cached, cached=True, counts={"portfolio": 0, "stoplosses": 3, "open_orders": 2},
                           returned={"portfolio": 0, "stoplosses": 2, "open_orders": 1})
    assert broker.calls == Counter({name: 1 for name in SOURCES})


@pytest.mark.parametrize("registry_kind", ["position", "stoploss"])
@pytest.mark.parametrize("focused", [False, True])
def test_corrupt_registry_with_empty_exposure_never_passes(kernel, registry_kind, focused):
    broker = SyntheticBroker()
    attach(kernel, broker)
    path = getattr(kernel, f"{registry_kind}_strategy_registry_path")
    path.write_text("{not-json", encoding="utf-8")
    registry_class = PositionStrategyRegistry if registry_kind == "position" else StopLossStrategyRegistry
    setattr(kernel, f"{registry_kind}_strategy_registry", registry_class(path))
    result = audit(kernel, **({"orderbook_id": "1001"} if focused else {}))
    assert result["complete"] is result["scoped_complete"] is result["governance_complete"] is False
    assert result["review_required"] is True
    assert result[f"{registry_kind}_strategy"]["registry"]["available"] is False
    assert path.read_text(encoding="utf-8") == "{not-json"


def test_account_and_tenant_scoping_keep_broker_data_and_caches_separate(kernel):
    second_account, third_account = "synthetic-account-b", "synthetic-account-c"
    first_broker = SyntheticBroker([position(), position(account=second_account, volume=20)],
                                   [stop(), stop(account=second_account, volume=20)],
                                   [order(), order(account=second_account, volume=6)])
    first = attach(kernel, first_broker, accounts=(ACCOUNT, second_account), label="Synthetic first")
    seed_metadata(kernel, first_broker, first)
    seed_metadata(kernel, first_broker, first, account=second_account)
    second_broker = SyntheticBroker([position(account=third_account, volume=30)],
                                    [stop(account=third_account, volume=30)],
                                    [order(account=third_account, volume=9)])
    second = attach(kernel, second_broker, accounts=(third_account,), label="Synthetic second", activate=False)
    seed_metadata(kernel, second_broker, second, account=third_account)
    original = (kernel.active_session_id, kernel.selected_account_id, kernel.avanza)
    results = [audit(kernel, account=account, context=context, orderbook_id="1001", refresh=False)
               for account, context in ((ACCOUNT, first), (second_account, first), (third_account, second))]
    for result, account, context, holding, pending in zip(results, (ACCOUNT, second_account, third_account),
                                                        (first, first, second), (10, 20, 30), (3, 6, 9)):
        assert result["account_id"] == account
        assert result["tenant_session_id"] == context.session_id
        row = canonical_rows(result)["1001"]
        assert row["account_id"] == account and row["holding"] == holding
        assert row["active_sell_volume"] == holding
        assert row["open_buy_volume"] == pending
        assert result["scoped_complete"] is True
        assert all(source["account_row_count"] == 1 for source in result["sources"].values())
    assert (kernel.active_session_id, kernel.selected_account_id, kernel.avanza) == original
    assert first.account_snapshots[ACCOUNT] is not first.account_snapshots[second_account]
    assert first.account_snapshots[ACCOUNT] is not second.account_snapshots[third_account]
    assert first_broker.calls == Counter({name: 2 for name in SOURCES})
    assert second_broker.calls == Counter({name: 1 for name in SOURCES})
    again = audit(kernel, context=first, orderbook_id="1001", refresh=False)
    assert canonical_rows(again)["1001"]["holding"] == 10
    assert first_broker.calls == Counter({name: 2 for name in SOURCES})
    assert kernel.paper_mode_enabled is True and kernel.live_trading_allowed_for_session is False


def test_all_read_variants_leave_registry_bytes_and_mtimes_unchanged(kernel, monkeypatch):
    broker, _context = prepared(kernel, books=("1001", "1002"))
    paths = (kernel.position_strategy_registry_path, kernel.stoploss_strategy_registry_path)
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}

    def reject_write():
        pytest.fail("Read-only audit attempted to persist registry metadata")

    monkeypatch.setattr(kernel.position_strategy_registry, "_save_locked", reject_write)
    monkeypatch.setattr(kernel.stoploss_strategy_registry, "_save_locked", reject_write)
    broker.portfolio["withOrderbook"][0]["volume"]["value"] = 12
    for options in ({}, {"compact": True}, {"orderbook_id": "1001"}, {"orderbook_id": "1002", "compact": True},
                    {"refresh": False}, {"refresh": False, "compact": True}, {"orderbook_id": "999999"}):
        audit(kernel, **options)
        assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths} == before


def test_empty_reads_do_not_create_registry_files(kernel):
    attach(kernel, SyntheticBroker())
    paths = (kernel.position_strategy_registry_path, kernel.stoploss_strategy_registry_path)
    assert all(not path.exists() for path in paths)
    audit(kernel)
    audit(kernel, refresh=False, compact=True)
    audit(kernel, orderbook_id="1001")
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize("drift", ["holding", "buy_stop", "sell_under", "sell_over", "regular_order", "stop_trigger"])
def test_compact_focused_audit_preserves_each_selected_safety_finding(kernel, drift):
    broker, _context = prepared(kernel, books=("1001", "1002"))
    if drift == "holding":
        broker.portfolio["withOrderbook"][0]["volume"]["value"] = 11
    elif drift == "regular_order":
        broker.orders["orders"][0]["volume"] = 4
    elif drift == "stop_trigger":
        broker.stops[1]["trigger"]["value"] = 96
    else:
        broker.stops[0 if drift == "buy_stop" else 1]["order"]["volume"] = {
            "buy_stop": 3, "sell_under": 9, "sell_over": 11,
        }[drift]
    full = audit(kernel)
    focused = audit(kernel, orderbook_id="1001", compact=True)
    full_row = canonical_rows(full)["1001"]
    focused_row = canonical_rows(focused)["1001"]
    expected = dict(full_row)
    if not expected["position_strategy_mismatches"]:
        expected.pop("recorded_live_state", None)
    assert focused_row == expected
    assert focused["scoped_complete"] is False
    assert focused["position_strategy"]["mismatched_orderbook_ids"] == (["1001"] if drift != "stop_trigger" else [])
    if drift == "stop_trigger":
        assert focused["stoploss_strategy"]["mismatched_stop_loss_ids"] == [broker.stops[1]["id"]]
    else:
        assert focused_row["recorded_live_state"] == full_row["recorded_live_state"]
    if drift in {"sell_under", "sell_over"}:
        assert focused["position_strategy"]["strategy_target_coverage_mismatch_orderbook_ids"] == ["1001"]
    assert broker.calls == Counter({name: 2 for name in SOURCES})


def test_compact_keeps_selected_error_rows_and_identifier_lists(kernel):
    broker, _context = prepared(kernel, books=("1001", "1002"))
    broker.stops.append(stop(status="ERROR", suffix="-error"))
    broker.orders["orders"].append(order(status="REJECTED", suffix="-failed"))
    full = audit(kernel, orderbook_id="1001")
    compact = audit(kernel, orderbook_id="1001", compact=True)
    assert compact["stop_errors"] == full["stop_errors"]
    assert compact["order_errors"] == full["order_errors"]
    assert compact["stop_error_count"] == compact["order_error_count"] == 1
    assert compact["stop_errors"][0]["stop_loss_id"] == broker.stops[-1]["id"]
    assert compact["order_errors"][0]["order_id"] == broker.orders["orders"][-1]["orderId"]
    assert compact["scoped_complete"] is compact["scoped_governance_complete"] is False
    for key, value in full["position_strategy"].items():
        if key.endswith("orderbook_ids"):
            assert compact["position_strategy"][key] == value
    assert compact["stoploss_strategy"] == full["stoploss_strategy"]


@pytest.mark.parametrize("compact", [False, True])
def test_reassigned_stop_id_cannot_disappear_from_original_instrument_audit(kernel, compact):
    broker, _context = prepared(kernel, books=("1001", "1002"))
    rebound = broker.stops[1]
    original_stop_id = rebound["id"]
    rebound["orderbook"] = {"id": "1002", "name": "Synthetic company 1002"}
    full = audit(kernel)
    selected = audit(kernel, orderbook_id="1001", compact=compact)
    assert selected["scoped_complete"] is selected["scoped_governance_complete"] is False
    assert_monitor_only(selected, scope="INSTRUMENT", requested=["1001"])
    assert set(canonical_rows(selected)) == {"1001"}
    assert canonical_rows(selected)["1001"]["active_sell_volume"] == 0
    assert selected["stoploss_strategy"]["complete"] is False
    assert selected["stoploss_strategy"]["row_count"] == 2
    assert selected["stoploss_strategy"]["mismatched_stop_loss_ids"] == [original_stop_id]
    assert selected["stoploss_strategy"]["mismatched_stop_loss_ids"] == full["stoploss_strategy"]["mismatched_stop_loss_ids"]
    assert selected["sources"]["stoplosses"]["account_row_count"] == 4
    assert selected["sources"]["stoplosses"]["returned_row_count"] == 1
    assert kernel.stoploss_strategy_registry.lookup(ACCOUNT, original_stop_id)["orderbook_id"] == "1001"
    assert broker.calls == Counter({name: 2 for name in SOURCES})


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("refresh", [False, True])
def test_equivalent_buy_replacement_cannot_hide_original_rebound_error_stop(kernel, compact, refresh):
    broker, context = prepared(kernel, books=("1001", "1002"))
    original = broker.stops[0]
    original_id = original["id"]
    original["orderbook"] = {"id": "1002", "name": "Synthetic company 1002"}
    original["status"] = "ERROR"
    replacement = stop(side="BUY", volume=2, suffix="-replacement")
    broker.stops.append(replacement)
    kernel.stoploss_strategy_registry.register_existing(
        stop_loss_mcp_dict(replacement),
        strategy_intent="CORE_RESTORATION",
        strategy_reason="Exact synthetic replacement review.",
        tenant_session_id=context.session_id, source="offline_test",
    )
    paths = (kernel.position_strategy_registry_path, kernel.stoploss_strategy_registry_path)
    before = {path: path.read_bytes() for path in paths}
    full = audit(kernel)
    selected = audit(kernel, orderbook_id="1001", compact=compact, refresh=refresh)
    assert set(canonical_rows(selected)) == {"1001"}
    row = canonical_rows(selected)["1001"]
    assert row["active_buy_volume"] == 2 and row["active_buy_count"] == 1
    assert row["position_strategy_mismatches"] == []
    assert selected["position_strategy"]["complete"] is True
    assert selected["stoploss_strategy"]["complete"] is True
    assert selected["stop_error_count"] == 1
    assert selected["stop_errors"] == full["stop_errors"]
    error = selected["stop_errors"][0]
    assert error["stop_loss_id"] == original_id
    assert error["status"] == "ERROR" and error["side"] == "BUY"
    assert error["orderbook_id"] == "1002" and error["account_id"] == ACCOUNT
    assert "orderbook_id" in error["strategy_metadata_mismatches"]
    assert selected["scoped_complete"] is selected["scoped_governance_complete"] is False
    assert selected["review_required"] is True
    assert_monitor_only(selected, scope="INSTRUMENT", requested=["1001"])
    assert selected["sources"]["stoplosses"]["returned_row_count"] == 2
    assert selected["sources"]["stoplosses"]["account_row_count"] == 5
    assert broker.calls == Counter({name: 2 if refresh else 1 for name in SOURCES})
    assert {path: path.read_bytes() for path in paths} == before


def test_compact_keeps_expired_protection_evidence_and_missing_plan_findings(kernel):
    broker = SyntheticBroker([position(), position("1002")])
    context = attach(kernel, broker)
    seed_metadata(kernel, broker, context)
    path = kernel.position_strategy_registry_path
    payload = json.loads(path.read_text(encoding="utf-8"))
    plans = payload["accounts"][ACCOUNT]["positions"]
    plans["1001"]["no_stop_exception_evidence"]["valid_until"] = "2026-01-02T00:00:00+00:00"
    del plans["1002"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    kernel.position_strategy_registry = PositionStrategyRegistry(path)
    before = path.read_bytes()
    full = audit(kernel)
    compact = audit(kernel, orderbook_ids=["1001", "1002"], compact=True)
    for book, row in canonical_rows(full).items():
        expected = dict(row)
        expected.pop("recorded_live_state", None)
        assert canonical_rows(compact)[book] == expected
    assert compact["scoped_complete"] is False
    assert compact["position_strategy"]["protection_invalid_orderbook_ids"] == ["1001"]
    assert compact["position_strategy"]["missing_orderbook_ids"] == ["1002"]
    assert compact["position_strategy"]["no_stop_exception_evidence_incomplete_orderbook_ids"] == ["1001"]
    assert compact["event_protection_screen"] == full["event_protection_screen"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("position_count", [100, 200])
def test_synthetic_large_audit_payload_reduction_keeps_findings_and_read_counts(kernel, position_count):
    books = tuple(str(10000 + index) for index in range(position_count))
    broker, _context = prepared(kernel, books=books)
    broker.portfolio["withOrderbook"][0]["volume"]["value"] = 11
    full = audit(kernel)
    compact = audit(kernel, compact=True)
    focused = audit(kernel, orderbook_id=books[0])
    focused_compact = audit(kernel, orderbook_id=books[0], compact=True, refresh=False)
    assert broker.calls == Counter({name: 3 for name in SOURCES})
    for result in (full, compact, focused, focused_compact):
        assert result["scoped_complete"] is False
        assert result["position_strategy"]["mismatched_orderbook_ids"] == [books[0]]
        assert result["position_strategy"]["unresolved_mismatch_count"] == 1
    assert canonical_rows(focused_compact)[books[0]] == canonical_rows(focused)[books[0]] == canonical_rows(full)[books[0]]
    for book, row in canonical_rows(full).items():
        expected = dict(row)
        if not row["position_strategy_mismatches"]:
            expected.pop("recorded_live_state", None)
        assert canonical_rows(compact)[book] == expected
    assert compact["stoploss_strategy"] == full["stoploss_strategy"]
    assert compact["event_protection_screen"] == full["event_protection_screen"]
    assert "zero_sell_material_positions" not in compact["position_strategy"]
    coverage = compact["position_strategy"]["broker_sell_protection"]
    assert not any(isinstance(value, list) for value in coverage.values())
    for key, value in full["position_strategy"]["broker_sell_protection"].items():
        if not isinstance(value, list):
            assert coverage[key] == value
    sizes = {name: len(json.dumps(result, separators=(",", ":"), sort_keys=True).encode("utf-8"))
             for name, result in (("full", full), ("compact", compact), ("focused", focused), ("focused_compact", focused_compact))}
    assert sizes["compact"] < sizes["full"] * 0.85
    assert sizes["focused"] < sizes["full"] * 0.10
    assert sizes["focused_compact"] < sizes["focused"]
    print(f"synthetic_audit_bytes positions={position_count} {json.dumps(sizes, sort_keys=True)} broker_calls={dict(broker.calls)}")
