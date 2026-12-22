"""Synthetic on-demand reviews through both stdio profiles. Never submit broker actions."""

from copy import deepcopy
from datetime import timedelta
import json

import pytest

from avanza_mcp import cli, review_io
from avanza_mcp.mcp.proxy import mcp_tool_response
from avanza_mcp.mcp.server import mcp_tools_catalog
from avanza_mcp.review_action import ACTION_POLICIES
from avanza_mcp.review_contract import digest
from avanza_mcp.review_report import build_review
from tests.test_portfolio_review import Clock, NOW, make_review
from tests.test_position_strategy_audit import kernel
from tests.test_review_handoff import CAPTURE, CHECK, approval, call
from tests.test_review_report import SCOPE, manifest


@pytest.fixture
def action_case(kernel, tmp_path, monkeypatch):
    monkeypatch.setattr(review_io, "ROOT", tmp_path.resolve())
    monkeypatch.setattr(review_io, "datetime", Clock)
    policy = tmp_path / "INSTRUCTIONS"
    policy.mkdir()
    for name in ACTION_POLICIES:
        (policy / f"{name}.md").write_text(f"Synthetic private policy: {name}")
    broker, _, scope = make_review(kernel, monkeypatch)
    kernel.mcp_write_enabled = True
    kernel.paper_mode_enabled = False
    kernel.set_account_live_authorization(True, account_id=scope["account_id"])
    return broker, {**scope, "review_mode": "operational"}


def order_request(kernel, monkeypatch, scope, book="1001"):
    pinned = call(kernel, monkeypatch, CAPTURE, {**scope, "pin_capture": True}, restricted=False)
    proposal = {
        "analyst_model": "google-vertex/gemini-4-neon:high", "constraints": ["Exact fixture scope"],
        "preconditions": ["Check the live quote"], "unresolved_risks": [],
        "decisions": [{"orderbook_id": book, "disposition": "ACTION_PREPARED", "reason": "Fixture request",
                       "next_gate": "Check funding and permission", "actions": [{
                           "id": "place", "tool": "avanza_order_set", "arguments": {
                               **SCOPE, "order_book_id": book, "order_type": "buy", "volume": 1,
                               "price": 10, "condition": "normal", "valid_until": "2026-03-11",
                           },
                       }]}],
    }
    return {**scope, "action_review": {"capture_ref": pinned["capture_ref"], "orderbook_ids": [book],
                                     "request": "Place the specified synthetic order.", "proposal": proposal}}


