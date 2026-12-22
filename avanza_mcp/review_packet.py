"""Assemble and validate analyst packets and declared independent verdicts, never execute them.

The coordinator supplies the original scoped evidence and the latest predecessor.
Digest binding detects mismatches; it does not authenticate a model or a snapshot.
"""

from __future__ import annotations

import math
import re
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from typing import Any

from avanza_mcp.review_contract import digest, exact_scope, instant, require, review_mode, text
from avanza_mcp.review_feedback import ReviewIssue
from avanza_mcp.venue_state import STOCKHOLM
from avanza_mcp.strategy_intent import STOPLOSS_STRATEGY_INTENTS, validate_mcp_stoploss_strategy_intent

Row = dict[str, Any]
_SCOPE = {"tenant_session_id", "account_id"}
_SHARED = {"analyst_model", "evidence_fingerprint", "evidence_as_of", "valid_until",
           "source_ids", "constraints", "preconditions", "unresolved_risks"}
_PACKET = _SCOPE | _SHARED | {"schema_version", "packet_id", "revision", "decisions"}
_PROPOSAL = (_SHARED - {"evidence_fingerprint", "evidence_as_of"}) | {"packet_id", "decisions"}
_REGISTRY = {"registry_actions", "registry_fingerprint"}
_VERDICT = _SCOPE | {"packet_id", "revision", "packet_digest", "evidence_fingerprint", "reviewer_model",
                     "fallback_used", "fallback_reason", "reviewed_at", "valid_until", "result", "findings"}
_ANALYSTS = ("google-vertex/gemini-4-neon", "openai-codex/gpt-6.2-astra")
_PRIMARY = "google-vertex/gemini-4-carbon"
_FALLBACK = "openai-codex/gpt-6.3-astra"
_ORDER = {"price", "volume", "valid_until"}
_METADATA = {"strategy_intent", "strategy_reason"}
_STOP = _METADATA | {"order_book_id", "trigger_type", "trigger_value", "trigger_value_type", "order_type",
                     "order_price", "order_price_type", "volume", "valid_until", "order_valid_days",
                     "trigger_on_market_maker_quote", "short_selling_allowed"}
# Complete native tuples, not preview defaults. No session alias or confirmation field.
_ARGUMENTS = {
    "avanza_order_set": _ORDER | {"order_book_id", "order_type", "condition"},
    "avanza_order_edit": _ORDER | {"order_id"},
    "avanza_order_delete": {"order_id"},
    "avanza_stoploss_set": _STOP,
    "avanza_stoploss_edit": _STOP | {"stop_loss_id"},
    "avanza_stoploss_delete": _METADATA | {"stop_loss_id"},
    "avanza_stoploss_set_batch": {"items"},
}


def _fields(row: Any, keys: set[str], label: str) -> None:
    require(isinstance(row, dict), f"{label} must be an object")
    if row.keys() == keys:
        return
    missing = keys - row.keys()
    if missing:
        raise ReviewIssue("MISSING_FIELD", f"{label}.{min(missing)}", "Supply the required field from the original evidence or analyst.")
    extra = next(key for key in row if key not in keys)
    # Only public field names may appear in diagnostics.
    known = _PACKET | _VERDICT | _REGISTRY | {"review_mode", "confirm", "trade_authority", "broker_mutation",
                                             "expected_fingerprint", "predecessor_digest", "session_id"}
    field = extra if extra in known else "field"
    raise ReviewIssue("UNEXPECTED_FIELD", f"{label}.{field}", "Remove the unexpected field. Do not supply generated bindings.")


def _identity(value: Any, field: str) -> str:
    value = text(value, field)
    require(not re.search(r"[\s*]", value), f"{field} must be an exact identifier")
    return value


def _strings(values: Any, field: str, *, empty: bool = False, ids: bool = False) -> set[str]:
    require(isinstance(values, list) and (empty or bool(values)), f"{field} requires a list of strings")
    check = _identity if ids else text
    unique = {check(value, field) for value in values}
    require(len(unique) == len(values), f"duplicate {field}")
    return unique


def _model(value: Any, field: str, allowed: tuple[str, ...]) -> str:
    model, sep, effort = text(value, field).partition(":")
    require(model in allowed and (not sep or effort in ("high", "xhigh")),
            f"unsupported {field} or effort")
    return model


