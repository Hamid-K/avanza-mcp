"""Synthetic inputs only: the packet validator must never infer a decision or authority."""

from copy import deepcopy
from datetime import datetime, timezone

import pytest

from avanza_mcp.review_contract import digest
from avanza_mcp.review_packet import validate_review_packet

NOW = datetime(2026, 1, 7, 11, tzinfo=timezone.utc)
SCOPE = {"tenant_session_id": "demo-tenant", "account_id": "demo-account"}
CAPTURED = "2026-01-07T10:00:00Z"
EXPIRES = "2026-01-07T12:00:00Z"
LIMIT = {"price": 10, "volume": 2, "valid_until": "2026-01-09"}
META = {"strategy_intent": "DEEP_RESIDUAL", "strategy_reason": "Synthetic fixed stop"}
STOP = {
    **META, "order_book_id": "book-a", "trigger_type": "LESS_OR_EQUAL", "trigger_value": 10,
    "trigger_value_type": "SEK", "order_type": "buy", "order_price": 10, "order_price_type": "SEK",
    "volume": 2, "valid_until": "2026-01-09", "order_valid_days": 1,
    "trigger_on_market_maker_quote": False, "short_selling_allowed": False,
}


def action(tool="avanza_order_set", **args):
    return {"id": "request", "tool": tool, "arguments": {**SCOPE, **args}}


@pytest.fixture
def evidence():
    return {
        **SCOPE, "evidence_fingerprint": "a" * 64, "captured_at": CAPTURED,
        "orderbook_ids": ["book-b", "book-a"], "blockers": [],
        "stops": [{**META, "stop_loss_id": "stop", "orderbook_id": "book-a"}],
        "orders": [{"order_id": "order", "orderbook_id": "book-a"}],
    }


@pytest.fixture
def packet(evidence):
    return {
        **SCOPE, "schema_version": 1, "packet_id": "packet", "revision": 1,
        "evidence_fingerprint": evidence["evidence_fingerprint"], "evidence_as_of": CAPTURED,
        "valid_until": EXPIRES, "analyst_model": "google-vertex/gemini-4-neon:high",
        "source_ids": ["inventory", "policy"], "constraints": ["First limit", "Second limit"],
        "preconditions": ["Current evidence"], "unresolved_risks": [],
        "decisions": [
            {"orderbook_id": "book-a", "disposition": "ACTION_PREPARED", "reason": "Example",
             "next_gate": "Independent review", "actions": [action(**LIMIT, order_book_id="book-a",
                                                                  order_type="buy", condition="normal")]},
            {"orderbook_id": "book-b", "disposition": "NO_ACTION_DECISION", "reason": "Example",
             "next_gate": "Next review", "actions": []},
        ],
    }


def verdict(packet):
    return {
        **SCOPE, "packet_id": packet["packet_id"], "packet_digest": digest(packet), "revision": packet["revision"],
        "evidence_fingerprint": packet["evidence_fingerprint"], "reviewer_model": "google-vertex/gemini-4-carbon:high",
        "fallback_used": False, "fallback_reason": None, "result": "APPROVE", "findings": [],
        "reviewed_at": "2026-01-07T10:30:00Z", "valid_until": EXPIRES,
    }


def test_original_capture_permutation_silence_and_explicit_review(packet, evidence):
    original = deepcopy(packet)
    evidence["captured_at"] = "2026-01-07T11:00:00+01:00"
    result = validate_review_packet(packet, evidence, as_of=NOW)
    assert result["ready_for_review"] and result["status"] == "READY_FOR_REVIEW"
    assert not result["review_accepted"] and result["packet_digest"] == digest(original)
    assert packet == original
    reviewed = validate_review_packet(packet, evidence, as_of=NOW, verdict=verdict(packet))
    assert reviewed["review_accepted"] and reviewed["status"] == "APPROVED"
    assert not reviewed["broker_mutation"] and not reviewed["trade_authority"]
    packet["decisions"].reverse()
    with pytest.raises(ValueError, match="packet_digest"):
        validate_review_packet(packet, evidence, as_of=NOW, verdict=verdict(original))
    assert validate_review_packet(packet, evidence, as_of=NOW)["ready_for_review"]


@pytest.mark.parametrize("field,bad", [
    ("schema_version", True), ("revision", 1.0), ("revision", 2), ("predecessor_digest", "0" * 64),
    ("packet_id", "*"), ("account_id", "other"), ("tenant_session_id", "other"), ("source_ids", ["a", "a"]),
    ("constraints", []), ("preconditions", [" "]), ("analyst_model", "google-vertex/gemini-4-carbon"),
    ("evidence_as_of", "2026-01-07T10:01:00Z"), ("evidence_as_of", "2026-01-07T11:01:00Z"),
    ("valid_until", NOW.isoformat()), ("valid_until", "2026-01-08T10:01:00Z"), ("valid_until", "2026-01-07T12:00"),
    ("evidence_fingerprint", "A" * 64), ("evidence_fingerprint", "b" * 64), ("trade_authority", True),
])
def test_invalid_envelope(packet, evidence, field, bad):
    packet[field] = bad
    with pytest.raises(ValueError):
        validate_review_packet(packet, evidence, as_of=NOW)