def test_scoped_review_pins_context_and_rechecks_without_governance_inputs(kernel, action_case, monkeypatch, tmp_path, capsys):
    broker, scope = action_case
    event_log = []
    monkeypatch.setattr(kernel, "record_event", lambda *a: event_log.append(a))
    args = order_request(kernel, monkeypatch, scope)
    action = args["action_review"]
    original = deepcopy(args)
    capture = json.loads((tmp_path / action["capture_ref"]["file"]).read_bytes())
    assert len(capture["rows"]) == 2
    before = broker.calls.copy()
    result = call(kernel, monkeypatch, CHECK, args, restricted=False)
    assert result["status"] == "READY_FOR_REVIEW" and result["action_category"] == "broker"
    assert not result["review_accepted"] and not result["consultation_only"]
    assert result["local_rechecked"] and result["native_rechecked_at"]
    assert set(result["governance_blockers"]) == {"OPERATIONAL_REVIEW_ONLY", "LIVE_AUTHORIZATION_PRESENT"}
    assert all(broker.calls[s] == count + 1 for s, count in before.items())
    validation = result["validation_arguments"]
    ref = validation["handoff"]
    task = result["advisor_task"]
    assert task["agent"] == "advisor" and ref["file"] in task["task"] and ref["sha256"] in task["task"]
    assert action["capture_ref"]["file"] in task["task"]
    # A mounted OMP tool clips any line after column 768, even for small results.
    text = mcp_tool_response({"ok": True, "tool": CHECK, "result": result})["content"][0]["text"]
    visible = json.loads("\n".join(line[:768] for line in text.splitlines()))["result"]
    assert visible["advisor_task"] == task and visible["validation_arguments"] == validation
    handoff = tmp_path / ref["file"]
    assert not handoff.stat().st_mode & 0o077
    request = json.loads(handoff.read_bytes())
    packet = request["packet"]
    assert packet["action_review"]["request"] == action["request"]
    assert packet["decisions"] == original["action_review"]["proposal"]["decisions"]
    assert packet["review_mode"] == "operational" and packet["revision"] == 1
    assert set(packet["action_review"]["policy_sha256"]) == set(ACTION_POLICIES)
    assert result["packet_digest"] == digest(packet)
    assert action["request"] not in json.dumps(event_log) and "Fixture request" not in json.dumps(event_log)
    assert "Synthetic private policy" not in handoff.read_text()

    independent = call(kernel, monkeypatch, CHECK, validation)
    assert independent["packet_digest"] == result["packet_digest"] and independent["local_rechecked"]
    assert "advisor_task" not in independent and not independent["review_accepted"]
    reviewed = {**validation, "verdict": approval(request)}
    done = call(kernel, monkeypatch, CHECK, reviewed, restricted=False)
    assert done["review_accepted"] and done["status"] == "APPROVED" and "advisor_task" not in done
    assert not any(done[field] for field in ("trade_authority", "broker_mutation", "registry_mutation",
                                            "governance_review_eligible", "reviewer_identity_verified"))
    assert kernel.account_live_trading_authorized(scope["account_id"]) and not kernel.paper_mode_enabled
    assert set(broker.calls) == {"portfolio", "stoplosses", "open_orders", "overview", "transactions"}

    # The coordinator's offline CLI and standard stdio use the same builder and recheck.
    for data, options in [(args, ["--output-dir", "output/replay"]), (reviewed, [])]:
        (tmp_path / "output/run.json").write_text(json.dumps(data))
        ns = cli.build_parser().parse_args(["review", "--input", "output/run.json", *options])
        ns.func(ns)
        checked = json.loads(capsys.readouterr().out)
        if options:
            assert checked["validation_arguments"]["handoff"]["sha256"] == ref["sha256"]
            assert checked["native_check_required"]
        else:
            assert checked["review_accepted"] and checked["packet_digest"] == result["packet_digest"]
        assert not checked["trade_authority"]

    # Missing historical inputs are still blockers on the ordinary portfolio path.
    strict = build_review(manifest({**SCOPE, "review_mode": "operational", "capture": capture}),
                          source_hashes={}, as_of=NOW)["accounts"][0]
    assert {"MASTER_UNAVAILABLE", "LOT_HISTORY_UNAVAILABLE", "mandate_missing", "schedule_missing"} <= set(strict["blockers"])
    assert "validation_request" not in strict