def _inventory(evidence: Row) -> dict[tuple[str, str], Row]:
    targets = {}
    for key, field in (("stops", "stop_loss_id"), ("orders", "order_id")):
        rows = evidence.get(key, [])
        require(isinstance(rows, list), f"evidence.{key} must be a list")
        for row in rows:
            require(isinstance(row, dict), f"evidence.{key} requires objects")
            for name in _SCOPE & row.keys():
                require(row[name] == evidence[name], f"evidence.{key} {name} mismatch")
            _identity(row.get("orderbook_id"), f"evidence.{key}.orderbook_id")
            target = field, _identity(row.get(field), f"evidence.{key}.{field}")
            require(target not in targets, f"ambiguous evidence.{key}.{field}")
            targets[target] = row
    return targets


def _price_type(value: Any, field: str) -> str:
    unit = text(value, field).lower()
    if unit in ("monetary", "sek", "currency"):
        return "MONETARY"
    require(unit in ("percentage", "percent", "%"), f"unsupported {field}")
    return "PERCENTAGE"


def _native_request(tool: str, args: Row, book: str, today: date) -> tuple:
    """Check a single tuple and return its broker identity for duplicate detection."""
    if "order_book_id" in args:
        require(args["order_book_id"] == book, "order_book_id differs from decision")
    if "order_type" in args:
        require(args["order_type"] in ("buy", "sell"), "unsupported order_type")
    if "condition" in args:
        require(args["condition"] == "normal", "condition must be normal")
    if "volume" in args:
        volume = args["volume"]
        whole = type(volume) is int or ("stoploss" in tool and type(volume) is float and volume.is_integer())
        require(whole and volume > 0, "volume must be a positive whole number")
        expiry = text(args["valid_until"], "arguments.valid_until")
        try:
            day = date.fromisoformat(expiry)
        except ValueError as exc:
            raise ValueError("arguments.valid_until requires YYYY-MM-DD") from exc
        require(day.isoformat() == expiry and day >= today, "invalid or expired arguments.valid_until")
    for field in ("price", "order_price", "trigger_value"):
        if field in args:
            value = args[field]
            require(type(value) in (int, float) and 0 < value < math.inf, f"{field} must be positive and finite")
    if "strategy_intent" in args:
        require(args["strategy_intent"] in STOPLOSS_STRATEGY_INTENTS, "unsupported strategy_intent")
        text(args["strategy_reason"], "strategy_reason")
    if "trigger_type" in args:
        trigger = text(args["trigger_type"], "trigger_type").upper().replace("-", "_")
        require(trigger in ("LESS_OR_EQUAL", "MORE_OR_EQUAL", "FOLLOW_UPWARDS", "FOLLOW_DOWNWARDS"),
                "unsupported trigger_type")
        unit = _price_type(args["trigger_value_type"], "trigger_value_type")
        price_unit = _price_type(args["order_price_type"], "order_price_type")
        require(type(args["order_valid_days"]) is int and args["order_valid_days"] > 0, "invalid order_valid_days")
        require(type(args["trigger_on_market_maker_quote"]) is bool, "trigger_on_market_maker_quote must be boolean")
        require(args["short_selling_allowed"] is False, "short_selling_allowed must be false")
        validate_mcp_stoploss_strategy_intent(args, {
            "stop_loss_trigger": {"type": trigger, "value_type": unit},
            "stop_loss_order_event": {"type": args["order_type"], "price_type": price_unit},
        }, live=False)
        # Metadata, aliases and numeric spellings cannot distinguish identical broker requests.
        return (tool, book, args.get("stop_loss_id"), trigger, unit, args["trigger_value"], args["order_type"],
                price_unit, args["order_price"], args["volume"], args["valid_until"], args["order_valid_days"],
                args["trigger_on_market_maker_quote"])
    return tool, frozenset((key, args[key]) for key in _ARGUMENTS[tool])


