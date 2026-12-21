"""Synthetic, read-only registry and campaign proposal reviews."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from urllib.error import HTTPError

import pytest

from avanza_mcp.mcp.catalog import REVIEW_BOOK_LIMIT
from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint
from avanza_mcp.review_registry import review_registry, validate_registry_actions, verify_registry_review
from tests.test_cli import frozen_campaign_case, isolate_runtime_files, position_lifecycle
from tests.test_position_strategy_audit import ACCOUNT, SyntheticBroker, attach, kernel, order

REGISTER = "avanza_position_strategy_register_batch"
BASELINE = "avanza_position_campaign_baseline_register"
RECONCILE = "avanza_position_strategy_reconcile_campaign"
SCOPE = {"tenant_session_id": "synthetic", "account_id": ACCOUNT}
PAIR = ("synthetic", ACCOUNT)


@pytest.fixture(autouse=True)
def campaign_clock(monkeypatch):
    """Keep the original plan, native rows and repeated checks on one broker-local day."""
    class Clock(datetime):
        instant = datetime(2026, 3, 10, 12, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            cls.instant += timedelta(microseconds=1)
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    for module in ("tests.test_cli", "avanza_mcp.core.bridge", "avanza_mcp.core.sessions", "avanza_mcp.core.snapshots",
                   "avanza_mcp.position_strategy_registry", "avanza_mcp.stoploss_strategy_registry", "avanza_mcp.review_registry"):
        monkeypatch.setattr(module + ".datetime", Clock)
    return Clock


def action(tool=BASELINE, *, book="book", ident="proposal", scope=SCOPE, **extra):
    if tool == RECONCILE:
        args = {"orderbook_id": book, "execution_ids": [], "protection_reason": "Synthetic", "next_gate": "Review"}
    else:
        args = {"items": [{"orderbook_id": book, "frozen_core_floor_pct": 0.5, "approval_source_id": "synthetic"}]}
    return {"id": ident, "tool": tool, "arguments": {**scope, **args, **extra}}


def review(app, *actions):
    scope = {k: actions[0]["arguments"][k] for k in SCOPE}
    return app.execute_mcp_tool("avanza_review_registry", {**scope, "registry_actions": list(actions)})


def files(app):
    paths = (app.position_strategy_registry.path, app.stoploss_strategy_registry.path)
    return [(path.read_bytes(), path.stat().st_mtime_ns) if path.exists() else None for path in paths]


def test_scope_and_orderbook_uniqueness_across_operations():
    actions = [action(book=23), action(RECONCILE, book="12", ident="other")]
    assert validate_registry_actions(actions, scope=PAIR, books={"12", "23", "34"}) == ["12", "23"]
    for invalid in ([], {}, [None], [action(tenant_session_id="other")], [action(account_id="other")],
                    [action(book=True)], [action(book=" book")], [action(book="*")], [action(ident="")],
                    [action(), action(book="different")], [action(book=23), action(RECONCILE, book="23", ident="other")],
                    [action(), {**action(), "confirm": False}], [action("avanza_order_set")], [action([])],
                    [action(book=str(i), ident=str(i)) for i in range(REVIEW_BOOK_LIMIT + 1)]):
        with pytest.raises(ValueError):
            validate_registry_actions(invalid, scope=PAIR)
    with pytest.raises(ValueError, match="orderbook_id"):
        validate_registry_actions(actions, scope=PAIR, books={"12"})
    first = action()
    first["arguments"]["items"].append({**first["arguments"]["items"][0], "approval_source_id": "other"})
    with pytest.raises(ValueError, match="one change"):
        validate_registry_actions([first], scope=PAIR)
    many = [action(book=str(i))["arguments"]["items"][0] for i in range(REVIEW_BOOK_LIMIT)]
    with pytest.raises(ValueError, match="entire request"):
        validate_registry_actions([action(items=many), action(ident="other")], scope=PAIR)


def test_every_action_is_checked_before_any_native_read(kernel):
    broker = SyntheticBroker()
    scope = {**SCOPE, "tenant_session_id": attach(kernel, broker).session_id}
    original = files(kernel)
    for field, value in (("confirm", False), ("confirm", True), ("session_id", scope["tenant_session_id"]),
                         ("expected_fingerprint", "a" * 64), ("prune_stale", False), ("native_proof", {})):
        bad = action(RECONCILE, scope=scope, ident="bad", book="other", **{field: value})
        result = review(kernel, action(scope=scope), bad)
        assert result["status"] == "BLOCKED" and result["blockers"] == ["REGISTRY_INVALID_PROPOSAL"]
        finding, = result["findings"]
        assert finding["id"] == "bad" and finding["field"].endswith(field) and finding["next_step"]
        assert "registry_fingerprint" not in result
    for args in ({"describe": REGISTER, "registry_actions": []}, {"describe": "avanza_order_delete"},
                 {"describe": BASELINE, "session_id": scope["tenant_session_id"]}, {"registry_actions": []}):
        assert review_registry(kernel, {**scope, **args})["status"] == "BLOCKED"
    assert not broker.calls and files(kernel) == original


def test_description_and_required_fields_follow_catalog(position_lifecycle):
    app, _, scope, plan, _ = position_lifecycle
    pair = tuple(scope.values())
    for proposal in (action(REGISTER, scope=scope, items=[plan]), action(BASELINE, scope=scope), action(RECONCILE, scope=scope)):
        described = review_registry(app, {**scope, "describe": proposal["tool"]})
        assert described["status"] == "SCHEMA" and not described["trade_authority"]
        schema = described["schema"]
        assert set(schema["disallowed"]) == {"session_id", "confirm", "expected_fingerprint", "prune_stale"}
        assert not set(schema["disallowed"]) & set(schema["optional"] + schema["required"])
        for field in schema["required"]:
            bad = deepcopy(proposal)
            del bad["arguments"][field]
            with pytest.raises(ValueError, match=field):
                validate_registry_actions([bad], scope=pair)
        if proposal["tool"] == REGISTER:
            nested = schema["nested"]
            assert "order_book_id" in nested["items[]"]["required"]
            assert "decision_at" in nested["items[].pending_protection"]["required"]
            assert "holding" in nested["items[].campaign_transition.pre_fingerprint"]["required"]
            for field in nested["items[]"]["required"]:
                incomplete = {k: v for k, v in plan.items() if k != field}
                with pytest.raises(ValueError, match=field):
                    validate_registry_actions([action(REGISTER, scope=scope, items=[incomplete])], scope=pair)


def test_closed_nested_evidence_and_native_types(position_lifecycle):
    _, _, scope, plan, _ = position_lifecycle
    pair = tuple(scope.values())
    pending = {"target_sell_antal": 2, "retained_core_antal": 8, "evidence_source_ids": ["test"],
               "decision_at": "2026-01-02T00:00:00Z", "next_review_at": "2099-01-02T00:00:00Z"}
    post = position_strategy_live_fingerprint({**plan, "account_id": scope["account_id"], "orderbook_id": "book"})
    transition = {"transition_id": "step", "source_transaction_id": "sale", "source_transaction_at": "2026-01-01",
                  "source_antal": 1, "pre_fingerprint": {**post, "holding": 11}, "post_fingerprint": post,
                  "stop_terminal_cause": "UNKNOWN", "evidence_source_ids": ["sale"]}

    def check(**updates):
        return validate_registry_actions([action(REGISTER, items=[{**plan, **updates}], scope=scope)], scope=pair)

    assert check(pending_protection=pending) == check(campaign_transition=transition) == ["book"]
    for change in ({"orderbook_id": "book"}, {"holding": float("nan")}, {"holding": True}, {"holding": -1},
                   {"open_buy_count": 0.5}, {"active_sell_count": 1}, {"priority": "F"}, {"instrument": ""},
                   {"protection_classification": "NON_STOP_ELIGIBLE"}, {"protection_classification": "NAMED_EXCEPTION"},
                   {"protection_classification": "CALIBRATED_STOP_PROFIT_LADDER"},
                   {"pending_protection": pending, "retained_core_antal": 8},
                   {"pending_protection": {**pending, "next_review_at": "2029-01-01"}},
                   {"pending_protection": {**pending, "target_sell_antal": 0}},
                   {"pending_protection": {**pending, "evidence_source_ids": ["test", "test"]}},
                   {"pending_protection": {**pending, "confirm": False}},
                   {"campaign_transition": {**transition, "source_transactions": []}},
                   {"campaign_transition": {**transition, "post_fingerprint": {**post, "holding": 9}}},
                   {"campaign_transition": {**transition, "post_fingerprint": {**post, "account_id": "wrong"}}},
                   {"campaign_transition": {**transition, "pre_fingerprint": {**post, "confirm": True}}}):
        with pytest.raises(ValueError):
            check(**change)
    for row in (action(RECONCILE, execution_ids=["tx", "tx"]), action(RECONCILE, execution_ids=[True]),
                action(items=[]), action(items=[{"orderbook_id": "book", "frozen_core_floor_pct": 0.5}])):
        with pytest.raises(ValueError):
            validate_registry_actions([row], scope=PAIR)


def test_native_plan_preview_and_live_drift_are_read_only(position_lifecycle):
    app, broker, scope, plan, _ = position_lifecycle
    proposal = action(REGISTER, scope=scope, items=[plan])
    before = files(app)
    original = deepcopy(proposal)
    native = app.execute_mcp_tool(REGISTER, proposal["arguments"])
    result = review(app, proposal)
    assert native["dry_run"] and result["status"] == "VALIDATED"
    assert not any(result[k] for k in ("trade_authority", "broker_mutation", "registry_mutation", "governance_review_eligible"))
    assert result["registry_fingerprint"] == review(app, proposal)["registry_fingerprint"]
    assert "thesis" not in json.dumps(result) and "position_strategy" not in result
    assert proposal == original
    broker.positions[0]["volume"]["value"] += 1
    blocked = review(app, proposal)
    assert blocked["status"] == "BLOCKED" and blocked["findings"][0]["field"].endswith("holding")
    assert files(app) == before


def test_native_repricing_invalidates_batch_review_without_quantity_drift(position_lifecycle):
    app, broker, scope, plan, _ = position_lifecycle
    row = order(book="book", account=scope["account_id"])
    broker.orders["orders"] = [row]
    proposal = action(REGISTER, scope=scope, items=[{**plan, "open_buy_count": 1, "open_buy_volume": row["volume"]}])
    original = review(app, proposal)
    row["price"] += 1
    changed = review(app, proposal)
    assert changed["actions_digest"] == original["actions_digest"]
    assert changed["registry_fingerprint"] != original["registry_fingerprint"]


def test_campaign_baseline_native_token_and_immutable_report(position_lifecycle):
    app, broker, scope, _, _ = position_lifecycle
    proposal = action(scope=scope)
    before = files(app)
    token = app.execute_mcp_tool(BASELINE, proposal["arguments"])["fingerprint"]
    result = review(app, proposal)
    finding, = result["findings"]
    assert finding["preview_fingerprint"] == token and finding["native_fingerprint"]
    checked = verify_registry_review(result, [proposal], scope=tuple(scope.values()))
    assert checked == review(app, proposal)["registry_fingerprint"]
    for change in ({"findings": []}, {"trade_authority": True}, {"status": "BLOCKED"},
                   {"actions_digest": "f" * 64}, {"registry_fingerprint": "f" * 64},
                   {"findings": [{**result["findings"][0], "preview_fingerprint": "f" * 64}]}):
        with pytest.raises(ValueError):
            verify_registry_review({**result, **change}, [proposal], scope=tuple(scope.values()))
    with pytest.raises(ValueError):
        verify_registry_review(result, [{**proposal, "id": "different"}], scope=tuple(scope.values()))
    broker.positions[0]["volume"]["value"] += 1
    blocked = review(app, proposal)
    assert blocked["blockers"] == ["REGISTRY_BASELINE_REJECTED"] and "registry_fingerprint" not in blocked
    assert files(app) == before


def test_reconciliation_binds_booked_history_without_returning_it(frozen_campaign_case):
    app, broker, args, _ = frozen_campaign_case
    proposal = {"id": "replay", "tool": RECONCILE, "arguments": args}
    before = files(app)
    original = deepcopy((broker.positions, broker.stops, broker.orders, broker.tx))
    token = app.execute_mcp_tool(RECONCILE, args)["fingerprint"]
    result = review(app, proposal)
    assert result["findings"] == [{"tool": RECONCILE, "id": "replay", "preview_fingerprint": token}]
    assert result["registry_fingerprint"] == review(app, proposal)["registry_fingerprint"]
    assert not any(key in json.dumps(result) for key in ("posted-0", "verified_proof", "prior_plan"))
    invalid = {**proposal, "arguments": {**args, "execution_ids": []}}
    assert review(app, invalid)["blockers"] == ["REGISTRY_NATIVE_REJECTED"]
    assert review(app, action(scope={k: args[k] for k in SCOPE}))["blockers"] == ["REGISTRY_BASELINE_EXISTS"]
    assert files(app) == before and (broker.positions, broker.stops, broker.orders, broker.tx) == original


def test_native_errors_are_projected_but_auth_expiry_propagates(kernel):
    broker = SyntheticBroker()
    scope = {**SCOPE, "tenant_session_id": attach(kernel, broker).session_id}
    proposal = action(scope=scope)
    broker.failures["portfolio"] = ValueError("private broker payload")
    result = review(kernel, proposal)
    assert result["status"] == "BLOCKED" and "private broker payload" not in json.dumps(result)
    for failure in (HTTPError("https://invalid", 401, "Unauthorized", {}, None), ValueError("403 Forbidden")):
        broker.failures["portfolio"] = failure
        with pytest.raises(type(failure)) as caught:
            review_registry(kernel, {**scope, "registry_actions": [proposal]})
        assert caught.value is failure