def test_cancel_and_replace_requires_exact_targets_and_new_verdict(kernel, action_case, monkeypatch, tmp_path):
    broker, scope = action_case
    args = order_request(kernel, monkeypatch, scope)
    review = args["action_review"]
    decision = review["proposal"]["decisions"][0]
    pending = next(stop for stop in broker.stops if stop["order"]["type"] == "BUY")
    stop = {"order_book_id": "1001", "trigger_type": "FOLLOW_DOWNWARDS", "trigger_value": 3,
            "trigger_value_type": "PERCENTAGE", "order_type": "buy", "order_price": 103,
            "order_price_type": "PERCENTAGE", "volume": 1, "valid_until": "2026-03-11", "order_valid_days": 1,
            "trigger_on_market_maker_quote": False, "short_selling_allowed": False,
            "strategy_intent": "CORE_RESTORATION", "strategy_reason": "Synthetic trailing order"}
    decision["actions"] = [
        {"id": "cancel", "tool": "avanza_stoploss_delete", "arguments": {
            **SCOPE, "stop_loss_id": pending["id"], "strategy_intent": "CORE_RESTORATION",
            "strategy_reason": "Exact synthetic stop review."}},
        {"id": "replace", "tool": "avanza_stoploss_set_batch", "arguments": {
            **SCOPE, "items": [stop, {**stop, "volume": 2}]}},
    ]
    before = deepcopy(broker.stops)
    first = call(kernel, monkeypatch, CHECK, args, restricted=False)
    validation = first["validation_arguments"]
    old = json.loads((tmp_path / validation["handoff"]["file"]).read_bytes())
    assert old["packet"]["decisions"] == [decision]
    verdict = {**approval(old), "result": "REVISE", "findings": ["Check the second stage"]}
    returned = call(kernel, monkeypatch, CHECK, {**validation, "verdict": verdict}, restricted=False)
    assert returned["status"] == "REVISE" and not returned["review_accepted"]
    review["previous_handoff"] = validation["handoff"]
    decision["actions"][1]["arguments"]["items"][1]["volume"] = 3
    revised = call(kernel, monkeypatch, CHECK, args, restricted=False)
    assert revised["material_changes"]["orderbook_ids"] == ["1001"]
    new = revised["validation_arguments"]
    changed = json.loads((tmp_path / new["handoff"]["file"]).read_bytes())
    assert changed["packet"]["revision"] == 2 and changed["previous"] == old["packet"]
    assert call(kernel, monkeypatch, CHECK, {**new, "verdict": approval(old)})["blockers"] == ["VERDICT_DIGEST_MISMATCH"]
    decision["actions"][0]["arguments"]["stop_loss_id"] = "foreign"
    invalid = call(kernel, monkeypatch, CHECK, args, restricted=False)
    assert invalid["status"] == "BLOCKED" and "advisor_task" not in invalid
    assert broker.stops == before


def test_existing_audit_gaps_allow_challenge_but_never_approval(kernel, action_case, monkeypatch, tmp_path):
    broker, scope = action_case
    # Even outside the requested book, a failed order remains part of the shared evidence.
    broker.orders["orders"][1]["status"] = "FAILED"
    args = order_request(kernel, monkeypatch, scope)
    result = call(kernel, monkeypatch, CHECK, args, restricted=False)
    assert result["status"] == "READY_FOR_CONSULTATION" and result["consultation_only"]
    assert "ORDER_FAILED" in result["blockers"] and result["advisor_task"]["agent"] == "advisor"
    validation = result["validation_arguments"]
    request = json.loads((tmp_path / validation["handoff"]["file"]).read_bytes())
    blocked = call(kernel, monkeypatch, CHECK, {**validation, "verdict": approval(request)}, restricted=False)
    assert blocked["status"] == "BLOCKED" and not blocked["review_accepted"] and not blocked["trade_authority"]
    assert "ORDER_FAILED" in blocked["blockers"] and "advisor_task" not in blocked