def _decisions(packet: Row, today: date, inventory: dict[tuple[str, str], Row] | None) -> dict[str, Row]:
    rows = packet["decisions"]
    require(isinstance(rows, list) and bool(rows), "decisions must be a nonempty list")
    books: dict[str, Row] = {}
    action_ids: set[str] = set()
    requests: set[tuple] = set()
    targets: set[tuple[str, str]] = set()
    for row in rows:
        _fields(row, {"orderbook_id", "disposition", "reason", "next_gate", "actions"}, "decision")
        book = _identity(row["orderbook_id"], "orderbook_id")
        require(book not in books, "duplicate decision orderbook_id")
        books[book] = row
        text(row["reason"], "reason")
        text(row["next_gate"], "next_gate")
        disposition, actions = row["disposition"], row["actions"]
        require(disposition in ("ACTION_PREPARED", "NO_ACTION_DECISION", "EVIDENCE_BLOCKED"), "invalid disposition")
        require(isinstance(actions, list) and bool(actions) == (disposition == "ACTION_PREPARED"),
                "actions disagree with disposition")
        for action in actions:
            _fields(action, {"id", "tool", "arguments"}, "action")
            action_id = _identity(action["id"], "action.id")
            require(action_id not in action_ids, "duplicate action.id")
            action_ids.add(action_id)
            tool, args = text(action["tool"], "tool"), action["arguments"]
            if tool not in _ARGUMENTS:
                raise ReviewIssue("UNSUPPORTED_ACTION", "action.tool",
                                  "Use broker order/stop tools only here. Validate metadata separately with avanza_review_registry.")
            _fields(args, _SCOPE | _ARGUMENTS[tool], f"{tool}.arguments")
            require(exact_scope(args) == exact_scope(packet), "action scope mismatch")
            for field in ("order_id", "stop_loss_id"):
                if field not in args:
                    continue
                target = field, _identity(args[field], field)
                require(target not in targets, f"duplicate target {field}")
                targets.add(target)
                if inventory is not None:
                    match = inventory.get(target)
                    require(match is not None and match["orderbook_id"] == book, f"unverified {field} for decision")
                    if tool == "avanza_stoploss_delete":
                        require(all(args[key] == match.get(key) for key in _METADATA), "stop deletion metadata mismatch")
            if tool == "avanza_stoploss_set_batch":
                items = args["items"]
                require(isinstance(items, list) and 1 <= len(items) <= 3, "items requires one to three stops")
                for item in items:
                    _fields(item, _STOP, "items entry")
                tool = "avanza_stoploss_set"
            else:
                items = (args,)
            for item in items:
                key = _native_request(tool, item, book, today)
                require(key not in requests, "duplicate native request")
                requests.add(key)
    return books


def _packet(packet: Row, clock: datetime | None, inventory: dict[tuple[str, str], Row] | None) -> dict[str, Row]:
    require(isinstance(packet, dict), "packet must be an object")
    revision = packet.get("revision")
    require(type(revision) is int and revision >= 1, "revision must be a positive integer")
    fields = _PACKET.copy()
    if revision > 1:
        fields.add("predecessor_digest")
    if "review_mode" in packet:
        fields.add("review_mode")
    if "action_review" in packet:
        fields.add("action_review")
        require(isinstance(packet["action_review"], dict) and review_mode(packet) == "operational"
                and not _REGISTRY.intersection(packet), "Expected an operational broker-action review.")
    if _REGISTRY & packet.keys():
        fields.update(_REGISTRY)
    _fields(packet, fields, "packet")
    require(type(packet["schema_version"]) is int and packet["schema_version"] == 1, "unsupported schema_version")
    scope = exact_scope(packet)
    review_mode(packet)
    _identity(packet["packet_id"], "packet_id")
    for key in ("evidence_fingerprint", "predecessor_digest", "registry_fingerprint"):
        if key in packet:
            require(bool(re.fullmatch(r"[0-9a-f]{64}", text(packet[key], key))), f"invalid {key}")
    _model(packet["analyst_model"], "analyst_model", _ANALYSTS)
    _strings(packet["source_ids"], "source_ids", ids=True)
    _strings(packet["constraints"], "constraints")
    _strings(packet["preconditions"], "preconditions")
    _strings(packet["unresolved_risks"], "unresolved_risks", empty=True)
    captured = instant(packet["evidence_as_of"], "evidence_as_of")
    expiry = instant(packet["valid_until"], "valid_until")
    require(timedelta(0) < expiry - captured <= timedelta(days=1), "invalid packet valid_until or lifetime exceeds 24h")
    if clock is not None:
        require(captured <= clock < expiry, "future evidence_as_of or expired packet valid_until")
    books = _decisions(packet, (clock or captured).astimezone(STOCKHOLM).date(), inventory)
    if "action_review" in packet and any(not row["actions"] for row in books.values()):
        raise ReviewIssue("ACTION_REQUIRED", "decisions", "Provide the analyst's exact actions for every requested book.")
    if "registry_actions" in packet:
        from avanza_mcp.review_registry import validate_registry_actions

        require(not any(row["actions"] for row in books.values()), "registry_actions cannot mix with broker actions")
        validate_registry_actions(packet["registry_actions"], scope=scope, books=set(books))
    return books