@pytest.mark.parametrize("field,bad", [
    ("orderbook_ids", ["book-a"]), ("orderbook_ids", ["book-b", "book-a", "book-a"]),
    ("orderbook_ids", ["book-a", "book-b", "unreviewed"]), ("tenant_session_id", "*"),
    ("account_id", "other"), ("blockers", None), ("captured_at", "2026-01-07T10:00:01Z"),
])
def test_ambiguous_evidence(packet, evidence, field, bad):
    evidence[field] = bad
    with pytest.raises(ValueError):
        validate_review_packet(packet, evidence, as_of=NOW)


@pytest.mark.parametrize("field,bad", [
    ("orderbook_id", "book-a"), ("reason", ""), ("next_gate", None), ("disposition", "ACTION_PREPARED"),
    ("actions", [action()]), ("disposition", "SKIPPED"),
])
def test_invalid_decision_coverage(packet, evidence, field, bad):
    packet["decisions"][1][field] = bad
    with pytest.raises(ValueError):
        validate_review_packet(packet, evidence, as_of=NOW)


def test_approval_never_overrides_blockers(packet, evidence):
    evidence["blockers"] = ["SOURCE_EXPIRED", "AUDIT_INCOMPLETE"]
    packet["decisions"][1]["disposition"] = "EVIDENCE_BLOCKED"
    packet["unresolved_risks"] = ["Unknown exposure"]
    result = validate_review_packet(packet, evidence, as_of=NOW, verdict=verdict(packet))
    assert result["blockers"] == ["AUDIT_INCOMPLETE", "DECISION_EVIDENCE_BLOCKED", "SOURCE_EXPIRED", "UNRESOLVED_RISKS"]
    assert result["status"] == "BLOCKED" and not result["review_accepted"] and not result["ready_for_review"]


@pytest.mark.parametrize("request_row", [
    action("avanza_order_edit", **LIMIT, order_id="order"), action("avanza_order_delete", order_id="order"),
    action("avanza_stoploss_edit", **STOP, stop_loss_id="stop"),
    action("avanza_stoploss_delete", **META, stop_loss_id="stop"), action("avanza_stoploss_set", **STOP),
    action("avanza_stoploss_set_batch", items=[STOP, {**STOP, "volume": 3}]),
])
def test_native_tuples_require_every_argument(packet, evidence, request_row):
    packet["decisions"][0]["actions"] = [request_row]
    assert validate_review_packet(packet, evidence, as_of=NOW)["ready_for_review"]
    for key in request_row["arguments"]:
        invalid = deepcopy(packet)
        del invalid["decisions"][0]["actions"][0]["arguments"][key]
        with pytest.raises(ValueError, match=key):
            validate_review_packet(invalid, evidence, as_of=NOW)


@pytest.mark.parametrize("field,bad", [
    ("tenant_session_id", "other"), ("account_id", "other"), ("order_book_id", "book-b"), ("session_id", "alias"),
    ("confirm", False), ("price", True), ("price", float("inf")), ("price", float("nan")), ("volume", 1.5),
    ("price", 0), ("volume", -1), ("order_type", "BUY"), ("condition", "unknown"), ("valid_until", "2026-01-06"),
])
def test_no_inferred_or_cross_scope_native_terms(packet, evidence, field, bad):
    packet["decisions"][0]["actions"][0]["arguments"][field] = bad
    with pytest.raises(ValueError):
        validate_review_packet(packet, evidence, as_of=NOW)


@pytest.mark.parametrize("invalid", [
    action("avanza_paper_order_set", **LIMIT), action("avanza_stoploss_set_batch", items=[]),
    action("avanza_stoploss_set_batch", items=[{**STOP, **SCOPE}]),
    action("avanza_stoploss_set_batch", items=[{**STOP, "order_book_id": "book-b"}]),
    action("avanza_stoploss_set", **{**STOP, "strategy_intent": "TACTICAL_HARVEST"}),
    action("avanza_stoploss_set", **{**STOP, "trigger_value_type": "%"}),
    action("avanza_stoploss_set", **{**STOP, "short_selling_allowed": 0}),
    action("avanza_stoploss_set", **{**STOP, "order_valid_days": True}),
    action("avanza_stoploss_delete", stop_loss_id="stop", strategy_intent="DEEP_RESIDUAL", strategy_reason="changed"),
    action("avanza_stoploss_edit", **STOP, stop_loss_id="other"), action("avanza_order_delete", order_id="other"),
])
def test_invalid_native_requests(packet, evidence, invalid):
    packet["decisions"][0]["actions"] = [invalid]
    with pytest.raises(ValueError):
        validate_review_packet(packet, evidence, as_of=NOW)


@pytest.mark.parametrize("rows", [[], [{"order_id": "order", "orderbook_id": "book-b"}],
                                  [{"order_id": "order", "orderbook_id": "book-a", "account_id": "other"}],
                                  [{"order_id": "order", "orderbook_id": "book-a"}] * 2])