def test_action_scope_policy_capture_and_receipt_fail_closed(kernel, action_case, monkeypatch, tmp_path):
    broker, scope = action_case
    args = order_request(kernel, monkeypatch, scope)
    profile = next(t for t in mcp_tools_catalog(review_only=True) if t["name"] == CHECK)
    assert "action_review" not in json.dumps(profile)
    broker.calls.clear()
    assert call(kernel, monkeypatch, CHECK, args)["blockers"] == ["REVIEW_INPUT_INVALID"]
    for patch in ({"tenant_session_id": "other"}, {"account_id": "other"}, {"transactions_from": "2026-03-04"},
                  {"review_mode": "governance"}, {"verdict": {}}, {"confirm": True}, {"packet": {}}):
        denied = call(kernel, monkeypatch, CHECK, {**args, **patch}, restricted=False)
        assert denied["status"] == "BLOCKED" and "advisor_task" not in denied
    for changes in ({"orderbook_ids": ["1002"]}, {"orderbook_ids": ["1001", "1002"]},
                    {"orderbook_ids": ["1001", "1001"]}, {"request": ""}, {"master": {}}, {"capture_ref": {}}):
        denied = call(kernel, monkeypatch, CHECK, {**args, "action_review": {**args["action_review"], **changes}}, restricted=False)
        assert denied["status"] == "BLOCKED" and "advisor_task" not in denied
    for missing in ("volume", "price", "valid_until"):
        bad = deepcopy(args)
        del bad["action_review"]["proposal"]["decisions"][0]["actions"][0]["arguments"][missing]
        denied = call(kernel, monkeypatch, CHECK, bad, restricted=False)
        assert denied["issues"][0]["field"].endswith(missing) and not denied["review_accepted"]
    for bad_field in ({"unresolved_risks": ["Unknown cash"]}, {"registry_actions": []},
                      {"analyst_model": "google-vertex/gemini-4-carbon:high"}):
        bad = deepcopy(args)
        bad["action_review"]["proposal"].update(bad_field)
        assert call(kernel, monkeypatch, CHECK, bad, restricted=False)["status"] == "BLOCKED"
    assert not broker.calls and not list(tmp_path.rglob("handoff-*.json"))
    result = call(kernel, monkeypatch, CHECK, args, restricted=False)
    validation = result["validation_arguments"]
    request = json.loads((tmp_path / validation["handoff"]["file"]).read_bytes())
    broker.calls.clear()
    assert call(kernel, monkeypatch, CHECK, request)["blockers"] == ["ACTION_HANDOFF_REQUIRED"]
    mandate = tmp_path / "INSTRUCTIONS/MANDATES.md"
    original = mandate.read_bytes()
    mandate.unlink()
    assert call(kernel, monkeypatch, CHECK, args, restricted=False)["blockers"] == ["ACTION_POLICY_UNAVAILABLE"]
    mandate.write_text("Changed mandate")
    checked = call(kernel, monkeypatch, CHECK, {**validation, "verdict": approval(request)}, restricted=False)
    assert checked["blockers"] == ["ACTION_POLICY_CHANGED"] and not checked["review_accepted"]
    mandate.write_bytes(original)

    class Later(Clock):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + timedelta(minutes=5)

    with monkeypatch.context() as patch:
        patch.setattr(review_io, "datetime", Later)
        assert call(kernel, monkeypatch, CHECK, validation)["blockers"] == ["STALE_ACTION_CAPTURE"]
        assert call(kernel, monkeypatch, CHECK, args, restricted=False)["blockers"] == ["STALE_ACTION_CAPTURE"]
    assert not broker.calls
    broker.orders["orders"][1]["price"] += 1
    assert call(kernel, monkeypatch, CHECK, validation)["blockers"] == ["NATIVE_EVIDENCE_CHANGED"]
    assert call(kernel, monkeypatch, CHECK, args, restricted=False)["blockers"] == ["NATIVE_EVIDENCE_CHANGED"]
    capture_file = tmp_path / args["action_review"]["capture_ref"]["file"]
    capture_file.write_bytes(capture_file.read_bytes() + b" ")
    assert call(kernel, monkeypatch, CHECK, validation)["blockers"] == ["ACTION_CAPTURE_MISMATCH"]


def test_first_purchase_needs_exact_native_listing(kernel, action_case, monkeypatch):
    broker, scope = action_case
    args = order_request(kernel, monkeypatch, scope, book="new-book")
    broker.get_order_book = lambda book: {"orderbookId": "different"}
    blocked = call(kernel, monkeypatch, CHECK, args, restricted=False)
    assert blocked["blockers"] == ["ACTION_BOOK_UNVERIFIED"] and "advisor_task" not in blocked
    broker.get_order_book = lambda book: {"orderbookId": book, "tickerSymbol": "SYNTH"}
    ready = call(kernel, monkeypatch, CHECK, args, restricted=False)
    assert ready["status"] == "READY_FOR_REVIEW" and not ready["trade_authority"]