def _predecessor(packet: Row, previous: Row) -> dict[str, Row]:
    old = _packet(previous, None, None)
    require(exact_scope(previous) == exact_scope(packet) and previous["packet_id"] == packet["packet_id"],
            "previous scope or packet_id mismatch")
    require(review_mode(previous) == review_mode(packet), "previous review_mode mismatch")
    if "action_review" in previous or "action_review" in packet:
        require("action_review" in previous and "action_review" in packet
                and previous["action_review"]["orderbook_ids"] == packet["action_review"]["orderbook_ids"],
                "Action review predecessor scope changed.")
    require(instant(previous["evidence_as_of"], "previous.evidence_as_of") <= instant(packet["evidence_as_of"], "evidence_as_of"),
            "evidence_as_of predates previous packet")
    return old


def _changes(packet: Row, books: dict[str, Row], previous: Row | None) -> Row:
    if previous is None:
        require(packet["revision"] == 1, "revision requires previous packet")
        return {"shared_fields": [], "orderbook_ids": []}
    old = _predecessor(packet, previous)
    require(previous["revision"] + 1 == packet["revision"], "revision must immediately follow previous")
    require(packet["predecessor_digest"] == digest(previous), "predecessor_digest mismatch")
    shared = [key for key in _SHARED if (set(packet[key]) != set(previous[key])
              if isinstance(packet[key], list) else packet[key] != previous[key])]
    # Registry actions are ordered, nested requests, not sets of string references.
    shared.extend(key for key in _REGISTRY | {"action_review"} if packet.get(key) != previous.get(key))
    shared.sort()
    changed = [book for book in old.keys() | books.keys() if shared or books.get(book) != old.get(book)]
    return {"shared_fields": shared, "orderbook_ids": sorted(changed)}


def _verdict(verdict: Row, packet: Row, packet_digest: str, clock: datetime) -> None:
    _fields(verdict, _VERDICT, "verdict")
    if verdict["packet_digest"] != packet_digest:
        raise ReviewIssue("VERDICT_DIGEST_MISMATCH", "verdict.packet_digest",
                          "Obtain an independent verdict on this exact packet revision.")
    require(type(verdict["revision"]) is int, "invalid verdict.revision")
    for key in ("packet_id", "revision", "tenant_session_id", "account_id", "evidence_fingerprint"):
        require(verdict[key] == packet[key], f"verdict.{key} mismatch")
    reviewer = _model(verdict["reviewer_model"], "reviewer_model", (_PRIMARY, _FALLBACK))
    require(verdict["fallback_used"] is (reviewer == _FALLBACK), "fallback_used disagrees with reviewer_model")
    if verdict["fallback_used"]:
        text(verdict["fallback_reason"], "fallback_reason")
    else:
        require(verdict["fallback_reason"] is None, "unexpected fallback_reason")
    reviewed = instant(verdict["reviewed_at"], "reviewed_at")
    expiry = instant(verdict["valid_until"], "verdict.valid_until")
    require(instant(packet["evidence_as_of"], "evidence_as_of") <= reviewed <= clock < expiry
            <= instant(packet["valid_until"], "valid_until"), "invalid reviewed_at or verdict.valid_until")
    result = verdict["result"]
    require(result in ("APPROVE", "REVISE", "BLOCKED"), "invalid verdict.result")
    findings = _strings(verdict["findings"], "findings", empty=True)
    require(bool(findings) == (result != "APPROVE"), "findings disagree with verdict.result")


def _bound_packet(packet: Row, evidence: Row, as_of: datetime) -> tuple[datetime, dict[str, Row], set[str]]:
    require(isinstance(as_of, datetime) and as_of.utcoffset() is not None, "as_of requires an aware datetime")
    clock = as_of.astimezone(timezone.utc)
    require(isinstance(evidence, dict), "evidence must be an object")
    scope = exact_scope(evidence)
    universe = _strings(evidence.get("orderbook_ids"), "orderbook_ids", ids=True)
    blockers = _strings(evidence.get("blockers"), "blockers", empty=True)
    books = _packet(packet, clock, _inventory(evidence))
    require(exact_scope(packet) == scope, "packet scope differs from evidence")
    require(review_mode(packet) == review_mode(evidence), "review_mode differs from evidence")
    require(packet.get("action_review") == evidence.get("action_review"), "Review purpose or action evidence changed.")
    if packet["evidence_fingerprint"] != evidence.get("evidence_fingerprint"):
        raise ReviewIssue("PACKET_BINDING_MISMATCH", "evidence_fingerprint",
                          "Rebuild from the full capture and pinned dependencies. Do not use the native fingerprint alone.")
    if "registry_actions" in packet and packet["registry_fingerprint"] != evidence.get("registry_fingerprint"):
        raise ReviewIssue("REGISTRY_EVIDENCE_CHANGED", "registry_fingerprint",
                          "Repeat avanza_review_registry and return the changed evidence to the analyst.")
    require(instant(packet["evidence_as_of"], "evidence_as_of") == instant(evidence.get("captured_at"), "captured_at"),
            "evidence_as_of differs from captured_at")
    if books.keys() != universe:
        raise ReviewIssue("INCOMPLETE_DECISIONS", "decisions",
                          "Match every requested orderbook exactly." if "action_review" in packet else
                          "Supply one decision for each instrument in the full evidence universe, including unchanged books.")
    return clock, books, blockers


