"""Exercise the local review transport, evidence files and native gate without a broker."""

from copy import deepcopy
from datetime import timedelta
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from avanza_mcp import cli, review_io
from avanza_mcp.mcp import proxy
from avanza_mcp.mcp.server import mcp_tools_catalog
from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint
from avanza_mcp.review_contract import digest
from avanza_mcp.review_delta import verify_capture
from avanza_mcp.review_feedback import ReviewIssue
from tests.test_portfolio_review import Clock, NOW, capture, make_review
from tests.test_position_strategy_audit import ACCOUNT, audit, kernel, reviewed_plan
from tests.test_review_report import HASHES, SCOPE, evaluate, manifest, scope_input


CAPTURE = "avanza_portfolio_review"
CHECK = "avanza_validate_review_packet"
REGISTRY = "avanza_review_registry"


def proposal(*books):
    return {"packet_id": "case", "valid_until": (NOW + timedelta(minutes=4)).isoformat(),
            "analyst_model": "google-vertex/gemini-4-neon:high", "source_ids": ["rules"],
            "constraints": ["fixture"], "preconditions": ["current"], "unresolved_risks": [],
            "decisions": [{"orderbook_id": book, "disposition": "NO_ACTION_DECISION", "actions": [],
                           "reason": "Observed", "next_gate": "Next session"} for book in books]}


def approval(request):
    packet = request["packet"]
    return {**SCOPE, "packet_id": packet["packet_id"], "packet_digest": digest(packet), "revision": packet["revision"],
            "evidence_fingerprint": packet["evidence_fingerprint"], "reviewer_model": "google-vertex/gemini-4-carbon:high",
            "fallback_used": False, "fallback_reason": None, "result": "APPROVE", "findings": [],
            "reviewed_at": NOW.isoformat(), "valid_until": packet["valid_until"]}


@pytest.fixture
def pipeline(kernel, tmp_path, monkeypatch):
    monkeypatch.setattr(review_io, "ROOT", tmp_path.resolve())
    monkeypatch.setattr("avanza_mcp.review_registry.datetime", Clock)
    broker, ctx, scope = make_review(kernel, monkeypatch, ("1001",))
    (tmp_path / "output").mkdir()
    (tmp_path / "output/rules.md").write_text("Synthetic policy")
    return broker, ctx, scope