def test_edited_target_requires_unique_scope(packet, evidence, rows):
    evidence["orders"] = rows
    packet["decisions"][0]["actions"] = [action("avanza_order_edit", **LIMIT, order_id="order")]
    with pytest.raises(ValueError):
        validate_review_packet(packet, evidence, as_of=NOW)


@pytest.mark.parametrize("actions", [
    [action("avanza_stoploss_set", **STOP), action("avanza_order_delete", order_id="order")],
    [action("avanza_order_edit", **LIMIT, order_id="order"), {**action("avanza_order_delete", order_id="order"), "id": "x"}],
    [action("avanza_stoploss_set_batch", items=[STOP, STOP])],
    [action("avanza_stoploss_set", **STOP), {**action("avanza_stoploss_set_batch", items=[
        {**STOP, "volume": 2.0, "trigger_type": "less-or-equal", "order_price_type": "monetary", "strategy_reason": "Other"},
    ]), "id": "x"}],
])
def test_duplicate_requests_across_actions_and_batch_items(packet, evidence, actions):
    packet["decisions"][0]["actions"] = actions
    with pytest.raises(ValueError, match="duplicate"):
        validate_review_packet(packet, evidence, as_of=NOW)


def test_revision_diff_ignores_row_permutations_but_binds_shared_constraints(packet, evidence):
    revised = deepcopy(packet)
    revised.update(revision=2, predecessor_digest=digest(packet))
    revised["decisions"].reverse()
    revised["source_ids"].reverse()
    revised["constraints"].reverse()
    unchanged = validate_review_packet(revised, evidence, as_of=NOW, previous=packet)
    assert unchanged["material_changes"] == {"shared_fields": [], "orderbook_ids": []}
    revised["decisions"][1]["actions"][0]["arguments"]["price"] = 11
    local = validate_review_packet(revised, evidence, as_of=NOW, previous=packet)
    assert local["material_changes"] == {"shared_fields": [], "orderbook_ids": ["book-a"]}
    revised["constraints"].append("Additional constraint")
    shared = validate_review_packet(revised, evidence, as_of=NOW, previous=packet, verdict=verdict(revised))
    assert shared["material_changes"] == {"shared_fields": ["constraints"], "orderbook_ids": ["book-a", "book-b"]}
    assert shared["review_accepted"]
    with pytest.raises(ValueError, match="packet_digest"):
        validate_review_packet(revised, evidence, as_of=NOW, previous=packet, verdict=verdict(packet))


@pytest.mark.parametrize("patch", [{"predecessor_digest": "0" * 64}, {"revision": 3}, {"packet_id": "another"}])
def test_unbound_revision(packet, evidence, patch):
    revised = {**packet, "revision": 2, "predecessor_digest": digest(packet), **patch}
    with pytest.raises(ValueError):
        validate_review_packet(revised, evidence, as_of=NOW, previous=packet)


@pytest.mark.parametrize("field,bad", [
    ("packet_digest", "0" * 64), ("packet_id", "other"), ("revision", True), ("revision", 2),
    ("tenant_session_id", "other"), ("account_id", "other"), ("evidence_fingerprint", "0" * 64),
    ("reviewer_model", "google-vertex/gemini-4-neon:low"), ("reviewer_model", "openai-codex/gpt-6.3-astra"),
    ("fallback_used", 0), ("fallback_reason", "undisclosed"), ("reviewed_at", "2026-01-07T09:59:59Z"),
    ("reviewed_at", "2026-01-07T11:00:01Z"), ("valid_until", NOW.isoformat()), ("valid_until", "2026-01-07T12:00:01Z"),
    ("result", None), ("result", "REVISE"), ("findings", ["Unresolved issue"]), ("approved", True),
])
def test_forged_incomplete_or_stale_verdict(packet, evidence, field, bad):
    with pytest.raises(ValueError):
        validate_review_packet(packet, evidence, as_of=NOW, verdict={**verdict(packet), field: bad})


@pytest.mark.parametrize("result", ["REVISE", "BLOCKED"])
def test_explicit_nonapproval(packet, evidence, result):
    decision = {**verdict(packet), "result": result, "findings": ["Revise evidence"]}
    checked = validate_review_packet(packet, evidence, as_of=NOW, verdict=decision)
    assert checked["status"] == result and not checked["review_accepted"]
    assert checked["findings"] == decision["findings"] and checked["blockers"] == [f"REVIEW_{result}"]


def test_distinct_disclosed_fallback(packet, evidence):
    packet["analyst_model"] = "openai-codex/gpt-6.2-astra"
    decision = {**verdict(packet), "reviewer_model": "openai-codex/gpt-6.3-astra:high", "fallback_used": True}
    with pytest.raises(ValueError, match="fallback_reason"):
        validate_review_packet(packet, evidence, as_of=NOW, verdict=decision)
    decision["fallback_reason"] = "Primary unavailable"
    checked = validate_review_packet(packet, evidence, as_of=NOW, verdict=decision)
    assert checked["review_accepted"] and checked["fallback_used"] and checked["reviewer_model"] == decision["reviewer_model"]
    assert checked["fallback_reason"] == "Primary unavailable"