def assemble_review_packet(
    proposal: Row, evidence: Row, *, as_of: datetime, previous: Row | None = None,
) -> Row:
    """Bind analyst terms to validated evidence; never infer a decision, readiness or approval."""
    require(isinstance(proposal, dict), "proposal must be an object")
    registry = "registry_actions" in proposal
    _fields(proposal, _PROPOSAL | {"registry_actions"} if registry else _PROPOSAL, "proposal")
    require(isinstance(evidence, dict), "evidence must be an object")
    tenant, account = exact_scope(evidence)
    packet = {
        **proposal, "schema_version": 1, "revision": 1, "tenant_session_id": tenant, "account_id": account,
        "evidence_as_of": evidence.get("captured_at"), "evidence_fingerprint": evidence.get("evidence_fingerprint"),
    }
    if review_mode(evidence) == "operational":
        packet["review_mode"] = "operational"
    if "action_review" in evidence:
        packet["action_review"] = evidence["action_review"]
    if registry:
        packet["registry_fingerprint"] = evidence.get("registry_fingerprint")
    if previous is not None:
        _predecessor(packet, previous)
        packet.update(revision=previous["revision"] + 1, predecessor_digest=digest(previous))
    _bound_packet(packet, evidence, as_of)
    packet = deepcopy(packet)
    packet["decisions"].sort(key=lambda row: row["orderbook_id"])
    return packet


def validate_review_packet(
    packet: Row, evidence: Row, *, as_of: datetime, previous: Row | None = None, verdict: Row | None = None,
) -> Row:
    """Check original evidence, complete decisions, immediate lineage and an optional exact verdict."""
    clock, books, blockers = _bound_packet(packet, evidence, as_of)
    changes = _changes(packet, books, previous)
    packet_digest = digest(packet)
    if packet["unresolved_risks"]:
        blockers.add("UNRESOLVED_RISKS")
    if any(row["disposition"] == "EVIDENCE_BLOCKED" for row in books.values()):
        blockers.add("DECISION_EVIDENCE_BLOCKED")
    # A complete order proposal can be challenged about observed audit findings.
    # Those findings still prevent acceptance, even if a reviewer says APPROVE.
    consultation = "action_review" in packet and bool(blockers) and not packet["unresolved_risks"]
    ready = not blockers
    status = "READY_FOR_REVIEW" if ready else "BLOCKED"
    if consultation and verdict is None:
        status = "READY_FOR_CONSULTATION"
    if verdict is not None:
        _verdict(verdict, packet, packet_digest, clock)
        result = verdict["result"]
        if result != "APPROVE":
            blockers.add(f"REVIEW_{result}")
        if ready:
            status = "APPROVED" if result == "APPROVE" else result
    review = verdict or {}
    category = "none"
    if "registry_actions" in packet:
        category = "registry"
    elif any(row["actions"] for row in books.values()):
        category = "broker"
    return {
        "action_category": category, "review_mode": review_mode(packet),
        "registry_mutation": False, "governance_review_eligible": False,
        "packet_digest": packet_digest, "status": status, "ready_for_review": ready or status == "READY_FOR_CONSULTATION",
        **({"review_purpose": "action", "consultation_only": consultation} if "action_review" in packet else {}),
        "review_accepted": status == "APPROVED", "material_changes": changes,
        "reviewer_model": review.get("reviewer_model"), "fallback_used": review.get("fallback_used"),
        "fallback_reason": review.get("fallback_reason"), "findings": review.get("findings", []),
        "blockers": sorted(blockers), "trade_authority": False, "broker_mutation": False,
    }
