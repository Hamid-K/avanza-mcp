"""Reduce observed order events; no broker client, inference of fills or outer retries."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from avanza_mcp.review_contract import exact_scope, instant, require, text

_STOCKHOLM = ZoneInfo("Europe/Stockholm")
_TERMINAL = {"CANCELLED", "EXPIRED", "FILLED", "REJECTED"}
_TRANSITIONS = {
    "DRAFT": {"VALIDATED", "CANCELLED", "EXPIRED"},
    "VALIDATED": {"SUBMITTED", "CANCELLED", "EXPIRED", "REJECTED"},
    "SUBMITTED": {"ACCEPTED", "PARTIALLY_FILLED", *_TERMINAL},
    "ACCEPTED": {"PARTIALLY_FILLED", *_TERMINAL},
    "PARTIALLY_FILLED": {"PARTIALLY_FILLED", "CANCELLED", "EXPIRED", "FILLED"},
}


def quantity(value: Any) -> Decimal:
    require(type(value) in (str, int, float), "Invalid observed quantity.")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid observed quantity.") from exc
    require(result.is_finite() and result >= 0 and result.adjusted() < 18 and result.as_tuple().exponent >= -10,
            "Expected a finite nonnegative share quantity with supported precision.")
    return result


def expiry_issues(value: Any, as_of: datetime) -> list[str]:
    """Date validity is inclusive. A day boundary is not proof of broker cancellation."""
    try:
        end = date.fromisoformat(text(value, "valid_until"))
    except ValueError:
        return ["VALIDITY_UNKNOWN"]
    today = as_of.astimezone(_STOCKHOLM).date()
    if end < today:
        return ["PAST_VALIDITY_STILL_ACTIVE"]
    return ["EXPIRY_DUE"] if end <= today + timedelta(days=1) else []


def lifecycle(events: list[dict], scope: tuple[str, str], *, as_of: datetime) -> dict:
    """One observation per event ID; ordering comes from evidence, never JSON order."""
    require(isinstance(events, list) and as_of.utcoffset() is not None, "Invalid event input or clock.")
    seen, groups = {}, defaultdict(list)
    for event in events:
        require(exact_scope(event) == scope, "Event scope mismatch.")
        event_id = text(event.get("event_id"), "event_id")
        if event_id in seen:
            require(event == seen[event_id], "Conflicting lifecycle event ID.")
            continue
        seen[event_id] = event
        observed = instant(event.get("observed_at"), "observed_at")
        require(observed <= as_of, "Lifecycle evidence is in the future.")
        groups[text(event.get("intent_id"), "intent_id")].append((observed, event))

    output, blockers, owners = [], set(), {}
    for intent, history in sorted(groups.items()):
        history.sort(key=lambda pair: pair[0])
        initial = history[0][1]
        book = text(initial.get("orderbook_id"), "orderbook_id")
        ordered = quantity(initial.get("ordered_volume"))
        require(ordered > 0, "An intent needs a positive observed ordered volume.")
        state, broker_id, last, filled = None, None, None, Decimal(0)
        issues = set()
        for observed, event in history:
            require(event.get("orderbook_id") == book and quantity(event.get("ordered_volume")) == ordered,
                    "Intent book or volume changed.")
            require(observed != last, "Ambiguous same-instant lifecycle order.")
            status = text(event.get("state"), "state")
            require(status in {*_TRANSITIONS, *_TERMINAL, "UNKNOWN"}, "Unsupported intent state.")
            if state is None and status not in {"DRAFT", "REJECTED", "UNKNOWN"}:
                issues.add("INCOMPLETE_HISTORY")
            elif state is not None and (state in _TERMINAL or (
                    status != "UNKNOWN" and status not in _TRANSITIONS.get(state, set()))):
                issues.add("CONTRADICTORY_TRANSITION")
            volume = quantity(event.get("filled_volume"))
            require(filled <= volume <= ordered, "Observed fill regressed or exceeded order.")
            if status == "FILLED":
                require(volume == ordered, "Full fill needs exact ordered volume.")
            elif status == "PARTIALLY_FILLED":
                require(0 < volume < ordered, "Partial fill needs a positive residual.")
            elif status in {"CANCELLED", "EXPIRED"}:
                require(volume < ordered, "A full fill cannot be cancelled or expired.")
            elif status != "UNKNOWN":
                require(not volume, "Only a fill event can establish filled volume.")
            if event.get("broker_id") is not None:
                current = text(event["broker_id"], "broker_id")
                require(broker_id in (None, current) and owners.setdefault(current, intent) == intent,
                        "Broker identity changed or assigned to multiple intents.")
                broker_id = current
            if status in {"ACCEPTED", "PARTIALLY_FILLED", "FILLED"} and not broker_id:
                issues.add("BROKER_ID_MISSING")
            if status in {"UNKNOWN", "REJECTED"}:
                issues.add(status)
            state, last, filled = status, observed, volume
        if state == "SUBMITTED":
            issues.add("READBACK_REQUIRED")
        if state in {"ACCEPTED", "PARTIALLY_FILLED"}:
            issues.update(expiry_issues(history[-1][1].get("valid_until"), as_of))
        output.append({"intent_id": intent, "orderbook_id": book, "broker_id": broker_id,
                       "state": "UNKNOWN" if "CONTRADICTORY_TRANSITION" in issues else state,
                       "observed_at": last.isoformat(), "filled_volume": str(filled),
                       "source_ids": [e["event_id"] for _, e in history], "blockers": sorted(issues)})
        blockers.update(issues)
    return {"intents": output, "blockers": sorted(blockers), "broker_mutation": False, "trade_authority": False}