def call(kernel, monkeypatch, tool, args, *, restricted=True):
    source, output = io.BytesIO(), io.BytesIO()
    proxy.write_mcp_message(source, {"id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
    source.seek(0)
    with monkeypatch.context() as patch:
        patch.setattr(proxy, "sys", SimpleNamespace(stdin=SimpleNamespace(buffer=source), stdout=SimpleNamespace(buffer=output)))
        patch.setattr(proxy, "load_mcp_session", lambda _: {})
        patch.setattr(proxy, "call_mcp_bridge", lambda _, name, request: kernel.handle_mcp_tool_call(name, request))
        proxy.run_mcp_stdio_proxy(review_only=restricted)
    output.seek(0)
    response = proxy.read_mcp_message_frame(output)[0]
    if "error" in response:
        return response["error"]["data"]
    return json.loads(response["result"]["content"][0]["text"])["result"]


def report(root: Path, entry, folder, capsys, **sources):
    data = manifest(entry)
    data["sources"] = {"rules": {"file": "output/rules.md", "sha256": HASHES["rules"]}, **sources}
    input_path = root / "output" / f"{folder}.json"
    input_path.write_text(json.dumps(data))
    args = cli.build_parser().parse_args(["review", "--input", str(input_path), "--output-dir", f"output/{folder}"])
    args.func(args)
    return json.loads(capsys.readouterr().out)


def test_pinned_summary_to_handoff_and_independent_verdict(kernel, pipeline, tmp_path, monkeypatch, capsys):
    broker, _, scope = pipeline
    pinned = call(kernel, monkeypatch, CAPTURE, {**scope, "pin_capture": True}, restricted=False)
    assert pinned["view"] == "summary" and pinned["omitted_row_count"] == 1
    assert "rows" not in pinned and "receipt_sha256" not in pinned
    ref = pinned["capture_ref"]
    file = tmp_path / ref["file"]
    assert not file.stat().st_mode & 0o077 and hashlib.sha256(file.read_bytes()).hexdigest() == ref["sha256"]
    full = json.loads(file.read_text())
    assert full["view"] == "full" and full["rows"][0]["holding"] == 10
    assert full["evidence_fingerprint"] == pinned["evidence_fingerprint"]
    # The same immutable file may be returned by a repeat at a frozen clock.
    assert call(kernel, monkeypatch, CAPTURE, {**scope, "pin_capture": True}, restricted=False)["capture_ref"] == ref
    entry = {**scope_input("native"), "proposal": proposal("1001")}
    result = report(tmp_path, entry, "first", capsys, native=ref)
    handoff, = result["handoffs"]
    assert ACCOUNT not in json.dumps(result) and "receipt_sha256" not in result
    path = tmp_path / handoff["handoff"]["file"]
    assert not path.stat().st_mode & 0o077
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    assert path.name == f"handoff-{sha}.json" and sha == handoff["handoff"]["sha256"]
    request = json.loads(path.read_text())
    packet = request["packet"]
    assert request["receipt_sha256"] == full["receipt_sha256"]
    assert len({request["receipt_sha256"], request["dependency_fingerprint"], packet["evidence_fingerprint"],
                full["evidence_fingerprint"], digest(packet)}) == 5
    assert packet["evidence_as_of"] == full["captured_at"] and packet["revision"] == handoff["revision"] == 1
    assert handoff["packet_digest"] == digest(packet)
    args = {**scope, "handoff": handoff["handoff"]}
    before = broker.calls.copy()
    check = call(kernel, monkeypatch, CHECK, args)
    assert check["status"] == "READY_FOR_REVIEW" and not check["review_accepted"]
    verified = call(kernel, monkeypatch, CHECK, {**args, "verdict": approval(request)})
    assert verified["review_accepted"] and verified["packet_digest"] == handoff["packet_digest"]
    assert all(not verified[k] for k in ("broker_mutation", "registry_mutation", "trade_authority",
                                         "governance_review_eligible", "reviewer_identity_verified", "external_dependencies_verified"))
    assert all(broker.calls[s] == count + 2 for s, count in before.items())
    entry["previous_packet"] = "earlier"
    entry["proposal"]["decisions"][0]["reason"] = "New evidence"
    revised, = report(tmp_path, entry, "second", capsys, native=ref, earlier=handoff["handoff"])["handoffs"]
    new_request = review_io.expand_handoff({**scope, "handoff": revised["handoff"]})
    assert new_request["previous"] == packet and new_request["packet"]["predecessor_digest"] == digest(packet)
    assert new_request["packet"]["revision"] == 2 and new_request["packet"] != packet
    rejected = call(kernel, monkeypatch, CHECK, {**scope, "handoff": revised["handoff"], "verdict": approval(request)})
    assert rejected["blockers"] == ["VERDICT_DIGEST_MISMATCH"] and not rejected["review_accepted"]
    assert json.loads(path.read_text()) == request
    bound = {**scope_input("native"), "packet": "ready", "verdict": approval(new_request)}
    final = report(tmp_path, bound, "reviewed", capsys, native=ref, ready=revised["handoff"])
    assert final["reviews"] == {"APPROVED": 1} and not final["handoffs"] and not final["trade_authority"]


def test_reviewers_cannot_export_or_relabel_summary(kernel, pipeline, tmp_path, monkeypatch):
    broker, ctx, scope = pipeline
    profiles = {item["name"]: item["inputSchema"] for item in mcp_tools_catalog(review_only=True)}
    assert REGISTRY in profiles and "pin_capture" not in profiles[CAPTURE]["properties"]
    assert "avanza_position_strategy_register_batch" not in profiles
    assert call(kernel, monkeypatch, CAPTURE, {**scope, "pin_capture": True})["status"] == "BLOCKED"
    for options in ({"pin_capture": 1}, {"pin_capture": True, "view": "summary"}, {"pin_capture": True, "view": "changes"}):
        blocked = call(kernel, monkeypatch, CAPTURE, {**scope, **options}, restricted=False)
        assert blocked["blockers"] == ["FULL_CAPTURE_REQUIRED"]
    assert not broker.calls and not (tmp_path / "output/review-captures").exists()
    broker.orders["orders"][0]["status"] = "FAILED"
    compact = call(kernel, monkeypatch, CAPTURE, {**scope, "view": "summary"})
    assert compact["orderbook_ids"] == ["1001"] and "ORDER_FAILED" in compact["book_blockers"]["1001"]
    assert compact["fund_order_count"] == 0 and not compact["returned_count"]
    assert not ctx.account_snapshots[ACCOUNT].review_indexes[compact["evidence_fingerprint"]]["receipts"]
    with pytest.raises(ValueError, match="complete"):
        verify_capture(compact, as_of=NOW, max_age_seconds=300)
    assert not any((tmp_path / "output/review-captures").glob("*.json"))


def test_handoff_tamper_alias_and_scope_fail_before_native_reads(kernel, pipeline, tmp_path, monkeypatch, capsys):
    broker, _, scope = pipeline
    entry = {**scope_input(capture(kernel, scope)), "proposal": proposal("1001")}
    ref = report(tmp_path, entry, "pinned", capsys)["handoffs"][0]["handoff"]
    file = tmp_path / ref["file"]
    alias = tmp_path / "output/alias"
    alias.symlink_to(file.parent)
    original = file.read_bytes()
    broker.calls.clear()
    args = {**scope, "handoff": ref}
    for changes in ({"handoff": {**ref, "sha256": "0" * 64}}, {"account_id": "other"}, {"tenant_session_id": "other"},
                    {"transactions_from": "2026-03-04"}, {"review_mode": "operational"}, {"packet": {}},
                    {"receipt_sha256": "c" * 64}, {"handoff": {**ref, "file": "output/alias/" + file.name}},
                    {"handoff": {**ref, "file": "output/../output/pinned/" + file.name}}, {"handoff": {**ref, "file": str(file)}}):
        result = call(kernel, monkeypatch, CHECK, {**args, **changes})
        assert result["status"] == "BLOCKED" and not result["review_accepted"] and result["issues"][0]["next_step"]
    file.write_bytes(original + b" ")
    assert call(kernel, monkeypatch, CHECK, args)["blockers"] == ["HANDOFF_UNVERIFIED"]
    file.write_bytes(original)
    file.chmod(0o644)
    assert call(kernel, monkeypatch, CHECK, args)["blockers"] == ["HANDOFF_UNVERIFIED"]
    assert not broker.calls


def test_grants_are_evidence_not_a_governance_pass(kernel, pipeline, monkeypatch):
    broker, ctx, scope = pipeline
    kernel.mcp_write_enabled = True
    kernel.paper_mode_enabled = False
    kernel.set_account_live_authorization(True, account_id=ACCOUNT)
    strict = capture(kernel, scope)
    assert strict["review_mode"] == "governance" and "LIVE_AUTHORIZATION_PRESENT" in strict["blockers"]
    assert not strict["audit_governance_complete"] and not audit(kernel, context=ctx)["governance_review_eligible"]
    assert evaluate({**scope_input(strict), "proposal": proposal("1001")})["status"] == "BLOCKED"
    live = capture(kernel, scope, review_mode="operational", previous_fingerprint=strict["evidence_fingerprint"])
    assert live["safety"]["live_trading_allowed_for_account"] and not live["blockers"]
    assert live["governance_blockers"] == ["LIVE_AUTHORIZATION_PRESENT", "OPERATIONAL_REVIEW_ONLY"]
    assert not live["audit_governance_complete"] and live["evidence_fingerprint"] != strict["evidence_fingerprint"]
    assert "ACCOUNT_CHANGED" in live["changes"]["reasons"]["1001"]
    with pytest.raises(ReviewIssue, match="review_mode"):
        evaluate(scope_input(live))
    record = evaluate({**scope_input(live), "review_mode": "operational", "proposal": proposal("1001")})
    req = record["validation_request"]
    assert req["review_mode"] == req["packet"]["review_mode"] == "operational"
    passed = kernel.execute_mcp_tool(CHECK, {**req, "verdict": approval(req)})
    assert passed["review_accepted"] and not passed["governance_review_eligible"] and not passed["trade_authority"]
    assert passed["governance_blockers"] == live["governance_blockers"]
    assert call(kernel, monkeypatch, CHECK, {**req, "review_mode": "governance"})["blockers"] == ["REVIEW_MODE_MISMATCH"]
    assert kernel.account_live_trading_authorized(ACCOUNT) and not kernel.paper_mode_enabled
    broker.orders["orders"][0]["status"] = "FAILED"
    broken = capture(kernel, scope, review_mode="operational")
    assert "ACCOUNT_AUDIT_INCOMPLETE" in broken["blockers"] and "ORDER_FAILED" in broken["rows"][0]["blockers"]
    assert call(kernel, monkeypatch, CHECK, req)["blockers"] == ["NATIVE_EVIDENCE_CHANGED"]
    ctx.account_snapshots.clear()
    assert call(kernel, monkeypatch, CHECK, req)["blockers"] == ["RECEIPT_UNAVAILABLE"]


def test_missing_hashes_and_partial_packets_are_typed_and_private(kernel, pipeline, monkeypatch):
    broker, _, scope = pipeline
    request = evaluate({**scope_input(capture(kernel, scope)), "proposal": proposal("1001")})["validation_request"]
    broker.calls.clear()
    for key in ("packet", "receipt_sha256", "dependency_fingerprint"):
        result = call(kernel, monkeypatch, CHECK, {k: v for k, v in request.items() if k != key})
        assert result["blockers"] == ["PACKET_INPUT_MISSING"] and result["issues"][0]["field"] == key
    actual = request["packet"]["evidence_fingerprint"]
    assert call(kernel, monkeypatch, CHECK, {**request, "dependency_fingerprint": actual})["blockers"] == ["DEPENDENCY_FINGERPRINT_REUSED"]
    incomplete = {**request, "packet": {**request["packet"], "decisions": []}}
    assert call(kernel, monkeypatch, CHECK, incomplete)["blockers"] == ["PACKET_DECISIONS_MISSING"]
    assert not broker.calls
    recorded = []
    monkeypatch.setattr(kernel, "record_event", lambda *a: recorded.append(a))
    bad = {**SCOPE, "registry_actions": [{"id": "test", "tool": "avanza_order_set", "arguments": {"note": "private-marker"}}]}
    response = kernel.handle_mcp_tool_call(REGISTRY, bad)
    assert response["result"]["status"] == "BLOCKED" and response["verification_ok"] is False
    kernel.handle_mcp_tool_call(CHECK, {**request, "packet": {**request["packet"], "private-marker": "private-marker"}})
    assert "private-marker" not in json.dumps(recorded) and actual not in json.dumps(recorded)


def test_no_handoff_for_incomplete_work_or_unbound_registry(kernel, pipeline, tmp_path, capsys):
    _, _, scope = pipeline
    entry = {**scope_input(capture(kernel, scope)), "proposal": proposal("1001")}
    entry["proposal"]["unresolved_risks"] = ["Pending evidence"]
    summary = report(tmp_path, entry, "blocked", capsys)
    assert not summary["handoffs"] and "UNRESOLVED_RISKS" in summary["blockers"] and summary["next_steps"]
    assert not list((tmp_path / "output/blocked").glob("handoff-*"))
    with pytest.raises(ReviewIssue, match="proposal"):
        evaluate({**entry, "packet": {}})
    entry["proposal"]["registry_actions"] = []
    with pytest.raises(ReviewIssue, match="registry_review"):
        evaluate(entry)


def test_registry_proof_is_rechecked_before_verdict_not_replayed(kernel, pipeline, monkeypatch):
    _, ctx, scope = pipeline
    live_state, = audit(kernel, context=ctx)["position_strategy"]["positions"]
    plan = reviewed_plan(live_state)
    del plan["live_state"]
    exposure = position_strategy_live_fingerprint(live_state)
    plan.update({k: v for k, v in exposure.items() if k not in ("orderbook_id", "account_id")}, order_book_id="1001")
    action = {"id": "metadata", "tool": "avanza_position_strategy_register_batch", "arguments": {**SCOPE, "items": [plan]}}
    entry = {**scope_input(capture(kernel, scope)), "proposal": {**proposal("1001"), "registry_actions": [action]}}
    proof = call(kernel, monkeypatch, REGISTRY, {**SCOPE, "registry_actions": [action]})
    assert proof["status"] == "VALIDATED", proof.get("findings")
    entry["registry_review"] = proof
    req = evaluate(entry)["validation_request"]
    assert req["packet"]["registry_fingerprint"] == proof["registry_fingerprint"]
    checked = call(kernel, monkeypatch, CHECK, {**req, "verdict": approval(req)})
    assert checked["review_accepted"] and checked["action_category"] == "registry" and not checked["registry_mutation"]
    modified = deepcopy(req)
    modified["packet"]["registry_actions"][0]["arguments"]["items"][0]["thesis"] = "Changed after check"
    assert call(kernel, monkeypatch, CHECK, modified)["blockers"] == ["REGISTRY_EVIDENCE_CHANGED"]
    with pytest.raises(ReviewIssue, match="registry_review"):
        evaluate({**entry, "registry_review": {**proof, "checked_at": (NOW - timedelta(seconds=1)).isoformat()}})
    entry["proposal"]["registry_actions"][0]["id"] = "unmatched"
    with pytest.raises(ReviewIssue, match="registry_review"):
        evaluate(entry)
