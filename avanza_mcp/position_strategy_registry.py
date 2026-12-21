"""Durable, account-scoped strategy plans for every tracked position.

The broker exposes holdings and orders, but it does not retain the investment
thesis, intended horizon, or reviewed aggregate exposure. This registry keeps
that control data locally and compares it with live holdings and order state.
It never authorizes or places a broker order.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from avanza_mcp.rendering import open_order_remaining_volume
from avanza_mcp.stoploss_strategy_registry import stoploss_strategy_fingerprint
from avanza_mcp.utils import scalar_number

REGISTRY_VERSION = 1
POSITION_STRATEGY_RECORDED = "RECORDED"
POSITION_STRATEGY_MISSING = "MISSING"
POSITION_STRATEGY_STALE_MISMATCH = "STALE_MISMATCH"
POSITION_STRATEGY_REGISTRY_UNAVAILABLE = "REGISTRY_UNAVAILABLE"

POSITION_PROTECTION_VALID = "VALID"
POSITION_PROTECTION_MISSING = "MISSING"
POSITION_PROTECTION_INVALID = "INVALID"
POSITION_PROTECTION_CONTRADICTION = "CONTRADICTION"
POSITION_PROTECTION_REPAIR_REQUIRED = "REPAIR_REQUIRED"
POSITION_PROTECTION_REGISTRY_UNAVAILABLE = "REGISTRY_UNAVAILABLE"
POSITION_PROTECTION_CLASSIFICATIONS = frozenset(
    {
        "CALIBRATED_STOP_PROFIT_LADDER",
        "CORE_HOLD_EXCEPTION",
        "MARKER_EXCEPTION",
        "NAMED_EXCEPTION",
        "NON_STOP_ELIGIBLE",
        "REPAIR_REQUIRED",
    }
)
NO_STOP_EXCEPTION_CLASSIFICATIONS = frozenset(
    {
        "CORE_HOLD_EXCEPTION",
        "NAMED_EXCEPTION",
    }
)
NO_STOP_EXCEPTION_EVIDENCE_FIELDS = (
    "decision_at",
    "evidence_as_of",
    "next_review_at",
    "valid_until",
    "gap_risk_statement",
    "evidence_source_ids",
    "protection_choice",
)
NO_STOP_PROTECTION_CHOICES = frozenset(
    {
        "TACTICAL_PROFIT_SLICE",
        "WIDER_CALIBRATED_CORE_ROW",
        "DELIBERATELY_UNPROTECTED_CORE",
    }
)
NON_STOP_ELIGIBLE_EVIDENCE_FIELDS = (
    "evidence_as_of",
    "valid_until",
    "capability_statement",
    "evidence_source_ids",
)

_LIVE_STATE_FIELDS = (
    "account_id",
    "orderbook_id",
    "holding",
    "active_buy_volume",
    "active_sell_volume",
    "active_buy_count",
    "active_sell_count",
    "open_buy_volume",
    "open_sell_volume",
    "open_buy_count",
    "open_sell_count",
)
_STOP_EXPOSURE_FIELDS = {
    "active_buy_volume",
    "active_sell_volume",
    "active_buy_count",
    "active_sell_count",
}
_OPEN_ORDER_EXPOSURE_FIELDS = {
    "open_buy_volume",
    "open_sell_volume",
    "open_buy_count",
    "open_sell_count",
}
# Row attestations detect a changed order, but are not numeric fingerprint fields.
_OPEN_ORDER_DRIFT_FIELDS = _OPEN_ORDER_EXPOSURE_FIELDS | {"open_order_rows"}
_POSITION_AUDIT_EXCEPTION_ALLOWED_FIELDS = {"holding"}
_POSITION_AUDIT_EXCEPTION_KINDS = {
    "USER_CONTROLLED_ALLOCATION",
    "POST_MANUAL_EXIT_DRIFT",
}
_TERMINAL_ORDER_STATUSES = {
    "CANCELLED",
    "CANCELED",
    "COMPLETED",
    "DELETED",
    "ERROR",
    "EXECUTED",
    "EXPIRED",
    "FAILED",
    "FAULTY",
    "FELAKTIG",
    "FILLED",
    "REJECTED",
    "SETTLED",
}
_REQUIRED_PLAN_TEXT_FIELDS = (
    "instrument",
    "strategy_class",
    "horizon",
    "thesis",
    "gate",
    "audit_status",
    "recommendation",
    "priority",
    "bucket",
    "stance",
    "next_gate",
    "protection_classification",
    "protection_reason",
)
_OPTIONAL_PLAN_TEXT_FIELDS = (
    "ticker",
    "venue",
)
_PLAN_TEXT_FIELDS = (
    *_REQUIRED_PLAN_TEXT_FIELDS,
    *_OPTIONAL_PLAN_TEXT_FIELDS,
)
_TYPED_PLAN_FIELDS = (
    "no_stop_exception_evidence",
    "non_stop_eligible_evidence",
    "pending_protection",
    "protection_target_antal",
    "retained_core_antal",
)


def _normalize_audit_exception(value: Any) -> dict[str, Any] | None:
    """Validate metadata that explains intentional drift without clearing it."""

    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("audit_exception must be an object or null.")
    kind = _normalized_token(value.get("kind"))
    reason = str(value.get("reason") or "").strip()
    owner = str(value.get("owner") or "").strip()
    review_due = str(value.get("review_due") or "").strip()
    allowed_fields = value.get("allowed_mismatches")
    if kind not in _POSITION_AUDIT_EXCEPTION_KINDS:
        raise ValueError(
            "audit_exception.kind must be USER_CONTROLLED_ALLOCATION or "
            "POST_MANUAL_EXIT_DRIFT."
        )
    if not reason or not owner or not review_due:
        raise ValueError(
            "audit_exception requires reason, owner, and review_due."
        )
    if not isinstance(allowed_fields, list) or not allowed_fields:
        raise ValueError("audit_exception.allowed_mismatches must be a non-empty list.")
    normalized_fields = sorted({_normalized_token(field).lower() for field in allowed_fields})
    if not set(normalized_fields).issubset(_POSITION_AUDIT_EXCEPTION_ALLOWED_FIELDS):
        raise ValueError("audit_exception may acknowledge holding drift only.")
    return {
        "kind": kind,
        "reason": reason,
        "owner": owner,
        "review_due": review_due,
        "allowed_mismatches": normalized_fields,
        "rebaseline_authorized": False,
    }


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalized_token(value: Any) -> str:
    return str(value or "").strip().upper().replace("-", "_").replace(" ", "_")


def _normalized_number(value: Any) -> float:
    parsed = scalar_number(value)
    return round(float(parsed or 0.0), 8)


def _normalized_count(value: Any) -> int:
    parsed = scalar_number(value)
    if parsed is None or float(parsed) < 0 or not float(parsed).is_integer():
        raise ValueError(f"Expected a non-negative integer count, got {value!r}.")
    return int(parsed)


def _aware_timestamp(value: Any) -> datetime | None:
    """Parse an ISO timestamp only when it carries an explicit UTC offset."""

    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _normalized_source_ids(value: Any) -> list[str] | None:
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(item, str) for item in value):
        return None
    normalized = [item.strip() for item in value]
    if any(not item for item in normalized) or len(set(normalized)) != len(normalized):
        return None
    return normalized


def _no_stop_exception_evidence_evaluation(
    value: Any,
    *,
    now: datetime | None = None,
) -> tuple[str, dict[str, Any] | None, list[str]]:
    """Validate a closed, current no-stop decision without inferring prose."""

    if value is None:
        return "MISSING", None, list(NO_STOP_EXCEPTION_EVIDENCE_FIELDS)
    if not isinstance(value, dict):
        return "INVALID", None, ["no_stop_exception_evidence must be an object"]

    missing = [field for field in NO_STOP_EXCEPTION_EVIDENCE_FIELDS if field not in value]
    unknown = sorted(set(value) - set(NO_STOP_EXCEPTION_EVIDENCE_FIELDS))
    issues = [f"unexpected field: {field}" for field in unknown]
    if missing:
        return "MISSING", None, [*missing, *issues]

    normalized = {
        "decision_at": (
            value.get("decision_at", "").strip()
            if isinstance(value.get("decision_at"), str)
            else ""
        ),
        "evidence_as_of": (
            value.get("evidence_as_of", "").strip()
            if isinstance(value.get("evidence_as_of"), str)
            else ""
        ),
        "next_review_at": (
            value.get("next_review_at", "").strip()
            if isinstance(value.get("next_review_at"), str)
            else ""
        ),
        "valid_until": (
            value.get("valid_until", "").strip()
            if isinstance(value.get("valid_until"), str)
            else ""
        ),
        "gap_risk_statement": (
            value.get("gap_risk_statement", "").strip()
            if isinstance(value.get("gap_risk_statement"), str)
            else ""
        ),
        "evidence_source_ids": _normalized_source_ids(value.get("evidence_source_ids")),
        "protection_choice": (
            _normalized_token(value.get("protection_choice"))
            if isinstance(value.get("protection_choice"), str)
            else ""
        ),
    }
    timestamps = {
        field: _aware_timestamp(normalized[field])
        for field in ("decision_at", "evidence_as_of", "next_review_at", "valid_until")
    }
    for field, parsed in timestamps.items():
        if parsed is None:
            issues.append(f"{field} must be a timezone-aware ISO timestamp")
    if not normalized["gap_risk_statement"]:
        issues.append("gap_risk_statement must be nonblank")
    if normalized["evidence_source_ids"] is None:
        issues.append("evidence_source_ids must be a nonempty unique string array")
    if normalized["protection_choice"] not in NO_STOP_PROTECTION_CHOICES:
        issues.append(
            "protection_choice must be TACTICAL_PROFIT_SLICE, "
            "WIDER_CALIBRATED_CORE_ROW, or DELIBERATELY_UNPROTECTED_CORE"
        )

    reference_now = now or datetime.now(timezone.utc)
    evidence_as_of = timestamps["evidence_as_of"]
    decision_at = timestamps["decision_at"]
    next_review_at = timestamps["next_review_at"]
    valid_until = timestamps["valid_until"]
    if evidence_as_of is not None and decision_at is not None:
        if evidence_as_of > decision_at:
            issues.append("evidence_as_of must be at or before decision_at")
    if decision_at is not None and decision_at > reference_now:
        issues.append("decision_at must not be future-dated")
    if evidence_as_of is not None and evidence_as_of > reference_now:
        issues.append("evidence_as_of must not be future-dated")
    if decision_at is not None and next_review_at is not None:
        if next_review_at <= decision_at:
            issues.append("next_review_at must be after decision_at")
    if next_review_at is not None and valid_until is not None:
        if valid_until < next_review_at:
            issues.append("valid_until must be at or after next_review_at")
    if issues:
        return "INVALID", normalized, issues

    elapsed = []
    if next_review_at is not None and next_review_at <= reference_now:
        elapsed.append("next_review_at has elapsed")
    if valid_until is not None and valid_until <= reference_now:
        elapsed.append("valid_until has elapsed")
    if elapsed:
        return "EXPIRED", normalized, elapsed
    return "CURRENT", normalized, []


def _non_stop_eligible_evidence_evaluation(
    value: Any,
    *,
    now: datetime | None = None,
) -> tuple[str, dict[str, Any] | None, list[str]]:
    """Validate dated, sourced evidence that the broker cannot use a stop."""

    if value is None:
        return "MISSING", None, list(NON_STOP_ELIGIBLE_EVIDENCE_FIELDS)
    if not isinstance(value, dict):
        return "INVALID", None, ["non_stop_eligible_evidence must be an object"]

    missing = [field for field in NON_STOP_ELIGIBLE_EVIDENCE_FIELDS if field not in value]
    unknown = sorted(set(value) - set(NON_STOP_ELIGIBLE_EVIDENCE_FIELDS))
    issues = [f"unexpected field: {field}" for field in unknown]
    if missing:
        return "MISSING", None, [*missing, *issues]

    normalized = {
        "evidence_as_of": (
            value.get("evidence_as_of", "").strip()
            if isinstance(value.get("evidence_as_of"), str)
            else ""
        ),
        "valid_until": (
            value.get("valid_until", "").strip()
            if isinstance(value.get("valid_until"), str)
            else ""
        ),
        "capability_statement": (
            value.get("capability_statement", "").strip()
            if isinstance(value.get("capability_statement"), str)
            else ""
        ),
        "evidence_source_ids": _normalized_source_ids(value.get("evidence_source_ids")),
    }
    evidence_as_of = _aware_timestamp(normalized["evidence_as_of"])
    valid_until = _aware_timestamp(normalized["valid_until"])
    if evidence_as_of is None:
        issues.append("evidence_as_of must be a timezone-aware ISO timestamp")
    if valid_until is None:
        issues.append("valid_until must be a timezone-aware ISO timestamp")
    if not normalized["capability_statement"]:
        issues.append("capability_statement must be nonblank")
    if normalized["evidence_source_ids"] is None:
        issues.append("evidence_source_ids must be a nonempty unique string array")
    reference_now = now or datetime.now(timezone.utc)
    if evidence_as_of is not None and evidence_as_of > reference_now:
        issues.append("evidence_as_of must not be future-dated")
    if evidence_as_of is not None and valid_until is not None:
        if valid_until <= evidence_as_of:
            issues.append("valid_until must be after evidence_as_of")
    if issues:
        return "INVALID", normalized, issues
    if valid_until is not None and valid_until <= reference_now:
        return "EXPIRED", normalized, ["valid_until has elapsed"]
    return "CURRENT", normalized, []


def _quantity(value: Any, label: str) -> Decimal:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{label} must be a finite nonnegative number.")
    return Decimal(str(value))


def _exact_fingerprint(row: dict[str, Any]) -> None:
    for field in _LIVE_STATE_FIELDS:
        raw = row.get(field)
        if field in {"account_id", "orderbook_id"}:
            if not isinstance(raw, str) or not raw or raw != raw.strip():
                raise ValueError(f"Exact live fingerprint needs {field}.")
            continue
        quantity = _quantity(raw, field)
        if quantity != Decimal(str(_normalized_number(raw))):
            raise ValueError(f"Unrepresentable live fingerprint {field}.")
        if field.endswith("_count") and quantity != int(quantity):
            raise ValueError(f"Invalid live fingerprint {field}.")
    for group in ("active_buy", "active_sell", "open_buy", "open_sell"):
        if bool(row[group + "_volume"]) != bool(row[group + "_count"]):
            raise ValueError(f"Inconsistent {group} volume and count.")


def _pending_review(
    value: Any, state: dict[str, Any], *, post_sale_matched: bool = False, now: datetime | None = None,
) -> tuple[str, list[str]]:
    fields = {"target_sell_antal", "retained_core_antal", "decision_at",
              "next_review_at", "evidence_source_ids"}
    if not isinstance(value, dict) or set(value) != fields:
        return "INVALID", ["pending_protection requires exactly " + ", ".join(sorted(fields))]
    try:
        _exact_fingerprint(state)
        target = _quantity(value["target_sell_antal"], "target_sell_antal")
        if target != Decimal(str(_normalized_number(value["target_sell_antal"]))):
            raise ValueError("Unrepresentable pending target_sell_antal.")
        core = _quantity(value["retained_core_antal"], "retained_core_antal")
        if core != Decimal(str(_normalized_number(value["retained_core_antal"]))):
            raise ValueError("Unrepresentable pending retained_core_antal.")
    except ValueError as exc:
        return "INVALID", [str(exc)]
    decision = _aware_timestamp(value["decision_at"])
    review = _aware_timestamp(value["next_review_at"])
    now = now or datetime.now(timezone.utc)
    if not decision or not review or decision > now or review <= decision:
        return "INVALID", ["pending_protection requires an aware nonfuture decision_at and later next_review_at"]
    if _normalized_source_ids(value["evidence_source_ids"]) is None:
        return "INVALID", ["pending_protection requires unique nonblank evidence_source_ids"]
    active = Decimal(str(state["active_sell_volume"]))
    if target + core != Decimal(str(state["holding"])) or not (active < target or post_sale_matched and active == target > 0):
        return "CONTRADICTION", ["pending_protection requires held = target + core and active SELL below target"]
    if active + Decimal(str(state["open_sell_volume"])) > target:
        return "CONTRADICTION", ["active and open SELL Antal exceed pending_protection target"]
    if review <= now:
        return "EXPIRED", ["pending_protection next_review_at has elapsed; review required"]
    return "CURRENT", []


def _position_protection_evaluation(
    plan: dict[str, Any] | None,
    live_state: dict[str, Any],
    *, now: datetime | None = None,
) -> tuple[str, list[str]]:
    """Validate explicit protection semantics against the exact live row."""

    plan = plan if isinstance(plan, dict) else {}
    classification = _normalized_token(plan.get("protection_classification"))
    reason = str(plan.get("protection_reason") or "").strip()
    if not classification or not reason:
        missing = []
        if not classification:
            missing.append("protection_classification")
        if not reason:
            missing.append("protection_reason")
        return POSITION_PROTECTION_MISSING, missing
    if classification not in POSITION_PROTECTION_CLASSIFICATIONS:
        return POSITION_PROTECTION_INVALID, [
            f"unsupported protection_classification {classification!r}"
        ]

    fingerprint = position_strategy_live_fingerprint(live_state)
    holding = float(fingerprint["holding"])
    active_sell_volume = float(fingerprint["active_sell_volume"])
    active_sell_count = int(fingerprint["active_sell_count"])
    has_active_sell = active_sell_volume > 0 or active_sell_count > 0
    missing: list[str] = []
    invalid: list[str] = []
    contradictions: list[str] = []

    pending = plan.get("pending_protection")
    if pending is not None:
        if classification != "REPAIR_REQUIRED":
            invalid.append("pending_protection is allowed only for REPAIR_REQUIRED")
        pending_status, issues = _pending_review(pending, live_state, now=now)
        if pending_status == "INVALID":
            invalid.extend(issues)
        elif pending_status == "CONTRADICTION":
            contradictions.extend(issues)

    no_stop_value = plan.get("no_stop_exception_evidence")
    no_stop_required = bool(
        holding > 1
        and not has_active_sell
        and classification in NO_STOP_EXCEPTION_CLASSIFICATIONS
    )
    if no_stop_required or no_stop_value is not None:
        evidence_status, _, evidence_issues = (
            _no_stop_exception_evidence_evaluation(no_stop_value, now=now)
        )
        if evidence_status == "MISSING":
            missing.extend(
                f"no_stop_exception_evidence.{issue}" for issue in evidence_issues
            )
        elif evidence_status in {"INVALID", "EXPIRED"}:
            invalid.extend(
                f"no_stop_exception_evidence.{issue}" for issue in evidence_issues
            )
        if (
            no_stop_value is not None
            and classification not in NO_STOP_EXCEPTION_CLASSIFICATIONS
        ):
            invalid.append(
                "no_stop_exception_evidence is allowed only for "
                "CORE_HOLD_EXCEPTION or NAMED_EXCEPTION"
            )

    non_stop_value = plan.get("non_stop_eligible_evidence")
    if classification == "NON_STOP_ELIGIBLE" or non_stop_value is not None:
        eligibility_status, _, eligibility_issues = (
            _non_stop_eligible_evidence_evaluation(non_stop_value, now=now)
        )
        if eligibility_status == "MISSING":
            missing.extend(
                f"non_stop_eligible_evidence.{issue}" for issue in eligibility_issues
            )
        elif eligibility_status in {"INVALID", "EXPIRED"}:
            invalid.extend(
                f"non_stop_eligible_evidence.{issue}" for issue in eligibility_issues
            )
        if non_stop_value is not None and classification != "NON_STOP_ELIGIBLE":
            invalid.append(
                "non_stop_eligible_evidence is allowed only for NON_STOP_ELIGIBLE"
            )

    target_raw = plan.get("protection_target_antal")
    retained_raw = plan.get("retained_core_antal")
    target_supplied = target_raw is not None
    retained_supplied = retained_raw is not None
    target = scalar_number(target_raw) if not isinstance(target_raw, bool) else None
    retained = scalar_number(retained_raw) if not isinstance(retained_raw, bool) else None

    if classification == "CALIBRATED_STOP_PROFIT_LADDER":
        if active_sell_volume <= 0 or active_sell_count <= 0:
            contradictions.append(
                "CALIBRATED_STOP_PROFIT_LADDER requires active SELL volume and count"
            )
        if not target_supplied:
            missing.append("protection_target_antal")
        elif target is None or float(target) <= 0:
            invalid.append("protection_target_antal must be a positive number")
        if not retained_supplied:
            missing.append("retained_core_antal")
        elif retained is None or float(retained) < 0:
            invalid.append("retained_core_antal must be a non-negative number")
        if target is not None and retained is not None:
            normalized_target = _normalized_number(target)
            normalized_retained = _normalized_number(retained)
            if _normalized_number(normalized_target + normalized_retained) != holding:
                contradictions.append(
                    "protection_target_antal plus retained_core_antal must equal live holding"
                )
            if active_sell_volume < normalized_target:
                contradictions.append(
                    "active SELL Antal is below protection_target_antal"
                )
            elif active_sell_volume > normalized_target:
                contradictions.append(
                    "active SELL Antal exceeds protection_target_antal"
                )
    elif classification in {
        "CORE_HOLD_EXCEPTION",
        "MARKER_EXCEPTION",
        "NAMED_EXCEPTION",
        "NON_STOP_ELIGIBLE",
    }:
        if has_active_sell:
            contradictions.append(
                f"{classification} cannot coexist with an active SELL stop"
            )

    if classification != "CALIBRATED_STOP_PROFIT_LADDER" and (
        target_supplied or retained_supplied
    ):
        invalid.append(
            "protection_target_antal and retained_core_antal are allowed only for "
            "CALIBRATED_STOP_PROFIT_LADDER"
        )

    if classification == "MARKER_EXCEPTION" and holding > 1:
        contradictions.append("MARKER_EXCEPTION requires live holding at or below one")

    no_stop_evidence_status, normalized_no_stop, _ = (
        _no_stop_exception_evidence_evaluation(no_stop_value, now=now)
        if no_stop_value is not None
        else ("NOT_APPLICABLE", None, [])
    )
    protection_choice = (
        str((normalized_no_stop or {}).get("protection_choice") or "")
        if no_stop_evidence_status == "CURRENT"
        else ""
    )

    if missing:
        return POSITION_PROTECTION_MISSING, missing
    if invalid:
        return POSITION_PROTECTION_INVALID, invalid
    if contradictions:
        return POSITION_PROTECTION_CONTRADICTION, contradictions
    if (
        no_stop_required
        and protection_choice
        in {"TACTICAL_PROFIT_SLICE", "WIDER_CALIBRATED_CORE_ROW"}
    ):
        return POSITION_PROTECTION_REPAIR_REQUIRED, [
            f"{protection_choice} requires an exact calibrated target and active broker SELL row"
        ]
    if classification == "REPAIR_REQUIRED":
        if pending is not None and pending_status == "EXPIRED":
            return POSITION_PROTECTION_REPAIR_REQUIRED, issues
        return POSITION_PROTECTION_REPAIR_REQUIRED, []
    return POSITION_PROTECTION_VALID, []


def _broker_sell_protection_evaluation(row: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Measure actual broker SELL protection without changing plan validity.

    A reviewed exception may be classification-valid while still having no
    broker protection. Material scope is deliberately narrow and deterministic:
    a live holding above one unit, excluding only an explicit
    NON_STOP_ELIGIBLE classification. This excludes one-unit markers while
    keeping named exceptions, missing plans, and invalid classifications in the
    fail-closed broker-protection scope.
    """

    fingerprint = position_strategy_live_fingerprint(row)
    plan = row.get("position_strategy")
    plan = plan if isinstance(plan, dict) else {}
    classification = _normalized_token(plan.get("protection_classification"))
    holding = float(fingerprint["holding"])
    active_sell_volume = float(fingerprint["active_sell_volume"])
    active_sell_count = int(fingerprint["active_sell_count"])
    non_stop_evidence_status, _, non_stop_evidence_issues = (
        _non_stop_eligible_evidence_evaluation(
            plan.get("non_stop_eligible_evidence"), now=now
        )
        if classification == "NON_STOP_ELIGIBLE"
        else ("NOT_APPLICABLE", None, [])
    )
    verified_non_stop_eligible = bool(
        classification == "NON_STOP_ELIGIBLE"
        and non_stop_evidence_status == "CURRENT"
    )
    material_stop_eligible = holding > 1 and not verified_non_stop_eligible
    has_active_sell = active_sell_volume > 0 and active_sell_count > 0
    protected_holding = (
        min(holding, active_sell_volume)
        if material_stop_eligible and has_active_sell
        else 0.0
    )
    fully_protected = bool(
        material_stop_eligible
        and has_active_sell
        and active_sell_volume >= holding
    )
    zero_sell_material = bool(material_stop_eligible and not has_active_sell)

    evidence_applicable = bool(
        zero_sell_material
        and classification in NO_STOP_EXCEPTION_CLASSIFICATIONS
    )
    evidence_status, _, evidence_issues = (
        _no_stop_exception_evidence_evaluation(
            plan.get("no_stop_exception_evidence"), now=now
        )
        if evidence_applicable
        else ("NOT_APPLICABLE", None, [])
    )
    protection_choice = _normalized_token(
        (plan.get("no_stop_exception_evidence") or {}).get("protection_choice")
        if isinstance(plan.get("no_stop_exception_evidence"), dict)
        else None
    )
    protection_action_required = bool(
        evidence_applicable
        and protection_choice
        in {"TACTICAL_PROFIT_SLICE", "WIDER_CALIBRATED_CORE_ROW"}
        and not has_active_sell
    )

    target = scalar_number(plan.get("protection_target_antal"))
    retained = scalar_number(plan.get("retained_core_antal"))
    pending = plan.get("pending_protection")
    pending_metrics = {}
    if pending is not None:
        review, _ = _pending_review(pending, row, now=now)
        if isinstance(pending, dict):
            target = scalar_number(pending.get("target_sell_antal"))
            retained = scalar_number(pending.get("retained_core_antal"))
        gap = _normalized_number(target - active_sell_volume) if target is not None else None
        pending_metrics = {
            "pending_protection": pending,
            "pending_protection_review_status": review,
            "pending_sell_gap_antal": max(0.0, gap) if gap is not None else None,
            "trade_authority": False,
        }
        if gap is None or review == "INVALID":
            target_coverage_status = "INVALID"
        elif gap < 0:
            target_coverage_status = "OVERCOVERED"
        elif fingerprint["open_sell_volume"] > gap:
            target_coverage_status = "OVERCOMMITTED"
        elif gap > 0:
            target_coverage_status = "UNDERCOVERED"
        else:
            target_coverage_status = "REVIEW_REQUIRED"
    elif has_active_sell and classification != "CALIBRATED_STOP_PROFIT_LADDER":
        target_coverage_status = "MISSING"
    elif classification == "CALIBRATED_STOP_PROFIT_LADDER" and (
        target is None or retained is None
    ):
        target_coverage_status = "MISSING"
    elif (classification == "CALIBRATED_STOP_PROFIT_LADDER"
          and active_sell_volume <= target
          and _normalized_number(active_sell_volume + fingerprint["open_sell_volume"]) > target):
        target_coverage_status = "OVERCOMMITTED"
    elif classification == "CALIBRATED_STOP_PROFIT_LADDER" and (
        active_sell_volume < _normalized_number(target)
    ):
        target_coverage_status = "UNDERCOVERED"
    elif classification == "CALIBRATED_STOP_PROFIT_LADDER" and (
        active_sell_volume > _normalized_number(target)
    ):
        target_coverage_status = "OVERCOVERED"
    elif classification == "CALIBRATED_STOP_PROFIT_LADDER":
        target_coverage_status = (
            "ROW_MISMATCH" if "active_sell_rows" in row.get("position_strategy_mismatches", [])
            else "MATCHED"
        )
    elif material_stop_eligible and not (
        evidence_status == "CURRENT" and protection_choice == "DELIBERATELY_UNPROTECTED_CORE"
    ):
        target_coverage_status = "MISSING"
    else:
        target_coverage_status = "NOT_APPLICABLE"

    if not material_stop_eligible:
        status = "EXCLUDED"
    elif not has_active_sell:
        status = "MISSING"
    elif fully_protected:
        status = "FULL"
    else:
        status = "PARTIAL"

    return {
        **pending_metrics,
        "status": status,
        "material_stop_eligible": material_stop_eligible,
        "broker_sell_present": bool(material_stop_eligible and has_active_sell),
        "broker_sell_protected": bool(material_stop_eligible and has_active_sell),
        "broker_sell_fully_protected": fully_protected,
        "strategy_target_coverage_status": target_coverage_status,
        "target_coverage_state": (
            "NO_ACTIVE_SELL" if target_coverage_status == "UNDERCOVERED" and not has_active_sell
            else target_coverage_status
        ),
        "strategy_target_coverage_complete": (
            target_coverage_status in {"MATCHED", "NOT_APPLICABLE"}
        ),
        "protection_target_antal": (
            _normalized_number(target) if target is not None else None
        ),
        "retained_core_antal": (
            _normalized_number(retained) if retained is not None else None
        ),
        "broker_protection_review_required": zero_sell_material,
        "held_antal": holding,
        "active_sell_row_count": active_sell_count,
        "active_sell_antal": active_sell_volume,
        "protected_antal": _normalized_number(protected_holding),
        "unprotected_antal": _normalized_number(
            holding - protected_holding if material_stop_eligible else 0.0
        ),
        "no_stop_exception_evidence_status": evidence_status,
        "no_stop_exception_evidence_complete": (
            evidence_status == "CURRENT" if evidence_applicable else None
        ),
        "no_stop_exception_evidence_issues": evidence_issues,
        "no_stop_exception_decision_current": evidence_status == "CURRENT",
        "no_stop_exception_protection_choice": protection_choice or None,
        "no_stop_exception_protection_action_required": (
            protection_action_required if evidence_applicable else None
        ),
        "non_stop_eligible_verified": verified_non_stop_eligible,
        "non_stop_eligible_evidence_status": non_stop_evidence_status,
        "non_stop_eligible_evidence_complete": (
            non_stop_evidence_status == "CURRENT"
            if classification == "NON_STOP_ELIGIBLE"
            else None
        ),
        "non_stop_eligible_evidence_issues": non_stop_evidence_issues,
    }


def _row_account_id(row: dict[str, Any]) -> str:
    return str(
        row.get("account_id")
        or row.get("Account ID")
        or row.get("accountId")
        or ""
    ).strip()


def _row_orderbook_id(row: dict[str, Any]) -> str:
    return str(
        row.get("orderbook_id")
        or row.get("order_book_id")
        or row.get("Order Book ID")
        or row.get("orderBookId")
        or ""
    ).strip()


def _validated_orderbook_scope(
    orderbook_ids: Iterable[str] | None,
) -> frozenset[str] | None:
    if orderbook_ids is None:
        return None
    if isinstance(orderbook_ids, (str, bytes, dict)):
        raise ValueError("orderbook_ids must be a nonempty iterable of strings.")
    tokens: set[str] = set()
    for value in orderbook_ids:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("orderbook_ids must contain only nonblank strings.")
        tokens.add(value.strip())
    if not tokens:
        raise ValueError("orderbook_ids must not be empty.")
    return frozenset(tokens)


def _row_stock(row: dict[str, Any]) -> str:
    return str(
        row.get("stock")
        or row.get("Stock")
        or row.get("instrument")
        or row.get("instrument_name")
        or ""
    ).strip()


def _row_side(row: dict[str, Any]) -> str:
    return _normalized_token(row.get("side") or row.get("Side"))


def _exposure_sum(previous: float, quantity: Decimal) -> float:
    """Do not round away outstanding shares in the aggregate fingerprint."""
    total = Decimal(str(previous)) + quantity
    value = round(float(total), 8)
    if Decimal(str(value)) != total:
        raise ValueError("Unrepresentable live exposure quantity.")
    return value


def _row_stop_loss_id(row: dict[str, Any]) -> str:
    return str(
        row.get("stop_loss_id")
        or row.get("Stop Loss ID")
        or row.get("stopLossId")
        or row.get("id")
        or ""
    ).strip()


def _is_active_stop(row: dict[str, Any]) -> bool:
    return _normalized_token(row.get("status") or row.get("Status")) == "ACTIVE"


def _is_active_open_order(row: dict[str, Any]) -> bool:
    status = _normalized_token(row.get("status") or row.get("Status") or row.get("state"))
    return status not in _TERMINAL_ORDER_STATUSES


def position_strategy_live_fingerprint(row: dict[str, Any]) -> dict[str, Any]:
    """Normalize the live holdings and aggregate order state used for drift."""

    return {
        "account_id": _row_account_id(row),
        "orderbook_id": _row_orderbook_id(row),
        "holding": _normalized_number(row.get("holding", row.get("volume"))),
        "active_buy_volume": _normalized_number(row.get("active_buy_volume")),
        "active_sell_volume": _normalized_number(row.get("active_sell_volume")),
        "active_buy_count": _normalized_count(row.get("active_buy_count", 0)),
        "active_sell_count": _normalized_count(row.get("active_sell_count", 0)),
        "open_buy_volume": _normalized_number(row.get("open_buy_volume")),
        "open_sell_volume": _normalized_number(row.get("open_sell_volume")),
        "open_buy_count": _normalized_count(row.get("open_buy_count", 0)),
        "open_sell_count": _normalized_count(row.get("open_sell_count", 0)),
    }


_CAMPAIGN_REQUIRED_FIELDS = (
    "campaign_id",
    "approved_baseline_antal",
    "frozen_core_floor_antal",
    "cumulative_sale_allowance_antal",
    "sale_consumed_before_history_antal",
    "approval_source_id",
)


def _validated_existing_campaign(value: Any) -> dict[str, Any] | None:
    """Keep approved campaign constants immutable across position reviews."""

    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("Existing campaign must be an object.")
    missing = [field for field in _CAMPAIGN_REQUIRED_FIELDS if field not in value]
    if missing:
        raise ValueError("Existing campaign is incomplete: " + ", ".join(missing))
    if not all(isinstance(value[key], str) and value[key].strip() for key in ("campaign_id", "approval_source_id")):
        raise ValueError("Existing campaign needs stable identity and approval source.")
    numbers: dict[str, Decimal] = {}
    for field in _CAMPAIGN_REQUIRED_FIELDS[1:5]:
        raw = value[field]
        numbers[field] = _quantity(raw, f"Existing campaign {field}")
    baseline = numbers["approved_baseline_antal"]
    floor = numbers["frozen_core_floor_antal"]
    allowance = numbers["cumulative_sale_allowance_antal"]
    consumed = numbers["sale_consumed_before_history_antal"]
    if baseline <= 0 or floor > baseline or allowance > baseline - floor or consumed > allowance:
        raise ValueError("Existing campaign baseline, floor, or sale allowance conflicts.")
    return value


def _campaign_consumed(campaign: dict, history: list | None) -> Decimal:
    """Charge only sales after this immutable baseline; legacy campaigns start at row zero."""
    offset = campaign.get("baseline_history_offset", 0)
    if not isinstance(history, list) or type(offset) is not int or not 0 <= offset <= len(history):
        raise ValueError("Invalid campaign baseline history offset.")
    if ("baseline_history_offset" in campaign or "baseline_history_fingerprint" in campaign) and (
        "baseline_history_offset" not in campaign or campaign.get("baseline_history_fingerprint") != _digest(history[:offset])
    ):
        raise ValueError("Campaign history preceding the baseline has changed.")
    consumed = Decimal(str(campaign["sale_consumed_before_history_antal"]))
    seen = set()
    for i, row in enumerate(history):
        if not isinstance(row, dict):
            raise ValueError("Invalid campaign sale history.")
        ids = _sale_source_ids(row)
        if (not all(ids) or not seen.isdisjoint(ids)
            or "source_transactions" not in row and (
                row.get("source_transaction_id") != ids[0] or ids[0].lower().startswith("intra-day-")
            )):
            raise ValueError("Missing, ambiguous or repeated campaign sale source.")
        seen.update(ids)
        if i >= offset:
            sold = _quantity(row.get("source_antal"), "campaign history sale")
            if not sold or ("source_transactions" in row and sold != sum(
                _quantity(fill.get("source_antal"), "booked sale") for fill in row["source_transactions"]
            )):
                raise ValueError("Inconsistent booked campaign sale quantity.")
            consumed += sold
    return consumed


def campaign_pending_anchor(prior, fingerprint, scope):
    """Resolve the original pending plan from the immutable preimage of its next review."""
    history = prior.get("mixed_reconciliation_history", []) if isinstance(prior, dict) else []
    if (not _native_digest(fingerprint) or len(history) < 2 or history[0]["fingerprint"] != fingerprint
        or any(prior.get(k) != v for k, v in scope.items())):
        raise ValueError("Anchor must name the original pre-sale pending review for this exact position.")
    anchor = history[1]["prior_plan"]
    reviewed = history[0]["reviewed_plan"]
    stamp = _aware_timestamp(anchor.get("updated_at"))
    if (any(anchor.get(k) != v for k, v in scope.items()) or not stamp or stamp > datetime.now(timezone.utc)
        or anchor.get("protection_classification") != "REPAIR_REQUIRED" or anchor.get("campaign") is not None
        or anchor.get("campaign_history") or prior.get("campaign_history")
        or {k: v for k, v in anchor.items() if k != "updated_at"} != reviewed
        or not isinstance(anchor.get("pending_protection"), dict)):
        raise ValueError("Missing, changed or future pre-sale pending anchor.")
    return anchor


def _anchored_campaign_inventory(prior, scope, live, fingerprint, replay):
    anchor = campaign_pending_anchor(prior, fingerprint, scope)
    if (not isinstance(replay, dict) or replay.get("chronology_anchor") != anchor["updated_at"]
        or replay.get("chronology_complete") is not True or replay.get("pending_review_fingerprint") != fingerprint
        or any(replay.get(k) != v for k, v in scope.items())):
        raise ValueError("Fresh native baseline replay is missing or belongs to a different anchor.")
    reviewed_stops = _reviewed_sell_rows(prior)
    if (replay.get("current_stops") != reviewed_stops or len(reviewed_stops) != live["active_sell_count"]
        or any("native_execution_terms" not in row for row in reviewed_stops)):
        raise ValueError("Current SELL stop identity or execution terms differ from the latest reviewed evidence.")
    start = _aware_timestamp(anchor["updated_at"])
    now = datetime.now(timezone.utc)
    try:
        window = replay["native_chronology"]["date_range"]
        first, last = (date.fromisoformat(window[k]) for k in ("from", "to"))
    except (KeyError, TypeError, ValueError):
        raise ValueError("Missing or invalid bounded native baseline window.") from None
    stockholm = ZoneInfo("Europe/Stockholm")
    if first > start.astimezone(stockholm).date() or last != now.astimezone(stockholm).date():
        raise ValueError("Native baseline window must span the anchor through today.")
    fills = replay.get("fills")
    ids, sold, _ = _sale_inventory(fills, scope, anchor, live, start, now, live_readback=True)
    # Compare immutable provider row digests, not the differing chronology
    # anchors of successive reviews. No missing or previously unseen sale.
    reviewed_fills = [fill for step in prior["mixed_reconciliation_history"][1:]
                      for fill in step["verified_proof"]["fills"]]
    verified = {r["transaction_id"]: r["native_row_sha256"] for r in fills}
    if (len(reviewed_fills) != len(ids)
        or {r["transaction_id"]: r["native_row_sha256"] for r in reviewed_fills} != verified):
        raise ValueError("Native baseline replay differs from the verified post-anchor SELL history.")
    return anchor, sold


def _baseline_terms(scope, prior, live, item, baseline_at, baseline_day, last_archive):
    """Derive, never accept, a campaign's frozen quantities from the reviewed live state."""
    if not isinstance(prior, dict):
        raise ValueError("No existing reviewed position plan.")
    if any(prior.get(k) != v for k, v in scope.items()):
        raise ValueError("Existing plan tenant/account/orderbook scope mismatch.")
    if (not _aware_timestamp(prior.get("updated_at")) or not _aware_timestamp(prior.get("recorded_at"))
        or any(not isinstance(prior.get(k), str) or not prior[k].strip() for k in _REQUIRED_PLAN_TEXT_FIELDS)):
        raise ValueError("Existing position plan is incomplete or undated.")
    if prior.get("campaign") is not None:
        raise ValueError("Campaign already set; baseline is immutable.")
    required = {"orderbook_id", "frozen_core_floor_pct", "approval_source_id"}
    if not required <= set(item) <= required | {"pending_review_fingerprint"}:
        raise ValueError("Supply only baseline terms and an optional pending_review_fingerprint.")
    pct = item["frozen_core_floor_pct"]
    approval = item["approval_source_id"]
    if type(pct) not in (int, float) or pct not in (0.50, 0.75):
        raise ValueError("frozen_core_floor_pct must be 0.50 or 0.75.")
    if not isinstance(approval, str) or not approval.strip():
        raise ValueError("approval_source_id must be a nonblank string.")
    if not isinstance(live, dict):
        raise ValueError("Fresh exact broker exposure is missing.")
    _exact_fingerprint(live)
    _exact_fingerprint(prior)
    if position_strategy_live_fingerprint(prior) != position_strategy_live_fingerprint(live):
        raise ValueError("Live fingerprint differs; refresh and review the position plan first.")
    if any(type(live.get(k)) is not int or live[k] != 0 for k in ("fund_order_count", "failed_order_count", "unresolved_order_count")):
        raise ValueError("Fund, failed or unresolved orders cannot be excluded.")
    held = _quantity(live["holding"], "holding")
    if not held:
        raise ValueError("Baseline holding must be positive.")
    charged = Decimal(0)
    anchor_terms = {}
    if "pending_review_fingerprint" in item:
        if live.get("baseline_replay_error"):
            raise ValueError(live["baseline_replay_error"])
        key = item["pending_review_fingerprint"]
        anchor, charged = _anchored_campaign_inventory(prior, scope, live, key, live.get("baseline_replay"))
        held = _quantity(anchor["holding"], "anchor holding")
        anchor_terms = {"pending_review_fingerprint": key, "baseline_at": anchor["updated_at"], "registered_at": baseline_at,
                        "baseline_replay": deepcopy(live["baseline_replay"])}
    floor = math.ceil(held * Decimal(str(pct)))
    allowance = held - floor
    if anchor_terms and floor < _quantity(anchor["pending_protection"]["retained_core_antal"], "reviewed original floor"):
        raise ValueError("Anchored baseline cannot lower the original retained core.")
    if charged > allowance:
        raise ValueError("Post-anchor SELLs exceed the cumulative sale allowance.")
    remaining = allowance - charged
    if allowance < 0:
        raise ValueError("Rounded core floor exceeds the fresh holding.")
    history = prior.get("campaign_history", [])
    if not isinstance(history, list) or not all(isinstance(row, dict) for row in history):
        raise ValueError("Invalid campaign sale history.")
    sources = [sid for row in history for sid in _sale_source_ids(row)]
    if sources and _normalized_source_ids(sources) != sources:
        raise ValueError("Missing or repeated campaign sale source.")
    consumed = Decimal(0)
    for row in history:
        sold = _quantity(row.get("source_antal"), "historical sale Antal")
        if not sold:
            raise ValueError("Historical sale Antal must be positive.")
        consumed += sold
    if _quantity(live["active_sell_volume"], "active SELL") + _quantity(live["open_sell_volume"], "open SELL") > remaining:
        raise ValueError("Active and open SELL exposure exceeds the remaining sale allowance.")
    pending = prior.get("pending_protection")
    if pending is not None:
        if _pending_review(pending, live)[0] != "CURRENT":
            raise ValueError("Pending protection must be current before baseline approval.")
        if _quantity(pending["target_sell_antal"], "pending target") > remaining:
            raise ValueError("Pending protection target exceeds the remaining sale allowance.")
    campaign = {
        "campaign_id": _digest([scope, prior["recorded_at"], last_archive, item.get("pending_review_fingerprint") or baseline_day]),
        "approved_baseline_antal": float(held), "frozen_core_floor_pct": pct,
        "frozen_core_floor_antal": floor, "cumulative_sale_allowance_antal": float(allowance),
        # These sales are already reflected in today's holding. Bind the prefix so it
        # cannot later be truncated/replaced to manufacture additional allowance.
        "baseline_history_offset": len(history), "baseline_history_fingerprint": _digest(history),
        "sale_consumed_before_history_antal": float(charged), "approval_source_id": approval.strip(),
        "baseline_at": baseline_at, **anchor_terms,
    }
    return _validated_existing_campaign(campaign), float(consumed)


def _campaign_audit(entry: dict, live: dict) -> dict:
    """Compare live exposure with the frozen floor and recorded gross sale history."""
    campaign = entry.get("campaign")
    if campaign is None:
        baseline = "BASELINE_UNSET" if entry.get("campaign_history") or entry.get("mixed_reconciliation_history") else "NOT_TRACKED"
        return {"baseline_status": baseline, "status": baseline}
    try:
        _validated_existing_campaign(campaign)
    except ValueError:
        return {"baseline_status": "INVALID", "status": "UNVERIFIED", "issues": ["INVALID_BASELINE"]}

    floor = _quantity(campaign["frozen_core_floor_antal"], "frozen floor")
    allowance = _quantity(campaign["cumulative_sale_allowance_antal"], "sale allowance")
    held = _quantity(live["holding"], "live holding")
    pending = _quantity(live["active_sell_volume"], "active SELL") + _quantity(live["open_sell_volume"], "regular SELL")
    issues = []
    if held < floor:
        issues.append("HELD_BELOW_FROZEN_FLOOR")
    if pending and held - pending < floor:
        issues.append("PENDING_SELL_BREACHES_FROZEN_FLOOR")
    limit_breach = bool(issues)
    if entry.get("holding") != live["holding"]:
        issues.append("INVENTORY_CHANGE_UNVERIFIED")
    try:
        consumed = _campaign_consumed(campaign, entry.get("campaign_history"))
    except ValueError:
        consumed = None
        issues.append("SALE_HISTORY_UNVERIFIED")
    else:
        if consumed > allowance:
            issues.append("GROSS_SALES_EXCEED_ALLOWANCE")
            limit_breach = True
        if pending and consumed + pending > allowance:
            issues.append("PENDING_SELL_EXCEEDS_REMAINING_ALLOWANCE")
            limit_breach = True

    return {
        "baseline_status": "RECORDED",
        "status": "LIMIT_BREACH" if limit_breach else "UNVERIFIED" if issues else "CURRENT",
        "issues": issues,
        "held_antal": float(held),
        "frozen_core_floor_antal": float(floor),
        "pending_sell_antal": float(pending),
        "held_after_all_sells_antal": float(held - pending),
        "cumulative_sale_allowance_antal": float(allowance),
        "recorded_gross_sales_antal": float(consumed) if consumed is not None else None,
        "allowance_after_all_sells_antal": float(allowance - consumed - pending) if consumed is not None else None,
    }


def _review_tip(entry: dict) -> dict | None:
    """Return a native re-review only while it is the latest exposure checkpoint."""
    reviews = entry.get("exposure_review_history")
    if reviews:
        last = reviews[-1]
        if (last["campaign_count"] == len(entry.get("campaign_history", []))
            and last["mixed_count"] == len(entry.get("mixed_reconciliation_history", []))):
            return last["proof"]
    return None


def _reviewed_sell_rows(entry: dict) -> list:
    proof = _review_tip(entry)
    if proof:
        return proof["current_stops"]
    mixed = entry.get("mixed_reconciliation_history")
    return mixed[-1]["verified_proof"]["current_stops"] if mixed else []


def campaign_tracks_stop_rows(prior):
    return any("current_buy_stops" in step["proof"] for step in reversed(prior.get("exposure_review_history", [])))


def campaign_exposure_anchor(prior: dict) -> str:
    """Only an actual inventory observation can start an incremental refresh."""
    campaign = prior.get("campaign") or {}
    stamp = prior.get("campaign_inventory_verified_at")
    if not stamp:
        if (prior.get("campaign_history", [])[campaign.get("baseline_history_offset", 0):]
            or any(_campaign_proofs(prior, post_freeze=True))):
            raise ValueError("Missing precise native inventory checkpoint; use full campaign reconciliation.")
        stamp = campaign.get("registered_at") or campaign.get("baseline_at")
    observed, baseline = _aware_timestamp(stamp), _aware_timestamp(campaign.get("baseline_at"))
    if not observed or not baseline or not baseline <= observed <= datetime.now(timezone.utc):
        raise ValueError("Campaign exposure review requires a valid dated native checkpoint.")
    return stamp


def legacy_open_buy_migration(prior, live):
    """Only a BUY-only receipt without a capture clock and one newly open regular BUY qualifies."""
    reviews = prior.get("exposure_review_history", [])
    if (live.get("open_buy_count") != 1 or prior.get("campaign_inventory_verified_at")
        or not reviews or reviews[-1]["kind"] != "CAMPAIGN_BUY_REFRESH"):
        return False
    tip = _review_tip(prior)
    if (not tip or tip.get("chronology_complete") is not True or not tip.get("fills")
        or not all(r.get("side") == "BUY" for r in tip["fills"])):
        return False
    before, after = position_strategy_live_fingerprint(prior), position_strategy_live_fingerprint(live)
    return (tip["post_fingerprint"] == before and not before["open_buy_count"] and not after["open_sell_count"]
            and after["open_buy_count"] == 1 and after["open_buy_volume"] > 0
            and all(before[k] == after[k] for k in before if k not in {"open_buy_count", "open_buy_volume"}))


def _surviving_stop_terms(old, current, *, require_digest):
    if (not old or stoploss_strategy_fingerprint(old["reviewed_stop_record"])
        != stoploss_strategy_fingerprint(current["reviewed_stop_record"])):
        return False
    if "native_execution_terms" not in old:
        return not require_digest
    return (_native_digest(old.get("native_row_sha256"))
            and old["native_row_sha256"] == current.get("native_row_sha256")
            and old["native_execution_terms"] == current.get("native_execution_terms"))


def _reject_cash_execution_overlap(ids, previous):
    cash = previous.get("native_chronology", {}).get("excluded_cash_hashes", {})
    if not ids.isdisjoint(cash) or not ids.isdisjoint(previous.get("excluded_cash_source_ids", ())):
        raise ValueError("Historical cash source ID reused as an execution.")


def _verified_exposure_step(prior, live, proof, tenant, transition, candidate):
    pre, post = position_strategy_live_fingerprint(prior), position_strategy_live_fingerprint(live)
    scope = {"account_id": pre["account_id"], "orderbook_id": pre["orderbook_id"], "tenant_session_id": tenant}
    campaign_review = prior.get("campaign") is not None and transition is None
    expected_anchor = campaign_exposure_anchor(prior) if (prior.get("campaign") or {}).get("baseline_at") else prior["updated_at"]
    if (not isinstance(proof, dict) or not tenant or any(proof.get(k) != v or prior.get(k) != v for k, v in scope.items())
        or proof.get("prior_plan_sha256") != _digest(prior) or proof.get("chronology_anchor") != expected_anchor
        or proof.get("pre_fingerprint") != pre or proof.get("post_fingerprint") != post
        or proof.get("chronology_complete") is not True or not isinstance(proof.get("native_chronology"), dict)
        or not isinstance(proof["native_chronology"].get("date_range"), dict)):
        raise ValueError("Verified native review does not match the exact prior plan, window and current exposure.")
    _exact_fingerprint(live)
    fills = proof.get("fills")
    if not isinstance(fills, list) or not all(isinstance(row, dict) for row in fills):
        raise ValueError("Verified native review requires the complete execution list.")
    side = "SELL" if transition else "BUY"
    anchor = _aware_timestamp(expected_anchor)
    now = datetime.now(timezone.utc)
    window = proof["native_chronology"]["date_range"]
    try:
        first, last = (date.fromisoformat(window[key]) for key in ("from", "to"))
    except (KeyError, TypeError, ValueError):
        raise ValueError("Invalid native transaction window.") from None
    stockholm = ZoneInfo("Europe/Stockholm")
    if not anchor or not first <= anchor.astimezone(stockholm).date() <= last or last != now.astimezone(stockholm).date():
        raise ValueError("Native transaction window does not cover the position review through today.")
    if campaign_review:
        if (expected_anchor == prior["campaign"].get("baseline_at")
            and prior["campaign"]["approved_baseline_antal"] != pre["holding"]):
            raise ValueError("Campaign checkpoint holding conflicts with the reviewed plan.")
        if any(row.get("side") != "BUY" for row in fills) or prior.get("audit_exception"):
            raise ValueError("A campaign inventory refresh accepts no SELL; use a verified sale transition.")
        campaign = prior["campaign"]
        consumed = _campaign_consumed(campaign, prior.get("campaign_history", []))
        outstanding = _quantity(post["active_sell_volume"], "active SELL") + _quantity(post["open_sell_volume"], "open SELL")
        if (consumed + outstanding > _quantity(campaign["cumulative_sale_allowance_antal"], "sale allowance")
            or _quantity(post["holding"], "holding") - outstanding < _quantity(campaign["frozen_core_floor_antal"], "core floor")):
            raise ValueError("Current SELL exposure breaches the frozen campaign limits.")
    mixed_replay = not transition and any(row.get("side") == "SELL" for row in fills)
    if mixed_replay:
        if (not prior.get("campaign_history") or prior.get("mixed_reconciliation_history") or prior.get("pending_protection")
            or prior.get("audit_exception") or candidate.get("protection_classification") != "CALIBRATED_STOP_PROFIT_LADDER"
            or candidate.get("pending_protection") is not None or not post["active_sell_count"]
            or post["open_sell_count"] or post["open_buy_count"] or post["active_buy_count"]
            or type(proof.get("sell_count")) is not int or proof["sell_count"] != sum(r.get("side") == "SELL" for r in fills)):
            raise ValueError("Mixed inventory refresh requires closed sale history and an exact calibrated SELL plan.")
        _mixed_inventory(fills, scope, pre, post, anchor, now, live_readback=True)
    # Split fills are validated (including this very proof) once when the
    # campaign transition is appended below. Still verify the current stops.
    elif not (transition and "source_transactions" in transition):
        _one_side_inventory(fills, scope, pre, post, anchor, now, proof, transition, side, campaign_review=campaign_review)
    if campaign_tracks_stop_rows(prior):
        for current_side in ("SELL", "BUY"):
            _mixed_current_stops(proof, scope, live, post, anchor, now, campaign_side=current_side)
    rows = proof.get("current_stops")
    if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
        or len({row.get("stop_loss_id") for row in rows}) != len(rows)
        or len(rows) != post["active_sell_count"]
        or sum(_quantity(row.get("antal"), "live SELL Antal") for row in rows) != Decimal(str(post["active_sell_volume"]))):
        raise ValueError("Native current SELL rows do not match refreshed exposure.")
    for row in rows:
        terms = row.get("reviewed_stop_record")
        if (not isinstance(terms, dict) or any(terms.get(k) != v for k, v in scope.items() if k != "tenant_session_id")
            or terms.get("side") != "SELL" or not row.get("stop_loss_id")
            or terms.get("stop_loss_id") != row["stop_loss_id"] or terms.get("volume") != row["antal"]):
            raise ValueError("Native SELL row identity or terms mismatch.")
        if mixed_replay and (terms.get("tenant_session_id") != tenant or not _native_digest(row.get("native_row_sha256"))
                             or row.get("native_source") != "AVANZA_ACTIVE_STOP_AND_REGISTRY"):
            raise ValueError("Mixed inventory refresh requires exact durable and native SELL evidence.")
    if transition:
        originals = {r["stop_loss_id"]: r for r in _reviewed_sell_rows(prior)}
        if any(not _surviving_stop_terms(originals.get(row["stop_loss_id"]), row, require_digest=True) for row in rows):
            raise ValueError("Post-sale surviving SELL rows must retain their exact prior terms.")
    reviews = prior.get("exposure_review_history", [])
    kind = (("CAMPAIGN_BUY_REFRESH" if fills else "CAMPAIGN_EXPOSURE_ONLY") if campaign_review
            else "CAMPAIGN_SELL" if transition else "MIXED_INVENTORY_REFRESH" if mixed_replay else "NO_SELL_REFRESH")
    step = {"kind": kind, "proof": deepcopy(proof),
            "previous": reviews[-1]["fingerprint"] if reviews else None,
            "mixed_count": len(prior.get("mixed_reconciliation_history", [])),
            "campaign_count": len(prior.get("campaign_history", [])) + int(bool(transition))}
    if campaign_review and not reviews and not step["campaign_count"] and not step["mixed_count"]:
        # A first review can have no preceding mixed or sale history. Keep its actual
        # preimage so the history can validate the first link after a restart.
        step["prior_plan"] = deepcopy(prior)
    step["fingerprint"] = _digest(step)
    return step


def _one_side_inventory(fills, scope, pre, post, anchor, now, proof, transition, side, *, campaign_review):
    """Prove an unchanged/BUY-only inventory or a single approved campaign SELL."""
    ids = set()
    total = Decimal(0)
    inferred = any("chronology_basis" in row for row in fills)
    stockholm = ZoneInfo("Europe/Stockholm")
    anchor_day = anchor.astimezone(stockholm).date()
    for row in fills:
        source_id = row.get("transaction_id")
        if (not isinstance(source_id, str) or not source_id.strip() or source_id in ids
            or source_id.lower().startswith("intra-day-") or row.get("side") != side or row.get("durable") is not True
            or any(row.get(k) != v for k, v in scope.items()) or not _native_digest(row.get("native_row_sha256"))
            or row.get("native_source") != "AVANZA_TRANSACTIONS_DETAILS"):
            raise ValueError(f"Native review requires only exact, distinct, durable {side} executions.")
        if "chronology_basis" in row:
            if (not campaign_review or side != "BUY" or row["chronology_basis"] != "COMPLETE_BUY_INVENTORY_PARITY"
                or row.get("executed_at") != anchor_day.isoformat() or anchor > now
                or _quantity(pre["holding"], "reviewed holding") <= 0):
                raise ValueError("Unverified anchor-day inventory inference.")
        else:
            day = _execution_day(row.get("executed_at"), anchor, now, live_readback=True)
            if inferred and day == anchor_day:
                raise ValueError("A timed fill cannot share the anchor day with an inferred date-only BUY.")
        quantity = _quantity(row.get("antal"), "native fill Antal")
        if quantity <= 0 or row.get("signed_antal") != (row["antal"] if side == "BUY" else -row["antal"]):
            raise ValueError("Native signed inventory mismatch.")
        total += quantity
        ids.add(source_id)
    delta = Decimal(str(post["holding"])) - Decimal(str(pre["holding"]))
    if (pre == post or total != (-delta if transition else delta)
        or type(proof.get("sell_count")) is not int or proof["sell_count"] != (1 if transition else 0)
        or transition and (ids != {transition.get("source_transaction_id")} or fills[0]["executed_at"] != transition.get("source_transaction_at")
                           or fills[0]["antal"] != transition.get("source_antal"))):
        raise ValueError("Native execution history does not explain the exact holding change.")


def _sale_source_ids(transition):
    rows = transition.get("source_transactions")
    if "source_transactions" not in transition:
        return [str(transition.get("source_transaction_id") or "").strip()]
    if (not isinstance(rows, list) or len(rows) < 2 or not all(isinstance(row, dict) for row in rows)
        or "source_transaction_id" in transition or "source_transaction_at" in transition):
        raise ValueError("source_transactions requires at least two fills and no singular ID/date.")
    ids = [row.get("source_transaction_id") for row in rows]
    if _normalized_source_ids(ids) != ids or any(sid.lower().startswith("intra-day-") for sid in ids):
        raise ValueError("source_transactions requires unique durable transaction IDs.")
    return ids


def _verified_sell_group(transition, proof, prior, post):
    """Bind each declared SELL to a freshly observed posting; only Antal are aggregated."""
    ids = _sale_source_ids(transition)
    declared = dict(zip(ids, transition["source_transactions"], strict=True))
    scope = {k: prior[k] for k in ("account_id", "orderbook_id", "tenant_session_id")}
    pre = position_strategy_live_fingerprint(prior)
    _exact_fingerprint(prior)
    _exact_fingerprint(post)
    anchor_stamp = campaign_exposure_anchor(prior) if (prior.get("campaign") or {}).get("baseline_at") else prior["updated_at"]
    anchor = _aware_timestamp(anchor_stamp)
    now = datetime.now(timezone.utc)
    if (not anchor or anchor > now or proof.get("prior_plan_sha256") != _digest(prior)
        or proof.get("pre_fingerprint") != pre or proof.get("post_fingerprint") != post
        or proof.get("chronology_anchor") != anchor_stamp or proof.get("chronology_complete") is not True
        or any(proof.get(k) != v for k, v in scope.items())):
        raise ValueError("Split SELL proof scope, chronology anchor or position fingerprint mismatch.")
    stockholm = ZoneInfo("Europe/Stockholm")
    day = anchor.astimezone(stockholm).date()
    try:
        window = proof["native_chronology"]["date_range"]
        first, last = (date.fromisoformat(window[k]) for k in ("from", "to"))
    except (KeyError, TypeError, ValueError):
        raise ValueError("Missing complete bounded split SELL chronology.") from None
    if first > day or last != now.astimezone(stockholm).date():
        raise ValueError("Split SELL chronology must span the prior review through today.")
    rows = proof.get("fills")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("Split SELL proof needs a complete native execution list.")
    actual_ids = [r.get("transaction_id") for r in rows]
    if (_normalized_source_ids(actual_ids) != actual_ids or set(actual_ids) != declared.keys()
        or proof.get("intervening_source_ids") != sorted(ids) or proof.get("sell_count") != len(ids)):
        raise ValueError("The exact declared SELL source set must match all intervening native executions.")
    total = Decimal(0)
    baseline = (prior.get("campaign") or {}).get("baseline_at")
    cutoff = _aware_timestamp(baseline) if baseline else anchor
    if not cutoff or cutoff > now:
        raise ValueError("Invalid split SELL baseline.")
    cutoff = max(anchor, cutoff)
    for row in rows:
        item = declared[row["transaction_id"]]
        if set(item) != {"source_transaction_id", "source_transaction_at", "source_antal"}:
            raise ValueError("Each split SELL must name exactly its ID, execution date and Antal.")
        q = _quantity(item["source_antal"], "split SELL Antal")
        stamp = item["source_transaction_at"]
        if (q <= 0 or _quantity(row.get("antal"), "native SELL Antal") != q or row.get("executed_at") != stamp
            or any(row.get(k) != v for k, v in scope.items()) or row.get("side") != "SELL"
            or row.get("durable") is not True or row.get("chronology_complete") is not True
            or row.get("chronology_anchor") != anchor_stamp or row.get("native_source") != "AVANZA_TRANSACTIONS_DETAILS"
            or not _native_digest(row.get("native_row_sha256")) or row.get("signed_antal") != -item["source_antal"]
            or _quantity(row.get("source_price"), "native price") <= 0 or _quantity(row.get("source_amount"), "native amount") <= 0
            or row.get("signed_amount") != row["source_amount"]):
            raise ValueError("Split SELL native scope, posting, date, side or execution economics mismatch.")
        if stamp == cutoff.astimezone(stockholm).date().isoformat():
            if baseline and cutoff > anchor and pre["holding"] != prior["campaign"].get("approved_baseline_antal"):
                raise ValueError("Date-only split SELL requires matching verified baseline inventory.")
            if row.get("chronology_basis") != "COMPLETE_SELL_INVENTORY_PARITY":
                raise ValueError("Date-only split SELL on the checkpoint day requires complete native inventory parity.")
        else:
            _execution_day(stamp, cutoff, now, live_readback=True)
        total += q
    if total != _quantity(transition.get("source_antal"), "total source_antal") or total != (
        _quantity(pre["holding"], "reviewed holding") - _quantity(post["holding"], "fresh holding")
    ):
        raise ValueError("Split SELL Antal sum must equal both source_antal and the exact holding reduction.")
    return sorted(ids), total


def _validated_campaign_transition(
    requested: Any,
    *,
    verified_source: Any,
    existing: dict[str, Any] | None,
    live_fingerprint: dict[str, Any],
    tenant_session_id: str | None,
    campaign: dict[str, Any] | None,
) -> dict[str, Any]:
    """Validate durable SELL sources before appending one inventory transition."""

    if not isinstance(existing, dict):
        raise ValueError("campaign_transition requires an existing reviewed plan.")
    if not isinstance(requested, dict) or not isinstance(verified_source, dict):
        raise ValueError("campaign_transition requires verified native SELL source.")
    recorded_tenant = str(existing.get("tenant_session_id") or "").strip()
    current_tenant = str(tenant_session_id or "").strip()
    if not recorded_tenant or not current_tenant or recorded_tenant != current_tenant:
        raise ValueError("campaign_transition existing plan tenant_session_id mismatch.")
    required = (
        "transition_id",
        "source_antal",
        "pre_fingerprint",
        "post_fingerprint",
        "stop_terminal_cause",
        "evidence_source_ids",
    )
    missing = [field for field in required if field not in requested]
    if missing:
        raise ValueError("campaign_transition is incomplete: " + ", ".join(missing))
    transition_id = str(requested["transition_id"] or "").strip()
    multi = "source_transactions" in requested
    if not transition_id:
        raise ValueError("campaign_transition requires a stable transition ID.")
    if multi:
        ids, total = _verified_sell_group(requested, verified_source, existing, live_fingerprint)
        source_antal = float(total)
        if Decimal(str(source_antal)) != total:
            raise ValueError("Unrepresentable split SELL total.")
        stored_sources = {"source_transactions": sorted(deepcopy(requested["source_transactions"]), key=lambda r: r["source_transaction_id"]),
                          "verified_sell_sources": deepcopy(verified_source["fills"]),
                          "intervening_source_ids": ids, "native_chronology": deepcopy(verified_source["native_chronology"])}
    else:
        source_id = str(requested.get("source_transaction_id") or "").strip()
        if not source_id or source_id.lower().startswith("intra-day-"):
            raise ValueError("campaign_transition needs a stable ID and durable transaction ID.")
        source_antal = _verified_single_sell(requested, verified_source, existing, live_fingerprint, tenant_session_id, source_id)
        ids = [source_id]
        stored_sources = {"source_transaction_id": source_id, "source_transaction_at": requested["source_transaction_at"]}
    evidence_ids = _normalized_source_ids(requested["evidence_source_ids"])
    if evidence_ids is None:
        raise ValueError("campaign_transition evidence_source_ids must be unique and nonempty.")
    if multi:
        declared = set(ids)
        # A raw ID takes precedence if it also looks like a qualified reference.
        cited = {ref if ref in declared else ref.removeprefix("native:") for ref in evidence_ids}
        if not declared <= cited:
            raise ValueError("Split SELL evidence must identify every exact sale source.")
    elif not any(source_id in evidence for evidence in evidence_ids):
        raise ValueError("campaign_transition evidence must identify the exact sale source.")
    terminal_cause = str(requested["stop_terminal_cause"] or "").strip().upper()
    if terminal_cause != "UNKNOWN":
        raise ValueError(
            "campaign_transition stop_terminal_cause must remain UNKNOWN "
            "without broker-verified parent lifecycle proof."
        )
    prior_fingerprint = position_strategy_live_fingerprint(existing)
    if not isinstance(requested["pre_fingerprint"], dict) or not isinstance(requested["post_fingerprint"], dict):
        raise ValueError("campaign_transition needs complete pre/post fingerprints.")
    if set(requested["pre_fingerprint"]) != set(_LIVE_STATE_FIELDS) or set(requested["post_fingerprint"]) != set(_LIVE_STATE_FIELDS):
        raise ValueError("campaign_transition pre/post fingerprints must be complete.")
    if multi:
        _exact_fingerprint(requested["pre_fingerprint"])
        _exact_fingerprint(requested["post_fingerprint"])
    if position_strategy_live_fingerprint(requested["pre_fingerprint"]) != prior_fingerprint:
        raise ValueError("campaign_transition pre_fingerprint no longer matches registry.")
    if position_strategy_live_fingerprint(requested["post_fingerprint"]) != live_fingerprint:
        raise ValueError("campaign_transition post_fingerprint no longer matches live state.")
    changed = {
        field
        for field in _LIVE_STATE_FIELDS
        if prior_fingerprint[field] != live_fingerprint[field]
    }
    if "holding" not in changed or not changed.issubset(
        {"holding", "active_sell_volume", "active_sell_count"}
    ):
        raise ValueError("campaign_transition permits exact SELL fill drift only.")
    if not multi and _normalized_number(prior_fingerprint["holding"] - live_fingerprint["holding"]) != source_antal:
        raise ValueError("campaign_transition sale Antal must equal holding reduction.")
    if live_fingerprint["active_sell_volume"] > prior_fingerprint["active_sell_volume"] or live_fingerprint["active_sell_count"] > prior_fingerprint["active_sell_count"]:
        raise ValueError("campaign_transition cannot increase SELL exposure.")
    history = existing.get("campaign_history") or []
    if not isinstance(history, list):
        raise ValueError("Existing campaign_history must be an array.")
    if any(
        not isinstance(row, dict)
        or row.get("transition_id") == transition_id
        or not set(ids).isdisjoint(_sale_source_ids(row))
        for row in history
    ):
        raise ValueError("campaign_transition duplicates or corrupts existing history.")
    if history and not _review_tip(existing) and position_strategy_live_fingerprint(
        history[-1].get("post_fingerprint") or {}
    ) != prior_fingerprint:
        raise ValueError("campaign_transition existing history does not match the prior plan.")
    if campaign is not None:
        if not multi and "baseline_at" in campaign:
            baseline = _aware_timestamp(campaign["baseline_at"])
            if baseline is None:
                raise ValueError("Campaign requires a dated baseline.")
            _execution_day(stored_sources["source_transaction_at"], baseline, datetime.now(timezone.utc), live_readback=True)
        sold = _campaign_consumed(campaign, history) + Decimal(str(source_antal))
        if sold > Decimal(str(campaign["cumulative_sale_allowance_antal"])):
            raise ValueError("campaign_transition exceeds cumulative sale allowance.")
        outstanding = Decimal(str(live_fingerprint["active_sell_volume"])) + Decimal(str(live_fingerprint["open_sell_volume"]))
        if sold + outstanding > Decimal(str(campaign["cumulative_sale_allowance_antal"])):
            raise ValueError("Remaining SELL exposure exceeds the post-fill campaign allowance.")
        if Decimal(str(live_fingerprint["holding"])) - outstanding < Decimal(str(campaign["frozen_core_floor_antal"])):
            raise ValueError("campaign_transition breaches frozen core floor.")
    return {
        "transition_id": transition_id,
        **stored_sources,
        "source_antal": source_antal,
        "pre_fingerprint": prior_fingerprint,
        "post_fingerprint": deepcopy(live_fingerprint),
        "stop_terminal_cause": terminal_cause,
        "evidence_source_ids": evidence_ids,
        "prior_plan": {
            key: deepcopy(value)
            for key, value in existing.items()
            if key != "campaign_history"
        },
    }


def _verified_single_sell(requested, verified_source, existing, live_fingerprint, tenant_session_id, source_id):
    source_at = str(requested.get("source_transaction_at") or "").strip()
    source_is_dated = _aware_timestamp(source_at) is not None
    if not source_is_dated:
        try:
            source_is_dated = date.fromisoformat(source_at).isoformat() == source_at
        except ValueError:
            source_is_dated = False
    if not source_is_dated:
        raise ValueError("campaign_transition source_transaction_at must be an ISO date or aware timestamp.")
    source_antal = scalar_number(requested["source_antal"])
    if isinstance(requested["source_antal"], bool) or source_antal is None or float(source_antal) <= 0:
        raise ValueError("campaign_transition source_antal must be positive.")
    source_antal = _normalized_number(source_antal)
    expected_source = {
        "transaction_id": source_id,
        "tenant_session_id": str(tenant_session_id or "").strip(),
        "account_id": live_fingerprint["account_id"],
        "orderbook_id": live_fingerprint["orderbook_id"],
        "executed_at": source_at,
        "antal": source_antal,
        "durable": True,
    }
    for field, expected in expected_source.items():
        actual = verified_source.get(field)
        if field == "antal":
            actual = _normalized_number(actual)
        if actual != expected:
            raise ValueError(f"campaign_transition verified SELL source {field} mismatch.")
    if verified_source.get("chronology_complete") is not True:
        raise ValueError("campaign_transition requires complete native transaction chronology.")
    if verified_source.get("intervening_source_ids") != [source_id]:
        raise ValueError("campaign_transition requires the selected SELL as the sole intervening source.")
    prior_updated_at = str(existing.get("updated_at") or "").strip()
    compatible = verified_source.get("chronology_anchor") == prior_updated_at
    if not compatible and (existing.get("campaign") or {}).get("baseline_at"):
        compatible = verified_source.get("chronology_anchor") == campaign_exposure_anchor(existing)
    if not prior_updated_at or not compatible:
        raise ValueError("campaign_transition chronology anchor does not match the prior plan.")
    return source_antal


def _position_percent(row: dict[str, Any], *keys: str) -> float | None:
    """Read a rendered percentage without treating missing data as zero."""

    for key in keys:
        value = row.get(key)
        if value is None or str(value).strip() == "":
            continue
        cleaned = str(value).strip().replace("%", "").replace(",", "")
        parsed = scalar_number(cleaned)
        if parsed is not None:
            return float(parsed)
    return None


def build_event_protection_screen(
    positions: Iterable[dict[str, Any]],
    strategy_positions: Iterable[dict[str, Any]],
    *,
    material_move_threshold_percent: float = 5.0,
) -> dict[str, Any]:
    """Build a read-only event/protection triage screen.

    The threshold is a surfacing aid, not a universal stop or sell rule. The
    screen forces a plan-level event decision when a holding is event-sensitive
    or makes a material move without active SELL protection, while preserving
    the distinction between a review flag and trade authorization.
    """

    threshold = abs(float(material_move_threshold_percent))
    strategy_by_orderbook = {
        str(row.get("orderbook_id") or ""): row
        for row in strategy_positions
        if row.get("orderbook_id")
    }
    event_tokens = (
        "EVENT",
        "EARNINGS",
        "REPORT",
        "GUIDANCE",
        "CATALYST",
        "AFTER-CLOSE",
        "BEFORE-OPEN",
        "POST-EVENT",
        "PUBLICATION",
    )
    decision_tokens = (
        "HOLD",
        "REDUCE",
        "SELL",
        "TRIM",
        "RECLAIM",
        "AVOID",
        "ADD",
        "REVIEW",
    )
    rows: list[dict[str, Any]] = []
    for position in positions:
        orderbook_id = str(
            position.get("orderbook_id") or position.get("Order Book ID") or ""
        ).strip()
        strategy_row = strategy_by_orderbook.get(orderbook_id, {})
        plan = strategy_row.get("position_strategy") or {}
        day_percent = _position_percent(position, "Day %", "day_percent")
        profit_percent = _position_percent(position, "Profit %", "profit_percent")
        holding = _normalized_number(
            position.get("volume", position.get("Volume", 0))
        )
        active_sell_volume = _normalized_number(
            strategy_row.get("active_sell_volume")
        )
        active_sell_count = _normalized_count(
            strategy_row.get("active_sell_count", 0)
        )
        plan_text = " ".join(
            str(plan.get(field) or "")
            for field in ("audit_status", "bucket", "gate", "recommendation", "stance", "next_gate")
        ).upper()
        event_sensitive = any(token in plan_text for token in event_tokens)
        explicit_event_decision = event_sensitive and any(
            token in plan_text for token in decision_tokens
        )
        material_move = (
            day_percent is not None and abs(day_percent) >= threshold
        )
        profitable_without_sell = (
            holding > 0
            and active_sell_volume <= 0
            and profit_percent is not None
            and profit_percent > 0
        )
        protection_review_required = holding > 0 and active_sell_volume <= 0 and (
            material_move or event_sensitive
        )
        if not protection_review_required:
            continue
        rows.append(
            {
                "account_id": str(strategy_row.get("account_id") or ""),
                "orderbook_id": orderbook_id,
                "stock": str(position.get("stock") or position.get("Stock") or ""),
                "holding": holding,
                "day_percent": day_percent,
                "profit_percent": profit_percent,
                "active_sell_volume": active_sell_volume,
                "active_sell_count": active_sell_count,
                "event_sensitive": event_sensitive,
                "material_move": material_move,
                "profitable_without_sell": profitable_without_sell,
                "explicit_event_decision": explicit_event_decision,
                "decision_required": not explicit_event_decision or material_move,
                "audit_status": plan.get("audit_status"),
                "bucket": plan.get("bucket"),
                "next_gate": plan.get("next_gate"),
            }
        )

    rows.sort(
        key=lambda row: (
            not row["material_move"],
            not row["profitable_without_sell"],
            -(abs(row["day_percent"]) if row["day_percent"] is not None else 0.0),
            row["stock"],
        )
    )
    return {
        "authority": "READ_ONLY_TRIAGE",
        "broker_mutation": False,
        "trade_authority": False,
        "material_move_threshold_percent": threshold,
        "rows": rows,
        "material_move_count": sum(row["material_move"] for row in rows),
        "profitable_without_sell_count": sum(
            row["profitable_without_sell"] for row in rows
        ),
        "decision_required_count": sum(row["decision_required"] for row in rows),
        "notes": [
            "A material move is a review trigger, not a universal stop or sell rule.",
            "Event gaps, core retention, tactical slices, and risk-off decisions remain instrument-specific.",
        ],
    }


def build_position_strategy_live_states(
    account_id: str,
    positions: Iterable[dict[str, Any]],
    stoplosses: Iterable[dict[str, Any]],
    open_orders: Iterable[dict[str, Any]],
    *,
    stop_fingerprint_books: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Build one exact live state per account/orderbook.

    The tracked set is the union of held instruments, active stop rows, and
    non-terminal regular orders. This also catches an order left behind after
    a position reaches zero. Individual active SELL rows are returned as
    read-only evidence but deliberately remain outside the persisted live
    fingerprint.
    """

    account_token = str(account_id or "").strip()
    if not account_token:
        raise ValueError("account_id is required.")

    states: dict[str, dict[str, Any]] = {}

    def ensure(orderbook_id: str, stock: str = "") -> dict[str, Any]:
        token = str(orderbook_id or "").strip()
        if not token:
            raise ValueError("Cannot audit a position/order without orderbook_id.")
        state = states.setdefault(
            token,
            {
                "account_id": account_token,
                "orderbook_id": token,
                "stock": str(stock or "").strip(),
                "holding": 0.0,
                "active_buy_volume": 0.0,
                "active_sell_volume": 0.0,
                "active_buy_count": 0,
                "active_sell_count": 0,
                "active_sell_rows": [],
                "open_buy_volume": 0.0,
                "open_sell_volume": 0.0,
                "open_buy_count": 0,
                "open_sell_count": 0,
            },
        )
        if not state["stock"] and stock:
            state["stock"] = str(stock).strip()
        return state

    for position in positions:
        if _row_account_id(position) not in {"", account_token}:
            continue
        state = ensure(_row_orderbook_id(position), _row_stock(position))
        state["holding"] = _exposure_sum(state["holding"], _quantity(position.get("volume"), "holding"))

    for stoploss in stoplosses:
        if _row_account_id(stoploss) not in {"", account_token}:
            continue
        if not _is_active_stop(stoploss):
            continue
        side = _row_side(stoploss)
        if side not in {"BUY", "SELL"}:
            raise ValueError("Active stop has no unambiguous side.")
        quantity = _quantity(stoploss.get("volume", stoploss.get("Volume")), "active stop volume")
        if not quantity:
            raise ValueError("Active stop needs a positive volume.")
        state = ensure(_row_orderbook_id(stoploss), _row_stock(stoploss))
        volume_key = "active_buy_volume" if side == "BUY" else "active_sell_volume"
        count_key = "active_buy_count" if side == "BUY" else "active_sell_count"
        state[volume_key] = _exposure_sum(state[volume_key], quantity)
        state[count_key] += 1
        exact = state["orderbook_id"] in stop_fingerprint_books
        if side == "SELL" or exact:
            row = {"stop_loss_id": _row_stop_loss_id(stoploss) or None, "antal": float(quantity)}
            if exact:
                fp = row["broker_fingerprint"] = stoploss_strategy_fingerprint(stoploss)
                row["native_row_sha256"] = _digest({"status": "ACTIVE", **fp, "currency": stoploss.get("currency"),
                                                    "order_valid_days": stoploss.get("order_valid_days")})
            state.setdefault(f"active_{side.lower()}_rows", []).append(row)

    for order in open_orders:
        if _row_account_id(order) not in {"", account_token}:
            continue
        if "remaining_volume" in order:
            raw = order["remaining_volume"]
        else:
            native = order
            if "Volume" in order or "Status" in order:
                native = {**order, "volume": order.get("volume", order.get("Volume")),
                          "status": order.get("status", order.get("Status"))}
            raw = open_order_remaining_volume(native)
        remaining = _quantity(raw, "regular order remaining volume")
        if not _is_active_open_order(order):
            if remaining:
                raise ValueError("Terminal regular order has unresolved outstanding volume.")
            continue
        if not remaining:
            raise ValueError("Non-terminal regular order has no outstanding volume.")
        side = _row_side(order)
        if side not in {"BUY", "SELL"}:
            raise ValueError("Working regular order has no unambiguous side.")
        state = ensure(_row_orderbook_id(order), _row_stock(order))
        volume_key = "open_buy_volume" if side == "BUY" else "open_sell_volume"
        count_key = "open_buy_count" if side == "BUY" else "open_sell_count"
        state[volume_key] = _exposure_sum(state[volume_key], remaining)
        state[count_key] += 1
        if _native_digest(order.get("native_row_sha256")):
            state.setdefault("open_order_rows", []).append({
                "order_id": order.get("order_id"), "native_row_sha256": order["native_row_sha256"],
            })

    for state in states.values():
        state["active_sell_rows"].sort(
            key=lambda row: (str(row.get("stop_loss_id") or ""), row["antal"])
        )
    return [states[key] for key in sorted(states)]


def _archive_scope(tenant: str, account: str, book: str) -> dict[str, str]:
    scope = {"tenant_session_id": tenant, "account_id": account, "orderbook_id": book}
    for field, value in scope.items():
        if not isinstance(value, str) or not value or value != value.strip() or "*" in value:
            raise ValueError(f"Archive requires an exact {field}.")
    return scope


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()


def _native_digest(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _execution_day(value: Any, anchor: datetime, as_of: datetime, *, live_readback: bool = False) -> date:
    """Date-only fills cannot prove sequence on a historical decision's own day."""
    stockholm = ZoneInfo("Europe/Stockholm")
    executed = _aware_timestamp(value)
    if executed is not None and anchor < executed <= as_of:
        return executed.astimezone(stockholm).date()
    if executed is None and isinstance(value, str):
        try:
            day = date.fromisoformat(value)
        except ValueError:
            pass
        else:
            end_day = as_of.astimezone(stockholm).date()
            if (day.isoformat() == value and anchor.astimezone(stockholm).date() < day
                and (day < end_day or live_readback and day == end_day)):
                return day
    raise ValueError("Execution must unambiguously follow the review and not be future-dated.")


def _mixed_review_context(prior, scope, candidate, proof, *, completing=False, campaign=False):
    """Validate the shared native scope, CAS preimage, and exact exposure measurements."""
    if not isinstance(candidate, dict) or not isinstance(proof, dict):
        raise ValueError("Mixed reconciliation requires a candidate and verified proof.")
    if (any(prior.get(k) != v or proof.get(k) != v for k, v in scope.items())
        or prior.get("source") != "MCP_REVIEWED_CLEAN_SHEET"
        or proof.get("prior_plan_sha256") != _digest(prior)):
        raise ValueError("Mixed reconciliation scope, origin or prior plan digest mismatch.")
    if (not campaign and ((not completing and prior.get("campaign") is not None) or prior.get("campaign_history", []) != [])
        or prior.get("audit_exception") is not None or candidate.get("campaign") is not None
        or candidate.get("campaign_transition") is not None or candidate.get("audit_exception") is not None
        or candidate.get("preserve_audit_exception_fingerprint")):
        raise ValueError("Mixed review requires a plan without campaign or exception.")
    if any(not isinstance(prior.get(k), str) or not prior[k].strip() for k in _REQUIRED_PLAN_TEXT_FIELDS):
        raise ValueError("Mixed reconciliation needs a complete prior plan.")
    live = candidate.get("live_state")
    if not isinstance(live, dict):
        raise ValueError("Mixed reconciliation needs an exact current live state.")
    _exact_fingerprint(prior)
    _exact_fingerprint(live)
    pre, post = position_strategy_live_fingerprint(prior), position_strategy_live_fingerprint(live)
    for key, expected in (("pre_fingerprint", pre), ("post_fingerprint", post)):
        actual = proof.get(key)
        if not isinstance(actual, dict) or actual != expected:
            raise ValueError(f"Mixed reconciliation {key} mismatch.")
        _exact_fingerprint(actual)
    stamp = prior["campaign"].get("baseline_at") if campaign else prior.get("updated_at")
    if (any(proof.get(k) is not True for k in ("chronology_complete", "stop_evidence_complete", "current_orders_verified"))
        or proof.get("chronology_anchor") != stamp
        or proof.get("intermediate_stop_lifecycle") != "UNKNOWN"
        or not isinstance(proof.get("current_orders"), list) or not campaign and proof["current_orders"]
        or any(type(proof.get(k)) is not int or proof[k] != 0
               for k in ("fund_order_count", "failed_order_count", "unresolved_order_count"))):
        raise ValueError("Mixed reconciliation requires complete scoped native executions and no unresolved orders.")
    if any(post[k] != scope[k] for k in ("account_id", "orderbook_id")):
        raise ValueError("Mixed review live scope mismatch.")
    anchor = _aware_timestamp(stamp)
    if anchor is None:
        raise ValueError("Mixed review needs a dated existing plan.")
    return live, pre, post, anchor


def _verified_mixed_exposure(prior, scope, candidate, proof) -> tuple[set[str], bool]:
    """Reconstruct inventory and present exposure; never infer intervening stop causes."""
    live, pre, post, anchor = _mixed_review_context(prior, scope, candidate, proof)
    if (candidate.get("protection_classification") != "REPAIR_REQUIRED"
        or not isinstance(candidate.get("pending_protection"), dict)):
        raise ValueError("Mixed reconciliation requires a pending REPAIR_REQUIRED review.")
    superseding = bool(prior.get("mixed_reconciliation_history") and prior.get("pending_protection")
                       and pre["active_sell_count"] and any(isinstance(r, dict) and r.get("side") == "SELL" for r in proof.get("fills") or []))
    if superseding and (prior.get("protection_classification") != "REPAIR_REQUIRED"
                        or _pending_review(prior["pending_protection"], prior)[0] not in {"CURRENT", "EXPIRED"}
                        or prior["mixed_reconciliation_history"][-1].get("transition_kind") == "PROTECTION_COMPLETED"):
        raise ValueError("Supersession requires an independently reviewed pending plan.")
    if (pre == post and not superseding
        or min(pre["holding"], post["holding"]) <= 0
        or any(pre[k] for k in _OPEN_ORDER_EXPOSURE_FIELDS) or pre["active_buy_count"]
        or pre["active_sell_count"] and not superseding
        or any(post[k] for k in _OPEN_ORDER_EXPOSURE_FIELDS)
        or post["active_buy_count"] != 0):
        raise ValueError("Mixed reconciliation requires stale held state, zero prior exposure and current SELL stops only.")
    decision = _aware_timestamp(candidate["pending_protection"].get("decision_at"))
    if not decision or not anchor < decision <= datetime.now(timezone.utc):
        raise ValueError("Mixed reconciliation needs a fresh post-anchor pending decision.")

    fills = proof.get("fills")
    matched_after_sale = False
    if superseding:
        ids, sold, bought = _sale_inventory(fills, scope, pre, post, anchor, decision)
        old = prior["pending_protection"]
        new = candidate["pending_protection"]
        remaining = _quantity(old["target_sell_antal"], "original target") - sold
        if remaining <= 0 or _quantity(post["active_sell_volume"], "active SELL") > remaining:
            raise ValueError("Native sales or active SELL exposure exhaust or exceed the remaining target.")
        if (_quantity(new.get("target_sell_antal"), "reviewed remaining target") != remaining
            or _quantity(new.get("retained_core_antal"), "reviewed retained core") != _quantity(old["retained_core_antal"], "original retained core") + bought):
            raise ValueError("Post-sale review must deduct gross sales from the target and add rebuys only to the retained core.")
        matched_after_sale = _quantity(post["active_sell_volume"], "active SELL") == remaining
        status, issues = _pending_review(new, live, post_sale_matched=matched_after_sale)
        if status != "CURRENT":
            raise ValueError("Invalid post-sale decision: " + "; ".join(issues))
    else:
        ids = _mixed_inventory(fills, scope, pre, post, anchor, decision)
    previous = {r["stop_loss_id"]: r for r in _reviewed_sell_rows(prior)} if superseding else {}
    survivors = {r["stop_loss_id"]: previous[r["stop_loss_id"]] for r in proof.get("current_stops", [])
                 if isinstance(r, dict) and r.get("stop_loss_id") in previous}
    _mixed_current_stops(proof, scope, live, post, anchor, decision, survivors=survivors)
    return ids, matched_after_sale


def _sale_inventory(fills, scope, pre, post, anchor, as_of, *, live_readback=False):
    """Prove gross sales and optional subsequent rebuys, never net them against sale allowance."""
    has_buy = isinstance(fills, list) and any(isinstance(r, dict) and r.get("side") == "BUY" for r in fills)
    ids = _mixed_inventory(fills, scope, pre, post, anchor, as_of, sides={"BUY", "SELL"} if has_buy else {"SELL"},
                           live_readback=live_readback, date_only_rebuy=has_buy)
    sold = bought = Decimal(0)
    latest_sale = earliest_buy = None
    stockholm = ZoneInfo("Europe/Stockholm")
    for row in fills:
        selling = row["side"] == "SELL"
        qty = Decimal(str(row["antal"]))
        if selling:
            sold += qty
        else:
            bought += qty
        if has_buy:
            stamp = row["executed_at"]
            instant = _aware_timestamp(stamp)
            if instant is None:
                # Date-only rows are intervals, not a fictional execution timestamp.
                day = date.fromisoformat(stamp)
                instant = datetime.combine(day, datetime.max.time() if selling else datetime.min.time(), stockholm)
            instant = instant.astimezone(timezone.utc)
            if selling:
                latest_sale = instant if latest_sale is None else max(latest_sale, instant)
            else:
                earliest_buy = instant if earliest_buy is None else min(earliest_buy, instant)
    if has_buy and latest_sale >= earliest_buy:
        raise ValueError("Every native sale must unambiguously precede every rebuy.")
    return ids, sold, bought


def _mixed_inventory(fills, scope, pre, post, anchor, decision, *, sides=None, live_readback=False,
                     date_only_rebuy=False, proven_anchor_rows=None) -> set[str]:
    """Prove inventory parity without assigning commissions, lot credit, or intraday order."""
    if not isinstance(fills, list) or not all(isinstance(row, dict) for row in fills):
        raise ValueError("Mixed reconciliation requires durable BUY and SELL fills.")
    ids = [row.get("transaction_id") for row in fills]
    if (_normalized_source_ids(ids) != ids or any(i.lower().startswith("intra-day-") for i in ids)
        or {row.get("side") for row in fills} != (sides or {"BUY", "SELL"})):
        raise ValueError("Mixed reconciliation requires unique durable fills of the expected sides.")
    days: dict[date, list[Decimal]] = {}
    for row in fills:
        if (any(row.get(k) != v for k, v in scope.items())
            or row.get("durable") is not True or row.get("native_source") != "AVANZA_TRANSACTIONS_DETAILS"
            or not _native_digest(row.get("native_row_sha256"))):
            raise ValueError("Mixed fill scope or native execution evidence mismatch.")
        if (proven_anchor_rows and proven_anchor_rows.get(row["transaction_id"]) == (row["side"], row["native_row_sha256"])
            and row.get("executed_at") == anchor.astimezone(ZoneInfo("Europe/Stockholm")).date().isoformat()):
            day = date.fromisoformat(row["executed_at"])
        else:
            day = _execution_day(row.get("executed_at"), anchor, decision,
                                 live_readback=live_readback or (date_only_rebuy and row["side"] == "BUY"))
        antal = _quantity(row.get("antal"), "fill Antal")
        amount = _quantity(row.get("source_amount"), "fill amount")
        price = _quantity(row.get("source_price"), "fill price")
        buy = row["side"] == "BUY"
        signed = row.get("signed_antal")
        cash = row.get("signed_amount")
        if (min(antal, amount, price) <= 0 or type(signed) not in (int, float)
            or type(cash) not in (int, float) or Decimal(str(signed)) != (antal if buy else -antal)
            or Decimal(str(cash)) != (-amount if buy else amount)):
            raise ValueError("Mixed fill side, signed quantity or cash economics mismatch.")
        daily = days.setdefault(day, [Decimal(0), Decimal(0)])
        daily[0 if buy else 1] += antal
    holding = Decimal(str(pre["holding"]))
    for day in sorted(days):
        buys, sells = days[day]
        if holding <= sells:
            raise ValueError("Mixed fills could close and reopen the reviewed position.")
        holding += buys - sells
    if holding != Decimal(str(post["holding"])):
        raise ValueError("Mixed signed fill total does not explain the exact holding change.")

    return set(ids)


def _mixed_current_stops(proof, scope, live, post, anchor, decision, *, survivors=None, campaign_side=None) -> None:
    """Join independently reviewed stop records to current broker exposure, not fills."""
    stockholm = ZoneInfo("Europe/Stockholm")
    side = campaign_side or "SELL"
    current: dict[str, Decimal] = {}
    seen: set[str] = set()
    for field in ("current_stops", "absent_stops"):
        rows = proof.get("current_buy_stops" if field == "current_stops" and side == "BUY" else field)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError(f"Mixed reconciliation requires verified {field}.")
        active = field == "current_stops"
        for row in rows:
            record = row.get("reviewed_stop_record")
            stop_id = row.get("stop_loss_id")
            if (not isinstance(stop_id, str) or not stop_id or stop_id.strip() != stop_id
                or stop_id in seen or not isinstance(record, dict)
                or any(row.get(k) != v or record.get(k) != v for k, v in scope.items())
                or any(row.get(k) != record.get(k) for k in ("stop_loss_id", "side", "valid_until", "recorded_at"))
                or row.get("side") != side or not _native_digest(row.get("native_row_sha256"))
                or record.get("source") == "UNKNOWN"
                or any(not isinstance(record.get(k), str) or not record[k].strip()
                       for k in ("source", "strategy_intent", "strategy_reason", "trigger_type",
                                 "trigger_value_type", "order_price_type"))
                or any(type(record.get(k)) not in (int, float) or not math.isfinite(record[k])
                       for k in ("trigger_value", "order_price"))):
                raise ValueError("Mixed stop identity, scope or durable source metadata mismatch.")
            execution_terms = row.get("native_execution_terms")
            if campaign_side and (not active or execution_terms is None):
                raise ValueError("Campaign reconciliation requires current native stop execution terms.")
            if active and "native_execution_terms" in row:
                if (not isinstance(execution_terms, dict) or set(execution_terms) != {"order_valid_days", "currency"}
                    or row["native_row_sha256"] != _digest({"status": "ACTIVE", **stoploss_strategy_fingerprint(record), **execution_terms})):
                    raise ValueError("Native stop execution terms do not match the observed fingerprint.")
            seen.add(stop_id)
            retained = survivors is not None and stop_id in survivors
            # Legacy observations hashed the entire raw response, including quotes.
            if retained and "native_execution_terms" in survivors[stop_id] and execution_terms != survivors[stop_id]["native_execution_terms"]:
                raise ValueError("Previously reviewed surviving SELL execution terms changed.")
            if retained and (not active or any(row.get(k) != survivors[stop_id].get(k) for k in (
                "tenant_session_id", "account_id", "orderbook_id", "stop_loss_id", "side", "antal", "valid_until",
                "recorded_at", "reviewed_stop_record", "native_source",
            ))):
                raise ValueError("Previously reviewed surviving SELL row or terms changed.")
            antal = _quantity(row.get("antal"), "stop Antal")
            if antal <= 0 or antal != _quantity(record.get("volume"), "reviewed stop volume"):
                raise ValueError("Mixed stop Antal mismatch.")
            recorded, updated = (_aware_timestamp(record.get(k)) for k in ("recorded_at", "updated_at"))
            try:
                valid = date.fromisoformat(row["valid_until"])
            except (KeyError, ValueError, TypeError):
                raise ValueError("Mixed stop needs a broker validity date.") from None
            if (not recorded or not updated or not recorded <= updated <= decision
                or not campaign_side and not retained and recorded <= anchor
                or valid.isoformat() != row["valid_until"] or valid < recorded.astimezone(stockholm).date()):
                raise ValueError("Mixed stop chronology is ambiguous.")
            if active:
                if (row.get("native_source") != "AVANZA_ACTIVE_STOP_AND_REGISTRY"
                    or valid < datetime.now(stockholm).date()):
                    raise ValueError("Mixed current SELL stop lacks valid broker evidence.")
                current[stop_id] = antal
            elif (row.get("native_source") != "BROKER_REVIEWED_STOP_REGISTRY"
                  or row["native_row_sha256"] != _digest(record)
                  or row.get("terminal_cause") != "UNKNOWN"
                  or row.get("observation", "ABSENT_AFTER_RECORDED_VALIDITY") != "ABSENT_AFTER_RECORDED_VALIDITY"
                  or valid >= decision.astimezone(stockholm).date()):
                raise ValueError("Absent SELL stop proves neither execution nor terminal cause.")
    if survivors is not None and not survivors.keys() <= current.keys():
        raise ValueError("Previously reviewed surviving SELL row disappeared.")
    group = f"active_{side.lower()}"
    if len(current) != post[group + "_count"] or sum(current.values()) != Decimal(str(post[group + "_volume"])):
        raise ValueError(f"Verified active {side} stops do not explain present exposure.")
    if group + "_rows" in live:
        live_rows = live[group + "_rows"]
        if (not isinstance(live_rows, list) or len(live_rows) != len(current)
            or not all(isinstance(r, dict) for r in live_rows)
            or {r.get("stop_loss_id"): _quantity(r.get("antal"), "live stop Antal") for r in live_rows} != current):
            raise ValueError("Mixed current stop IDs or quantities differ from the live snapshot.")


def _verify_mixed_completion(prior, scope, candidate, proof) -> str:
    live, pre, post, anchor = _mixed_review_context(prior, scope, candidate, proof, completing=True)
    history = prior.get("mixed_reconciliation_history") or []
    pending = prior.get("pending_protection")
    review_status = _pending_review(pending, prior)[0]
    if (not history or history[-1].get("transition_kind") == "PROTECTION_COMPLETED"
        or prior.get("protection_classification") != "REPAIR_REQUIRED"
        or review_status not in {"CURRENT", "EXPIRED"}):
        raise ValueError("Completion requires a prior mixed pending protection decision with valid target and core.")
    if (candidate.get("protection_classification") != "CALIBRATED_STOP_PROFIT_LADDER"
        or candidate.get("pending_protection") is not None
        or _quantity(candidate.get("protection_target_antal"), "calibrated target")
        != _quantity(pending["target_sell_antal"], "pending target")
        or _quantity(candidate.get("retained_core_antal"), "calibrated core")
        != _quantity(pending["retained_core_antal"], "pending core")):
        raise ValueError("Completion requires the exact pending target and retained core.")
    campaign = _validated_existing_campaign(prior.get("campaign"))
    if campaign is not None and (
        Decimal(str(pending["retained_core_antal"])) < Decimal(str(campaign["frozen_core_floor_antal"]))
        or Decimal(str(pending["target_sell_antal"])) + _campaign_consumed(campaign, prior.get("campaign_history", []))
        > Decimal(str(campaign["cumulative_sale_allowance_antal"]))
    ):
        raise ValueError("Completion would breach the frozen campaign floor or allowance.")
    if (proof.get("no_new_executions") is not True or proof.get("fills") != [] or proof.get("absent_stops") != []
        or any(pre[k] != post[k] for k in _LIVE_STATE_FIELDS if k not in {"active_sell_count", "active_sell_volume"})
        or any(post[k] for k in _OPEN_ORDER_EXPOSURE_FIELDS) or post["active_buy_count"] != 0
        or post["active_sell_volume"] != pending["target_sell_antal"]
        or post["active_sell_count"] <= pre["active_sell_count"]):
        raise ValueError("Completion permits only additional active SELL rows exactly closing the gap.")
    mixed = history[-1]["verified_proof"]
    replay = proof.get("native_chronology")
    if (not isinstance(replay, dict) or replay.get("chronology_anchor") != mixed["chronology_anchor"]
        or proof.get("replay_anchor") != mixed["chronology_anchor"]
        or proof.get("mixed_review_fingerprint") != history[-1]["fingerprint"]
        or proof.get("original_fills_sha256") != _digest(mixed["fills"])
        or replay.get("verified_prior_fills") != mixed["fills"]):
        raise ValueError("Completion requires unchanged complete native replay from the original mixed anchor.")
    review = _aware_timestamp(candidate.get("source_snapshot_at"))
    if not review or not anchor < review <= datetime.now(timezone.utc):
        raise ValueError("Completion needs an aware, post-anchor reviewed source_snapshot_at.")
    survivors = {row["stop_loss_id"]: row for row in mixed["current_stops"]}
    _mixed_current_stops(proof, scope, live, post, anchor, review, survivors=survivors)
    new_ids = {row["stop_loss_id"] for row in proof["current_stops"]} - survivors.keys()
    if proof.get("added_stop_ids") != sorted(new_ids):
        raise ValueError("Completion must name exactly the newly active SELL stop IDs.")
    if any(row["stop_loss_id"] in new_ids for step in history for field in ("current_stops", "absent_stops")
           for row in step["verified_proof"][field]):
        raise ValueError("New SELL stop IDs must not reuse observed historical stop IDs.")
    return review_status


def _campaign_proofs(prior, *, post_freeze=False):
    for step in prior.get("exposure_review_history", []):
        if post_freeze and not step["kind"].startswith("CAMPAIGN_"):
            continue
        yield step["proof"]
    for step in prior.get("mixed_reconciliation_history", []):
        if post_freeze and not step["prior_plan"].get("campaign"):
            continue
        yield step["verified_proof"]
    for sale in prior.get("campaign_history", [])[prior["campaign"].get("baseline_history_offset", 0):]:
        if "verified_sell_sources" in sale:
            yield {"fills": sale["verified_sell_sources"], "native_chronology": sale["native_chronology"]}
    if not post_freeze and "baseline_replay" in prior["campaign"]:
        yield prior["campaign"]["baseline_replay"]


def campaign_replay_window_start(prior):
    """Include older overlapping cash windows: legacy receipts have hashes, not individual cash dates."""
    baseline = _aware_timestamp(prior["campaign"].get("baseline_at"))
    if not baseline:
        raise ValueError("Campaign reconciliation requires a dated baseline.")
    start = baseline_day = baseline.astimezone(ZoneInfo("Europe/Stockholm")).date()
    for proof in _campaign_proofs(prior):
        native = proof.get("native_chronology", {})
        if native.get("excluded_cash_hashes") and date.fromisoformat(native["date_range"]["to"]) >= baseline_day:
            start = min(start, date.fromisoformat(native["date_range"]["from"]))
    return start


def campaign_baseline_day_sources(prior):
    """Bind any previously proved baseline-day group to its original native identities."""
    day = datetime.fromisoformat(prior["campaign"]["baseline_at"]).astimezone(ZoneInfo("Europe/Stockholm")).date().isoformat()
    known = {}
    def retain(rows):
        for r in rows:
            side = r["side"]
            if (r["executed_at"] == day and r.get("chronology_basis") == f"COMPLETE_{side}_INVENTORY_PARITY"
                and side in {"BUY", "SELL"} and _native_digest(r.get("native_row_sha256"))):
                sid, terms = r["transaction_id"], (side, r["native_row_sha256"])
                if known.setdefault(sid, terms) != terms:
                    raise ValueError("Conflicting prior baseline-day native proof.")
    for step in prior.get("exposure_review_history", []):
        if step["kind"] in {"CAMPAIGN_BUY_REFRESH", "CAMPAIGN_SELL", "CAMPAIGN_RECONCILIATION"}:
            retain(step["proof"]["fills"])
    for sale in prior.get("campaign_history", [])[prior["campaign"].get("baseline_history_offset", 0):]:
        retain(sale.get("verified_sell_sources", []))
    return known


def _legacy_singular_bound(prior):
    """A plan already containing a windowless sale bounds when its verification could have occurred."""
    history = prior.get("campaign_history", [])
    bound = None
    for sale in history[prior["campaign"].get("baseline_history_offset", 0):]:
        if "source_transaction_id" in sale:
            stamp = _aware_timestamp(prior.get("legacy_singular_recorded_by") or prior.get("updated_at"))
            source = sale["source_transaction_at"]
            executed = _aware_timestamp(source)
            if (not stamp or (executed > stamp if executed else
                              date.fromisoformat(source) > stamp.astimezone(ZoneInfo("Europe/Stockholm")).date())):
                raise ValueError("Legacy singular sale contradicts its recorded chronology.")
            bound = stamp
    return bound


def _campaign_inventory_cutoff(prior, baseline):
    stamp = prior.get("campaign_inventory_verified_at")
    if stamp is not None:
        observed = _aware_timestamp(stamp)
        if not observed or observed < baseline or observed > datetime.now(timezone.utc):
            raise ValueError("Invalid native campaign inventory checkpoint.")
        return observed
    # Legacy receipts without a capture clock cannot disambiguate a new fill
    # on their last broker-local day. Never advance on a metadata-only write.
    cutoff = _aware_timestamp(prior["campaign"].get("registered_at")) or baseline
    bound = _legacy_singular_bound(prior)
    if bound is not None:
        cutoff = max(cutoff, bound)
    for p in _campaign_proofs(prior, post_freeze=True):
        window = p.get("native_chronology", {}).get("date_range")
        if window:
            end = datetime.combine(date.fromisoformat(window["to"]), datetime.max.time(), ZoneInfo("Europe/Stockholm"))
            cutoff = max(cutoff, end)
    return cutoff


def _campaign_replay(prior, scope, candidate, proof, execution_ids):
    """Replay the whole frozen inventory, distinguishing already recorded fills by identity, not net Antal."""
    campaign = _validated_existing_campaign(prior.get("campaign"))
    if not campaign or not campaign.get("baseline_at"):
        raise ValueError("An existing dated frozen campaign is required.")
    live, pre, post, anchor = _mixed_review_context(prior, scope, candidate, proof, campaign=True)
    migration = legacy_open_buy_migration(prior, post)
    if (not post["holding"] or prior.get("pending_protection") is not None
        or candidate.get("protection_classification") != "REPAIR_REQUIRED" or candidate.get("pending_protection")
        or post["open_sell_count"] or post["open_buy_count"] and not migration):
        raise ValueError("Campaign reconciliation requires a held position, no pending decision or regular orders, and REPAIR_REQUIRED.")
    now = datetime.now(timezone.utc)
    stockholm = ZoneInfo("Europe/Stockholm")
    start_day = anchor.astimezone(stockholm).date()
    window = proof.get("native_chronology", {}).get("date_range", {})
    if (anchor > now or window.get("from") != campaign_replay_window_start(prior).isoformat()
        or window.get("to") != now.astimezone(stockholm).date().isoformat()):
        raise ValueError("Native campaign chronology must span the immutable baseline through today.")
    for side in ("SELL", "BUY"):
        _mixed_current_stops(proof, scope, live, post, anchor, now, campaign_side=side)
    if {r["stop_loss_id"] for r in proof["current_stops"]} & {r["stop_loss_id"] for r in proof["current_buy_stops"]}:
        raise ValueError("Duplicate active campaign stop identity.")

    orders = proof["current_orders"]
    if migration:
        if (execution_ids != [] or len(orders) != 1 or not isinstance(orders[0], dict)
            or any(orders[0].get(k) != v for k, v in scope.items())
            or orders[0].get("side") != "BUY" or orders[0].get("native_source") != "AVANZA_OPEN_ORDERS"
            or orders[0].get("status") not in {"ACTIVE", "OPEN", "WAITING", "PENDING", "QUEUED"}
            or not isinstance(orders[0].get("order_id"), str) or not orders[0]["order_id"].strip()
            or not _native_digest(orders[0].get("native_row_sha256"))
            or _quantity(orders[0].get("price"), "regular BUY price") <= 0
            or _quantity(orders[0].get("antal"), "regular BUY volume") != _quantity(post["open_buy_volume"], "open BUY")
            or date.fromisoformat(orders[0].get("valid_until", "")) < now.astimezone(stockholm).date()):
            raise ValueError("Migration needs zero new executions and the exact native regular BUY.")
        previous = _review_tip(prior)
        for field in ("current_stops", "current_buy_stops"):
            old = {r["stop_loss_id"]: r for r in previous.get(field, [])}
            current = proof[field]
            if (len(old) != len(current) or any(not _surviving_stop_terms(old.get(r["stop_loss_id"]), r, require_digest=False)
                                                 for r in current)):
                raise ValueError("Migration cannot change previously reviewed stop exposure.")
    elif orders:
        raise ValueError("Unexpected regular order evidence outside the legacy BUY migration.")

    fills = proof.get("fills")
    if not isinstance(fills, list) or not all(isinstance(r, dict) for r in fills):
        raise ValueError("A complete list of native campaign executions is required.")
    held = _quantity(campaign["approved_baseline_antal"], "frozen baseline")
    floor = _quantity(campaign["frozen_core_floor_antal"], "frozen floor")
    checkpoint = _campaign_inventory_cutoff(prior, anchor)
    checkpoint_day = checkpoint.astimezone(stockholm).date()
    if fills:
        sides = {r.get("side") for r in fills}
        if not sides <= {"BUY", "SELL"}:
            raise ValueError("Unsupported campaign execution side.")
        anchor_rows = campaign_baseline_day_sources(prior)
        # Admit candidates only to the full inventory check, not as proved historical fills.
        if not anchor_rows and checkpoint_day == start_day:
            anchor_rows = {r.get("transaction_id"): (r["side"], r.get("native_row_sha256"))
                           for r in fills if r.get("executed_at") == start_day.isoformat()}
        _mixed_inventory(fills, scope, {"holding": held}, post, anchor, now, sides=sides, live_readback=True,
                         proven_anchor_rows=anchor_rows)
    days = {}
    for r in fills:
        stamp = r["executed_at"]
        moment = _aware_timestamp(stamp)
        day = moment.astimezone(stockholm).date() if moment else date.fromisoformat(stamp)
        if (r.get("chronology_anchor") != campaign["baseline_at"] or r.get("chronology_complete") is not True
            or any(not isinstance(r.get(k), str) or len(r[k]) != 3 or not r[k].isascii() or not r[k].isalpha()
                   or not r[k].isupper() for k in ("source_price_currency", "source_amount_currency"))):
            raise ValueError("Native campaign execution lacks exact anchored economics.")
        days.setdefault(day, []).append((moment, r["transaction_id"], r))
    by_id = {}
    conservative_days = []
    for day, group in sorted(days.items()):
        mixed = len({row["side"] for _, _, row in group}) > 1
        if mixed and any(moment is None for moment, _, _ in group):
            if day == start_day or any(moment is not None for moment, _, _ in group):
                raise ValueError("Ambiguous native campaign BUY/SELL execution order.")
            # This is a risk bound, not a reconstruction of actual intraday times.
            conservative_days.append(day.isoformat())
            group.sort(key=lambda item: (item[2]["side"] != "SELL", item[1]))
        else:
            group.sort(key=lambda item: (item[0] is not None, item[0], item[1]))
            if mixed and any(a[0] == b[0] and a[2]["side"] != b[2]["side"] for a, b in zip(group, group[1:])):
                raise ValueError("Ambiguous native campaign BUY/SELL execution order.")
        for _, sid, row in group:
            held += Decimal(str(row["signed_antal"]))
            if held < floor:
                raise ValueError("Native campaign execution breaches the frozen floor.")
            by_id[sid] = row
    if held != _quantity(post["holding"], "live holding"):
        raise ValueError("Native replay does not explain the exact holding.")

    history = prior.get("campaign_history", [])
    consumed = _campaign_consumed(campaign, history)
    known = set()
    for sale in history[campaign.get("baseline_history_offset", 0):]:
        for item in sale.get("source_transactions", [sale]):
            sid = item["source_transaction_id"]
            row = by_id.get(sid)
            if (not row or sid in known or row["side"] != "SELL" or row["antal"] != item["source_antal"]
                or row["executed_at"] != item["source_transaction_at"]):
                raise ValueError("Missing, duplicated or changed previously charged native sale.")
            known.add(sid)
        for source in sale.get("verified_sell_sources", []):
            if by_id[source["transaction_id"]]["native_row_sha256"] != source["native_row_sha256"]:
                raise ValueError("Previously charged sale economics changed.")
    # Verify both sides of all earlier post-baseline native proofs, including
    # BUYs (which consume no allowance) and an anchored baseline's own replay.
    cash = proof["native_chronology"]["excluded_cash_hashes"]
    execution_ids_seen = by_id.keys() | set(proof["native_chronology"].get("excluded_pre_review_ids", ()))
    for previous in _campaign_proofs(prior):
        native = previous.get("native_chronology", {})
        old_cash = native.get("excluded_cash_hashes", {})
        _reject_cash_execution_overlap(execution_ids_seen, previous)
        # Entire overlapping historical windows were fetched. A non-overlapping
        # source need not recur, but the same durable ID cannot change its economics.
        covered = old_cash and native["date_range"]["from"] >= window["from"] and native["date_range"]["to"] <= window["to"]
        if any(cash.get(sid) != digest for sid, digest in old_cash.items() if covered or sid in cash):
            raise ValueError("Previously reviewed campaign cash posting disappeared or changed.")
        for sid, digest in previous.get("replayed_source_hashes", {}).items():
            if sid not in by_id or by_id[sid]["native_row_sha256"] != digest:
                raise ValueError("Previously replayed campaign execution disappeared or changed.")
        for r in previous["fills"]:
            stamp = r["executed_at"]
            moment = _aware_timestamp(stamp)
            if (moment <= anchor if moment else date.fromisoformat(stamp) < start_day):
                continue
            sid = r["transaction_id"]
            if sid not in by_id or by_id[sid]["native_row_sha256"] != r["native_row_sha256"]:
                raise ValueError("Missing or changed previously reviewed campaign execution.")
            known.add(sid)
    if sum((Decimal(str(by_id[s]["antal"])) for s in known if by_id[s]["side"] == "SELL"), Decimal(0)) != consumed:
        raise ValueError("Native sales do not equal previously consumed campaign allowance.")
    fresh = [r for s, r in by_id.items() if s not in known]
    if (not isinstance(execution_ids, list) or execution_ids and _normalized_source_ids(execution_ids) != execution_ids
        or {r["transaction_id"] for r in fresh} != set(execution_ids)):
        raise ValueError("execution_ids must exactly name every new native execution once.")
    if pre == post and not fresh:
        previous = _review_tip(prior)
        # A superseded two-sided attestation may be recovered once by a full
        # replay. A position never tracked at row level cannot assert replacement.
        unverified = not previous or "current_buy_stops" not in previous
        if (unverified and not campaign_tracks_stop_rows(prior)) or not unverified and all(
            {r["stop_loss_id"]: r["native_row_sha256"] for r in previous[key]}
            == {r["stop_loss_id"]: r["native_row_sha256"] for r in proof[key]}
            for key in ("current_stops", "current_buy_stops")
        ):
            raise ValueError("No verified campaign exposure change and no new executions.")
    if _quantity(pre["holding"], "prior holding") + sum(Decimal(str(r["signed_antal"])) for r in fresh) != held:
        raise ValueError("New executions do not explain the reviewed holding change.")
    # Only a wholly new one-sided group can explain the entire checkpoint-day
    # delta. Known fills were already reflected in pre; do not infer them again.
    checkpoint_date = checkpoint_day.isoformat()
    parity_side = None
    for index, row in enumerate(fresh):
        if row["executed_at"] != checkpoint_date:
            _execution_day(row["executed_at"], checkpoint, now, live_readback=True)
            continue
        if parity_side is None:
            parity_side = row["side"]
            if any(sid in known or fill["side"] != parity_side for _, sid, fill in days[checkpoint_day]):
                raise ValueError("Date-only checkpoint fills require a single side and no previously recorded IDs.")
        fresh[index] = {**row, "chronology_basis": f"COMPLETE_{parity_side}_INVENTORY_PARITY"}
    sales = [r for r in fresh if r["side"] == "SELL"]
    sold = sum((Decimal(str(r["antal"])) for r in sales), Decimal(0))
    remaining = _quantity(campaign["cumulative_sale_allowance_antal"], "allowance") - consumed - sold
    outstanding = _quantity(post["active_sell_volume"], "active SELL")
    if outstanding > remaining or held - outstanding < floor:
        raise ValueError("Active SELL exposure breaches the remaining allowance or frozen floor.")
    replayed = {s: r["native_row_sha256"] for s, r in by_id.items() if s in known}
    receipt = {**proof, "fills": fresh, "replayed_source_hashes": replayed}
    if conservative_days:
        receipt.update(chronology_mode="CONSERVATIVE_SAME_DAY_WORST_CASE", conservative_days=conservative_days)
    return receipt, sales, sold, remaining


def _campaign_reconciliation_sale(step):
    proof = step["proof"]
    rows = [{"source_transaction_id": r["transaction_id"], "source_transaction_at": r["executed_at"],
             "source_antal": r["antal"]} for r in proof["fills"] if r["side"] == "SELL"]
    return {"transition_id": step["fingerprint"], "source_antal": step["gross_sell_antal"],
            **(rows[0] if len(rows) == 1 else {"source_transactions": rows}),
            "evidence_source_ids": [r["source_transaction_id"] for r in rows], "stop_terminal_cause": "UNKNOWN",
            "pre_fingerprint": proof["pre_fingerprint"], "post_fingerprint": proof["post_fingerprint"],
            "prior_plan": step["prior_plan"]}


def _validate_mixed_history(entry: dict[str, Any]) -> None:
    reviews = entry.get("exposure_review_history", [])
    if not isinstance(reviews, list):
        raise ValueError("Exposure review history must be an array.")
    previous = None
    for index, step in enumerate(reviews):
        if (step["previous"] != previous or step["fingerprint"] != _digest({k: v for k, v in step.items() if k != "fingerprint"})
            or any(step["proof"][k] != entry[k] for k in ("account_id", "orderbook_id", "tenant_session_id"))):
            raise ValueError("Exposure review history integrity mismatch.")
        campaign = entry.get("campaign_history", [])
        mixed = entry.get("mixed_reconciliation_history", [])
        c, m = step["campaign_count"], step["mixed_count"]
        if not (0 <= c <= len(campaign) and 0 <= m <= len(mixed)):
            raise ValueError("Exposure review history references a missing checkpoint.")
        if step["kind"] == "CAMPAIGN_SELL":
            if not c or (campaign[c - 1]["pre_fingerprint"], campaign[c - 1]["post_fingerprint"]) != (
                step["proof"]["pre_fingerprint"], step["proof"]["post_fingerprint"]
            ):
                raise ValueError("Exposure review does not match the recorded campaign sale.")
        elif step["kind"] not in {"NO_SELL_REFRESH", "MIXED_INVENTORY_REFRESH", "CAMPAIGN_EXPOSURE_ONLY",
                                  "CAMPAIGN_BUY_REFRESH", "CAMPAIGN_RECONCILIATION"}:
            raise ValueError("Unknown exposure review kind.")
        if step["kind"] == "CAMPAIGN_RECONCILIATION":
            sales = [r for r in step["proof"]["fills"] if r["side"] == "SELL"]
            if sales and (not c or campaign[c - 1] != _campaign_reconciliation_sale(step)):
                raise ValueError("Campaign reconciliation lost its native sale charge.")
            prior = {**step["prior_plan"], "campaign_history": campaign[:c - bool(sales)]}
            if index:
                prior["exposure_review_history"] = reviews[:index]
            if m:
                prior["mixed_reconciliation_history"] = mixed[:m]
            if prior["campaign"] != entry["campaign"] or _digest(prior) != step["proof"]["prior_plan_sha256"]:
                raise ValueError("Campaign reconciliation lost its frozen preimage.")
            checkpoint = position_strategy_live_fingerprint(prior)
        elif not previous and not c and not m:
            prior = step.get("prior_plan")
            if (step["kind"] not in {"CAMPAIGN_EXPOSURE_ONLY", "CAMPAIGN_BUY_REFRESH"} or not isinstance(prior, dict)
                or prior.get("campaign") != entry.get("campaign") or _digest(prior) != step["proof"]["prior_plan_sha256"]):
                raise ValueError("Campaign exposure review does not bind the existing baseline and plan.")
            checkpoint = position_strategy_live_fingerprint(prior)
        elif not previous:
            checkpoint = (mixed[m - 1]["verified_proof"]["post_fingerprint"] if m else
                          campaign[c - 1]["post_fingerprint"])
        elif previous_step["mixed_count"] != m:
            checkpoint = mixed[m - 1]["verified_proof"]["post_fingerprint"]
        elif c - (step["kind"] == "CAMPAIGN_SELL") > previous_step["campaign_count"]:
            checkpoint = campaign[c - 1 - (step["kind"] == "CAMPAIGN_SELL")]["post_fingerprint"]
        else:
            checkpoint = previous_step["proof"]["post_fingerprint"]
        if step["proof"]["pre_fingerprint"] != checkpoint:
            raise ValueError("Exposure review lost its preceding reviewed fingerprint.")
        previous_step = step
        previous = step["fingerprint"]
    tip = _review_tip(entry)
    if tip and tip["post_fingerprint"] != position_strategy_live_fingerprint(entry):
        raise ValueError("Exposure review checkpoint does not match the active position.")
    if "mixed_reconciliation_history" not in entry:
        return
    history = entry["mixed_reconciliation_history"]
    if not isinstance(history, list) or not history:
        raise ValueError("Mixed reconciliation history must be a nonempty array.")
    prefix = []
    for step in history:
        payload = {key: step[key] for key in ("prior_plan", "verified_proof", "reviewed_plan")}
        if "transition_kind" in step:
            if step["transition_kind"] not in {"PROTECTION_COMPLETED", "PENDING_SUPERSEDED"} or not prefix:
                raise ValueError("Invalid mixed protection completion history.")
            payload["transition_kind"] = step["transition_kind"]
            if "pending_review_status_at_completion" in step:
                payload["pending_review_status_at_completion"] = step["pending_review_status_at_completion"]
            if "post_sale_decision" in step:
                payload["post_sale_decision"] = step["post_sale_decision"]
        prior = payload["prior_plan"]
        proof = payload["verified_proof"]
        full_prior = {**prior, "mixed_reconciliation_history": prefix} if prefix else prior
        if (step["fingerprint"] != _digest(payload) or proof["prior_plan_sha256"] != _digest(full_prior)
            or any(proof[k] != entry[k] for k in ("tenant_session_id", "account_id", "orderbook_id"))):
            raise ValueError("Mixed reconciliation history scope or fingerprint mismatch.")
        prefix.append(step)
    if not tip and history[-1]["verified_proof"]["post_fingerprint"] != position_strategy_live_fingerprint(entry):
        raise ValueError("Mixed reconciliation history differs from the active reviewed state.")


def _validate_archive_evidence(
    prior: dict[str, Any], scope: dict[str, str], closure: Any, sources: Any,
) -> list[str]:
    if any(prior.get(k) != v for k, v in scope.items()):
        raise ValueError("Archive prior plan scope mismatch.")
    _exact_fingerprint(prior)
    if any(not isinstance(prior.get(k), str) or not prior[k].strip() for k in _REQUIRED_PLAN_TEXT_FIELDS):
        raise ValueError("Archive needs a complete prior plan.")
    _validated_existing_campaign(prior.get("campaign"))
    history = prior.get("campaign_history", [])
    if not isinstance(history, list):
        raise ValueError("Archive requires valid prior campaign_history.")
    for row in history:
        if (not isinstance(row, dict) or not isinstance(row.get("prior_plan"), dict)
            or any(row["prior_plan"].get(k) != v for k, v in scope.items())
            or not isinstance(row.get("post_fingerprint"), dict)
            or not all(_sale_source_ids(row)) or not row.get("transition_id")):
            raise ValueError("Archive requires exact prior campaign transition history.")
    if history and not _review_tip(prior) and history[-1]["post_fingerprint"] != position_strategy_live_fingerprint(prior):
        raise ValueError("Archive prior campaign history does not match the reviewed fingerprint.")
    anchor = _aware_timestamp(prior.get("updated_at"))
    if anchor is None or prior["holding"] <= 0:
        raise ValueError("Archive needs a dated, positive prior holding.")
    fields = {*_LIVE_STATE_FIELDS, "fund_order_count", "failed_order_count", "unresolved_order_count"}
    if not isinstance(closure, dict) or set(closure) != fields:
        raise ValueError("Archive closure_state must contain every zero-exposure field.")
    for field, value in closure.items():
        if field in scope:
            if value != scope[field]:
                raise ValueError(f"Archive closure_state {field} mismatch.")
        elif type(value) not in (int, float) or value != 0:
            raise ValueError(f"Archive requires explicit zero {field}.")
    if not isinstance(sources, list) or not sources or not all(isinstance(s, dict) for s in sources):
        raise ValueError("Archive requires native verified final SELL sources.")
    ids = [s.get("transaction_id") for s in sources]
    if _normalized_source_ids(ids) != ids or any(i.lower().startswith("intra-day-") for i in ids):
        raise ValueError("Archive requires distinct durable final SELL transaction IDs.")
    total = Decimal(0)
    now = datetime.now(timezone.utc)
    for source in sources:
        if (any(source.get(k) != v for k, v in scope.items())
            or source.get("side") != "SELL" or source.get("durable") is not True
            or source.get("chronology_complete") is not True
            or source.get("chronology_anchor") != prior["updated_at"]
            or source.get("intervening_source_ids") != ids):
            raise ValueError("Archive SELL source scope or native chronology mismatch.")
        _execution_day(source.get("executed_at"), anchor, now, live_readback=True)
        if source.get("native_source") != "AVANZA_TRANSACTIONS_DETAILS" or not _native_digest(source.get("native_row_sha256")):
            raise ValueError("Archive requires native SELL row provenance.")
        for field in ("antal", "source_price", "source_amount"):
            if _quantity(source.get(field), field) <= 0:
                raise ValueError(f"Archive SELL source {field} must be positive.")
        total += Decimal(str(source["antal"]))
    if total != Decimal(str(prior["holding"])):
        raise ValueError("Archive final SELL Antal must exactly exhaust prior holding.")
    return ids


def _archive_token(record: dict[str, Any]) -> str:
    return _digest({key: record[key] for key in (
        "tenant_session_id", "account_id", "orderbook_id", "prior_plan",
        "prior_history_fingerprint", "closure_state", "verified_sell_sources",
    )})


def _empty_registry() -> dict[str, Any]:
    now = _utc_timestamp()
    return {
        "version": REGISTRY_VERSION,
        "created_at": now,
        "updated_at": now,
        "accounts": {},
    }


class PositionStrategyRegistry:
    """Atomic file-backed registry for reviewed per-position strategy plans."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.load_error = ""
        self._file_stamp: tuple[int, int, int] | None = None
        self._data = self._load()

    @staticmethod
    def _stamp(info: os.stat_result) -> tuple[int, int, int]:
        return info.st_ino, info.st_size, info.st_mtime_ns

    def _refresh_locked(self) -> None:
        try:
            stamp = self._stamp(self.path.stat())
        except FileNotFoundError:
            stamp = None
        if stamp != self._file_stamp and not self.load_error:
            self._data = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            with self.path.open(encoding="utf-8") as handle:
                self._file_stamp = self._stamp(os.fstat(handle.fileno()))
                payload = json.load(handle)
            if not isinstance(payload, dict):
                raise ValueError("registry root must be an object")
            if int(payload.get("version", -1)) != REGISTRY_VERSION:
                raise ValueError(
                    f"unsupported registry version {payload.get('version')!r}"
                )
            accounts = payload.get("accounts")
            if not isinstance(accounts, dict):
                raise ValueError("registry accounts must be an object")
            for account_id, account in accounts.items():
                if not isinstance(account, dict) or not isinstance(
                    account.get("positions"), dict
                ):
                    raise ValueError("registry account positions must be an object")
                if any(
                    not isinstance(entry, dict)
                    for entry in account["positions"].values()
                ):
                    raise ValueError("registry position entries must be objects")
                for entry in account["positions"].values():
                    _validate_mixed_history(entry)
                archives = account.get("archives", {})
                if not isinstance(archives, dict):
                    raise ValueError("registry archives must be an object")
                for book, rows in archives.items():
                    if not isinstance(rows, list) or not rows:
                        raise ValueError("registry archive history must be a nonempty array")
                    previous = None
                    for row in rows:
                        scope = _archive_scope(row["tenant_session_id"], account_id, book)
                        if (row["archived"] is not True or not _aware_timestamp(row["archived_at"])
                            or row["trade_authority"] is not False
                            or any(row.get(k) != v for k, v in scope.items())
                            or row["prior_history_fingerprint"] != previous
                            or row["fingerprint"] != _archive_token(row)):
                            raise ValueError("registry archive scope, fingerprint or history mismatch")
                        _validate_archive_evidence(
                            row["prior_plan"], scope, row["closure_state"], row["verified_sell_sources"],
                        )
                        _validate_mixed_history(row["prior_plan"])
                        previous = _digest(row)
            return payload
        except FileNotFoundError:
            if self._file_stamp is not None:
                self.load_error = "Existing registry file disappeared."
            return _empty_registry()
        except Exception as exc:
            self.load_error = str(exc)
            return _empty_registry()

    def _ensure_writable(self) -> None:
        if self.load_error:
            raise RuntimeError(
                "Position strategy registry could not be loaded; refusing to "
                f"overwrite it: {self.load_error}"
            )

    @contextmanager
    def _transaction(self, *, write: bool):
        """Serialize cooperating writers across registry instances and atomically refresh."""
        with self._lock:
            self._ensure_writable()
            fd = None
            try:
                if write:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    fd = os.open(str(self.path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    self._data = self._load()
                else:
                    self._refresh_locked()
                self._ensure_writable()
                yield
            except BaseException:
                if write:
                    self._data = self._load()
                raise
            finally:
                if fd is not None:
                    os.close(fd)

    def _save_locked(self) -> None:
        self._ensure_writable()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data["updated_at"] = _utc_timestamp()
        handle = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self.path.parent,
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            delete=False,
        )
        temporary_path = Path(handle.name)
        try:
            with handle:
                json.dump(self._data, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
                stamp = self._stamp(os.fstat(handle.fileno()))
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, self.path)
            self._file_stamp = stamp
        finally:
            temporary_path.unlink(missing_ok=True)

    def _account_positions_locked(
        self,
        account_id: str,
        *,
        create: bool = False,
    ) -> dict[str, dict[str, Any]]:
        token = str(account_id or "").strip()
        if not token:
            raise ValueError("account_id is required.")
        accounts = self._data.setdefault("accounts", {})
        account = accounts.get(token)
        if not isinstance(account, dict):
            if not create:
                return {}
            account = {"positions": {}}
            accounts[token] = account
        positions = account.get("positions")
        if not isinstance(positions, dict):
            if not create:
                return {}
            positions = {}
            account["positions"] = positions
        return positions

    def register_campaign_baselines(
        self, *, tenant_session_id: str, account_id: str, items: list[dict[str, Any]],
        live_states: dict[str, dict[str, Any]], confirm: bool = False,
        expected_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """Preview or initialize a batch of immutable local campaigns; never rebaseline a position."""
        if type(confirm) is not bool or not isinstance(items, list) or not items:
            raise ValueError("Campaign registration requires a nonempty item array and boolean confirm.")
        if confirm and not _native_digest(expected_fingerprint):
            raise ValueError("Confirmation requires the preview's expected_fingerprint.")
        with self._transaction(write=confirm):
            positions = self._account_positions_locked(account_id)
            archives = self._data["accounts"].get(account_id, {}).get("archives", {})
            now = datetime.now(timezone.utc)
            day = now.astimezone(ZoneInfo("Europe/Stockholm")).date().isoformat()
            baseline_at = now.isoformat()
            seen = set()
            rows, rejected, bindings = [], [], []
            for index, item in enumerate(items):
                book = item.get("orderbook_id") if isinstance(item, dict) else None
                try:
                    scope = _archive_scope(tenant_session_id, account_id, book)
                    if book in seen:
                        raise ValueError("Duplicate orderbook in baseline batch.")
                    seen.add(book)
                    prior = positions.get(book)
                    live = live_states.get(book)
                    last_archive = (archives.get(book) or [{}])[-1].get("fingerprint")
                    campaign, consumed = _baseline_terms(scope, prior, live, item, baseline_at, day, last_archive)
                    if prior.get("mixed_reconciliation_history") and self.enrich(live)["position_strategy_mismatches"]:
                        raise ValueError("Mixed plan SELL rows differ; review the position first.")
                except ValueError as exc:
                    rejected.append({"index": index, "orderbook_id": book, "reason": str(exc)})
                    continue
                rows.append({"orderbook_id": book, "campaign": campaign, "historical_sale_antal": consumed})
                if "pending_review_fingerprint" in item:
                    rows[-1]["remaining_sale_allowance_antal"] = _normalized_number(
                        campaign["cumulative_sale_allowance_antal"] - campaign["sale_consumed_before_history_antal"]
                    )
                bindings.append([item, _digest(prior), _digest(live), campaign["campaign_id"]])
            token = None if rejected else _digest([tenant_session_id, account_id, day, bindings])
            if confirm:
                if rejected:
                    raise ValueError("Campaign batch rejected; nothing registered: " + "; ".join(
                        f"{r['orderbook_id']}: {r['reason']}" for r in rejected
                    ))
                if token != expected_fingerprint:
                    raise ValueError("Campaign expected_fingerprint no longer matches the preview.")
                for row in rows:
                    # Preserve the reviewed plan's chronology anchor, fingerprint and full history.
                    positions[row["orderbook_id"]].update(campaign=row["campaign"], campaign_status="CURRENT")
                self._save_locked()
            return {"ok": not rejected, "dry_run": not confirm, "fingerprint": token,
                    "items": deepcopy(rows), "rejections": rejected, "registry_write_committed": confirm,
                    "broker_mutation": False, "trade_authority": False}

    def health(self) -> dict[str, Any]:
        with self._lock:
            self._refresh_locked()
            accounts = self._data.get("accounts")
            accounts = accounts if isinstance(accounts, dict) else {}
            entry_count = sum(
                len(account.get("positions", {}))
                for account in accounts.values()
                if isinstance(account, dict)
                and isinstance(account.get("positions"), dict)
            )
            return {
                "available": not bool(self.load_error),
                "load_error": self.load_error or None,
                "path": str(self.path),
                "version": REGISTRY_VERSION,
                "entry_count": entry_count,
                "updated_at": self._data.get("updated_at"),
            }

    def ensure_writable(self) -> None:
        with self._lock:
            self._ensure_writable()

    def lookup(self, account_id: str, orderbook_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._refresh_locked()
            entry = self._account_positions_locked(account_id).get(
                str(orderbook_id or "").strip()
            )
            return deepcopy(entry) if isinstance(entry, dict) else None

    def lookup_archive_history(
        self, *, tenant_session_id: str, account_id: str, orderbook_id: str,
    ) -> list[dict[str, Any]]:
        """Return detached, oldest-first local archive records, never active plans."""
        _archive_scope(tenant_session_id, account_id, orderbook_id)
        with self._transaction(write=False):
            account = self._data["accounts"].get(account_id, {})
            history = account.get("archives", {}).get(orderbook_id, [])
            return deepcopy([row for row in history if row["tenant_session_id"] == tenant_session_id])

    def archive_closed_position(
        self, *, tenant_session_id: str, account_id: str, orderbook_id: str,
        closure_state: dict[str, Any], verified_sell_sources: list[dict[str, Any]],
        confirm: bool = False, expected_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """Retire only this reviewed preimage. Never authorizes trades or credits a sale lot."""
        scope = _archive_scope(tenant_session_id, account_id, orderbook_id)
        if type(confirm) is not bool:
            raise ValueError("Archive confirm must be a boolean.")
        with self._transaction(write=confirm):
            prior = self._account_positions_locked(account_id).get(orderbook_id)
            if prior is None:
                raise ValueError("Archive requires an active exact prior plan.")
            account = self._data["accounts"][account_id]
            history = account.get("archives", {}).get(orderbook_id, [])
            ids = _validate_archive_evidence(prior, scope, closure_state, verified_sell_sources)
            _, used_sources = self._allocated_sources_locked()
            if used_sources.intersection(ids):
                raise ValueError("Archive final SELL source is already allocated.")
            record = {
                **scope, "prior_plan": prior,
                "prior_history_fingerprint": _digest(history[-1]) if history else None,
                "closure_state": deepcopy(closure_state),
                "verified_sell_sources": deepcopy(verified_sell_sources),
                "trade_authority": False, "archived": confirm,
            }
            token = record["fingerprint"] = _archive_token(record)
            if (confirm or expected_fingerprint is not None) and expected_fingerprint != token:
                raise ValueError("Archive expected_fingerprint does not match the reviewed closure.")
            if confirm:
                record["archived_at"] = _utc_timestamp()
                account.setdefault("archives", {}).setdefault(orderbook_id, []).append(record)
                del account["positions"][orderbook_id]
                self._save_locked()
            return deepcopy(record)

    def reconcile_campaign(self, *, tenant_session_id, account_id, orderbook_id, candidate, verified_proof,
                           execution_ids, confirm=False, expected_fingerprint=None):
        """Append a source-bound repair checkpoint without changing the campaign or any broker order."""
        scope = _archive_scope(tenant_session_id, account_id, orderbook_id)
        if type(confirm) is not bool:
            raise ValueError("confirm must be a boolean.")
        with self._transaction(write=confirm):
            positions = self._account_positions_locked(account_id)
            prior = positions.get(orderbook_id)
            if not prior:
                raise ValueError("Campaign reconciliation requires an existing position.")
            proof, sales, sold, remaining = _campaign_replay(prior, scope, candidate, verified_proof, execution_ids)
            _, allocated = self._allocated_sources_locked()
            if allocated.intersection(execution_ids):
                raise ValueError("A new campaign execution is already allocated.")
            entry = self._entry_from_candidate(candidate, tenant_session_id=tenant_session_id, source=prior["source"],
                                               existing=prior, verified_mixed=True)
            reviews = prior.get("exposure_review_history", [])
            histories = {"campaign_history", "mixed_reconciliation_history", "exposure_review_history"}
            step = {"kind": "CAMPAIGN_RECONCILIATION", "proof": proof,
                    "prior_plan": {k: v for k, v in prior.items() if k not in histories},
                    "reviewed_plan": {k: v for k, v in entry.items() if k not in histories and k not in ("updated_at", "campaign_inventory_verified_at")},
                    "previous": reviews[-1]["fingerprint"] if reviews else None,
                    "mixed_count": len(prior.get("mixed_reconciliation_history", [])),
                    "campaign_count": len(entry["campaign_history"]) + bool(sales), "gross_sell_antal": float(sold)}
            if Decimal(str(step["gross_sell_antal"])) != sold:
                raise ValueError("Gross campaign sales are not exactly representable.")
            token = step["fingerprint"] = _digest(step)
            if (confirm or expected_fingerprint is not None) and token != expected_fingerprint:
                raise ValueError("Campaign expected_fingerprint no longer matches the preview.")
            if sales:
                entry["campaign_history"].append(_campaign_reconciliation_sale(step))
            entry["exposure_review_history"] = [*reviews, step]
            _validate_mixed_history(entry)
            if confirm:
                positions[orderbook_id] = entry
                self._save_locked()
            return deepcopy({"fingerprint": token, "recorded": confirm, "position_strategy": entry,
                             "verified_proof": proof, "remaining_sale_allowance_antal": float(remaining)})

    def reconcile_mixed_position(
        self, *, tenant_session_id: str, account_id: str, orderbook_id: str,
        candidate: dict[str, Any], verified_proof: dict[str, Any], confirm: bool = False,
        expected_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """Record attributable inventory and current exposure only; do not settle sale obligations."""
        return self._record_mixed_review(
            tenant_session_id, account_id, orderbook_id, candidate, verified_proof, confirm, expected_fingerprint,
            completion=False,
        )

    def complete_mixed_protection(
        self, *, tenant_session_id: str, account_id: str, orderbook_id: str,
        candidate: dict[str, Any], verified_proof: dict[str, Any], confirm: bool = False,
        expected_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """Record independently verified existing broker coverage; never create or change a row."""
        return self._record_mixed_review(
            tenant_session_id, account_id, orderbook_id, candidate, verified_proof, confirm, expected_fingerprint,
            completion=True,
        )

    def _record_mixed_review(
        self, tenant_session_id, account_id, orderbook_id, candidate, verified_proof, confirm,
        expected_fingerprint, *, completion: bool,
    ) -> dict[str, Any]:
        scope = _archive_scope(tenant_session_id, account_id, orderbook_id)
        if type(confirm) is not bool:
            raise ValueError("Mixed reconciliation confirm must be a boolean.")
        with self._transaction(write=confirm):
            positions = self._account_positions_locked(account_id)
            prior = positions.get(orderbook_id)
            if prior is None:
                raise ValueError("Mixed reconciliation requires an existing reviewed plan.")
            matched_after_sale = False
            if completion:
                review_status = _verify_mixed_completion(prior, scope, candidate, verified_proof)
            else:
                ids, matched_after_sale = _verified_mixed_exposure(prior, scope, candidate, verified_proof)
                _, allocated = self._allocated_sources_locked()
                if allocated.intersection(ids):
                    raise ValueError("Mixed reconciliation source is already allocated.")
            if matched_after_sale:
                decision = candidate["pending_protection"]
                candidate = {**candidate, "pending_protection": None, "protection_classification": "CALIBRATED_STOP_PROFIT_LADDER",
                             "protection_target_antal": decision["target_sell_antal"], "retained_core_antal": decision["retained_core_antal"],
                             "source_snapshot_at": decision["decision_at"]}
            entry = self._entry_from_candidate(
                candidate, tenant_session_id=tenant_session_id, source=prior["source"],
                existing=prior, verified_mixed=True,
            )
            # Bind every prior field via the proof digest, without nesting duplicate
            # copies of the old history. A step's full preimage includes its prefix.
            history = prior.get("mixed_reconciliation_history", [])
            entry["campaign_status"] = "CURRENT" if entry["campaign"] is not None else "BASELINE_UNSET"
            step = {
                "prior_plan": {k: v for k, v in prior.items() if k != "mixed_reconciliation_history"},
                "verified_proof": deepcopy(verified_proof),
                "reviewed_plan": {k: v for k, v in entry.items()
                                  if k not in ("updated_at", "mixed_reconciliation_history", "campaign_inventory_verified_at")},
            }
            if completion:
                step["transition_kind"] = "PROTECTION_COMPLETED"
                step["pending_review_status_at_completion"] = review_status
            elif matched_after_sale:
                step["transition_kind"] = "PROTECTION_COMPLETED"
                step["post_sale_decision"] = deepcopy(decision)
            elif history and prior.get("pending_protection") and prior["active_sell_count"] and any(r["side"] == "SELL" for r in verified_proof["fills"]):
                step["transition_kind"] = "PENDING_SUPERSEDED"
            token = step["fingerprint"] = _digest(step)
            if (confirm or expected_fingerprint is not None) and token != expected_fingerprint:
                raise ValueError("Mixed reconciliation expected_fingerprint does not match the reviewed proof.")
            entry["mixed_reconciliation_history"] = [*history, step]
            if confirm:
                positions[orderbook_id] = entry
                self._save_locked()
            return deepcopy({
                "fingerprint": token, "recorded": confirm, "prior_plan": prior,
                "position_strategy": entry, "verified_proof": step["verified_proof"],
                "pending_sell_gap_antal": _normalized_number(
                    entry["pending_protection"]["target_sell_antal"] - entry["active_sell_volume"]
                ) if not (completion or matched_after_sale) else 0.0,
                "trade_authority": False,
            })

    def _entry_from_candidate(
        self,
        candidate: dict[str, Any],
        *,
        tenant_session_id: str | None,
        source: str,
        existing: dict[str, Any] | None,
        verified_mixed: bool = False,
    ) -> dict[str, Any]:
        live_state = candidate.get("live_state")
        if not isinstance(live_state, dict):
            raise ValueError("Every registry candidate requires a live_state.")
        live_fingerprint = position_strategy_live_fingerprint(live_state)
        fingerprint = live_fingerprint
        missing_identity = [
            field
            for field in ("account_id", "orderbook_id")
            if not fingerprint.get(field)
        ]
        if missing_identity:
            raise ValueError(
                "Cannot register position strategy without "
                + ", ".join(missing_identity)
                + "."
            )

        existing_campaign = _validated_existing_campaign(
            existing.get("campaign") if isinstance(existing, dict) else None
        )
        requested_campaign = candidate.get("campaign")
        if requested_campaign is not None and requested_campaign != existing_campaign:
            raise ValueError("Position review cannot create or change immutable campaign constants.")
        prior_history = (
            existing.get("campaign_history", []) if isinstance(existing, dict) else []
        )
        if not isinstance(prior_history, list) or any(
            not isinstance(row, dict) for row in prior_history
        ):
            raise ValueError("Existing campaign_history must be an array of objects.")
        campaign_history = deepcopy(prior_history)
        requested_transition = candidate.get("campaign_transition")
        mixed_history = existing.get("mixed_reconciliation_history", []) if existing else []
        if "mixed_reconciliation_history" in candidate:
            raise ValueError("Mixed reconciliation history cannot be supplied or replaced by a review.")
        if mixed_history and str(tenant_session_id or "") != existing.get("tenant_session_id"):
            raise ValueError("Mixed reconciliation history cannot transfer tenants.")
        proof = candidate.get("verified_exposure_review")
        reviews = existing.get("exposure_review_history", []) if existing else []
        if existing_campaign and (proof is not None or requested_transition is not None):
            ids = set(_sale_source_ids(requested_transition)) if isinstance(requested_transition, dict) else set()
            if isinstance(proof, dict):
                ids.update(r.get("transaction_id") for r in proof.get("fills", []) if isinstance(r, dict))
                ids.update(proof.get("excluded_pre_review_ids", []))
            for previous in _campaign_proofs(existing):
                _reject_cash_execution_overlap(ids, previous)
        if proof is not None:
            if (not existing or not (existing_campaign or prior_history or mixed_history)
                or (requested_transition is not None and existing_campaign is None)
                or candidate.get("preserve_audit_exception_fingerprint") or candidate.get("audit_exception")):
                raise ValueError("Exposure review cannot change campaign, exception or transition semantics.")
            if requested_transition and (mixed_history and mixed_history[-1].get("transition_kind") != "PROTECTION_COMPLETED"
                                         or not _aware_timestamp(existing_campaign.get("baseline_at"))):
                raise ValueError("Mixed campaign sale requires a completed protection review and approved dated baseline.")
            step = _verified_exposure_step(existing, live_state, proof, tenant_session_id, requested_transition, candidate)
            reviews = [*reviews, step]
        if requested_transition is not None and proof is None and (mixed_history or
                existing_campaign and existing_campaign.get("baseline_at") and live_fingerprint["active_sell_count"]):
            raise ValueError("Mixed campaign sale requires a verified native post-baseline exposure review.")
        if mixed_history and not verified_mixed and existing.get("pending_protection") is not None:
            old = existing["pending_protection"]
            new = candidate.get("pending_protection")
            if (not isinstance(new, dict) or any(new.get(k) != old[k]
                                                for k in ("target_sell_antal", "retained_core_antal"))):
                raise ValueError("Mixed pending target and core cannot change or clear without verified reconciliation.")
        if (
            requested_transition is None
            and not verified_mixed
            and proof is None
            and isinstance(existing, dict)
            and not candidate.get("preserve_audit_exception_fingerprint")
        ):
            previous_fingerprint = position_strategy_live_fingerprint(existing)
            if (
                previous_fingerprint["holding"] > live_fingerprint["holding"]
                and previous_fingerprint["active_sell_volume"]
                > live_fingerprint["active_sell_volume"]
            ):
                raise ValueError(
                    "Post-fill holding and SELL exposure reduction requires "
                    "an explicit verified campaign_transition."
                )
        if (
            requested_transition is None
            and isinstance(existing, dict)
            and proof is None
            and not verified_mixed
            and (existing_campaign is not None or prior_history or mixed_history)
            and position_strategy_live_fingerprint(existing) != live_fingerprint
        ):
            raise ValueError(
                "Campaign exposure drift requires an explicit verified transition."
            )
        if requested_transition is not None:
            if candidate.get("preserve_audit_exception_fingerprint"):
                raise ValueError("campaign_transition cannot preserve a holding-only exception.")
            if candidate.get("audit_exception") is not None:
                raise ValueError("campaign_transition cannot acknowledge SELL/stop drift as an exception.")
            if _normalized_token(candidate.get("protection_classification")) != "REPAIR_REQUIRED":
                raise ValueError("campaign_transition must remain REPAIR_REQUIRED until independently reviewed.")
            campaign_history.append(
                _validated_campaign_transition(
                    requested_transition,
                    verified_source=proof if proof is not None and "source_transactions" in requested_transition else candidate.get("verified_sell_source"),
                    existing=existing,
                    live_fingerprint=live_fingerprint,
                    tenant_session_id=tenant_session_id,
                    campaign=existing_campaign,
                )
            )

        requested_exception = _normalize_audit_exception(
            candidate.get("audit_exception")
        )
        audit_exception = requested_exception
        if bool(candidate.get("preserve_audit_exception_fingerprint", False)):
            if not isinstance(existing, dict):
                raise ValueError(
                    "preserve_audit_exception_fingerprint requires an existing "
                    "reviewed registry entry."
                )
            existing_exception_payload = existing.get("audit_exception")
            existing_exception = _normalize_audit_exception(
                existing_exception_payload
            )
            if existing_exception is None:
                raise ValueError(
                    "preserve_audit_exception_fingerprint requires an existing "
                    "holding-only audit_exception."
                )
            if (
                not isinstance(existing_exception_payload, dict)
                or existing_exception_payload.get("rebaseline_authorized")
                is not False
                or set(existing_exception.get("allowed_mismatches", [])) != {"holding"}
            ):
                raise ValueError(
                    "The existing audit_exception must explicitly allow holding "
                    "drift only and set rebaseline_authorized=false."
                )
            recorded_fingerprint = position_strategy_live_fingerprint(existing)
            drift_fields = [
                field
                for field in _LIVE_STATE_FIELDS
                if recorded_fingerprint.get(field) != live_fingerprint.get(field)
            ]
            if drift_fields != ["holding"]:
                rendered = ", ".join(drift_fields) if drift_fields else "none"
                raise ValueError(
                    "preserve_audit_exception_fingerprint requires exact "
                    "holding-only live drift; found: " + rendered + "."
                )
            if (
                requested_exception is not None
                and requested_exception != existing_exception
            ):
                raise ValueError(
                    "preserve_audit_exception_fingerprint cannot change the "
                    "existing audit_exception."
                )
            fingerprint = recorded_fingerprint
            audit_exception = existing_exception

        plan: dict[str, Any] = {}
        for field in _REQUIRED_PLAN_TEXT_FIELDS:
            value = str(candidate.get(field) or "").strip()
            if not value:
                raise ValueError(f"{field} is required.")
            plan[field] = value
        for field in _OPTIONAL_PLAN_TEXT_FIELDS:
            value = str(candidate.get(field) or "").strip()
            plan[field] = value or None
        no_stop_status, normalized_no_stop, _ = (
            _no_stop_exception_evidence_evaluation(
                candidate.get("no_stop_exception_evidence")
            )
            if candidate.get("no_stop_exception_evidence") is not None
            else ("NOT_APPLICABLE", None, [])
        )
        if candidate.get("no_stop_exception_evidence") is not None and (
            no_stop_status != "CURRENT"
        ):
            _, _, issues = _no_stop_exception_evidence_evaluation(
                candidate.get("no_stop_exception_evidence")
            )
            raise ValueError(
                "Invalid no_stop_exception_evidence: " + "; ".join(issues) + "."
            )
        plan["no_stop_exception_evidence"] = (
            normalized_no_stop
            if no_stop_status != "NOT_APPLICABLE"
            else None
        )
        non_stop_status, normalized_non_stop, _ = (
            _non_stop_eligible_evidence_evaluation(
                candidate.get("non_stop_eligible_evidence")
            )
            if candidate.get("non_stop_eligible_evidence") is not None
            else ("NOT_APPLICABLE", None, [])
        )
        if candidate.get("non_stop_eligible_evidence") is not None and (
            non_stop_status != "CURRENT"
        ):
            _, _, issues = _non_stop_eligible_evidence_evaluation(
                candidate.get("non_stop_eligible_evidence")
            )
            raise ValueError(
                "Invalid non_stop_eligible_evidence: " + "; ".join(issues) + "."
            )
        plan["non_stop_eligible_evidence"] = (
            normalized_non_stop
            if non_stop_status != "NOT_APPLICABLE"
            else None
        )
        target = candidate.get("protection_target_antal")
        retained = candidate.get("retained_core_antal")
        plan["protection_target_antal"] = (
            _normalized_number(target)
            if not isinstance(target, bool) and scalar_number(target) is not None
            else None
        )
        plan["retained_core_antal"] = (
            _normalized_number(retained)
            if not isinstance(retained, bool) and scalar_number(retained) is not None
            else None
        )
        pending = candidate.get("pending_protection")
        if pending is not None:
            review, issues = _pending_review(pending, live_state)
            if review != "CURRENT":
                raise ValueError("Invalid pending_protection: " + "; ".join(issues))
            if (not isinstance(tenant_session_id, str) or not tenant_session_id.strip()
                or tenant_session_id != tenant_session_id.strip()
                or (existing and existing.get("tenant_session_id") != tenant_session_id)):
                raise ValueError("pending_protection needs exact tenant scope.")
            if audit_exception or candidate.get("preserve_audit_exception_fingerprint"):
                raise ValueError("pending_protection cannot acknowledge live drift.")
            if existing and not requested_transition and not verified_mixed and proof is None and position_strategy_live_fingerprint(existing) != live_fingerprint:
                raise ValueError("pending_protection requires a current reviewed live fingerprint.")
            if existing_campaign:
                floor = _quantity(existing_campaign["frozen_core_floor_antal"], "frozen core floor")
                consumed = _campaign_consumed(existing_campaign, campaign_history)
                allowance = _quantity(existing_campaign["cumulative_sale_allowance_antal"], "sale allowance")
                if Decimal(str(pending["retained_core_antal"])) < floor or consumed + Decimal(str(pending["target_sell_antal"])) > allowance:
                    raise ValueError("pending_protection exceeds campaign sale allowance or breaches frozen core floor.")
            plan["pending_protection"] = {**pending, "evidence_source_ids": _normalized_source_ids(pending["evidence_source_ids"])}
        priority = plan["priority"].upper()
        if priority not in {"A", "B", "C", "D", "E"}:
            raise ValueError("priority must be one of A, B, C, D, or E.")
        plan["priority"] = priority
        plan["protection_classification"] = _normalized_token(
            plan["protection_classification"]
        )
        protection_status, protection_issues = _position_protection_evaluation(
            plan,
            live_fingerprint,
        )
        if protection_status in {
            POSITION_PROTECTION_MISSING,
            POSITION_PROTECTION_INVALID,
            POSITION_PROTECTION_CONTRADICTION,
        }:
            raise ValueError(
                "Invalid protection plan: " + "; ".join(protection_issues) + "."
            )

        now = _utc_timestamp()
        checkpoint = existing.get("campaign_inventory_verified_at") if existing_campaign else None
        legacy_bound = None
        if existing_campaign:
            if verified_mixed or proof is not None or requested_transition is not None:
                checkpoint = candidate.get("_native_transactions_observed_at")
            elif not checkpoint and existing_campaign.get("baseline_at"):
                # Preserve the already known upper bound before writing unrelated
                # text. It is not a native capture clock, nor permission to skip rows.
                legacy_bound = _legacy_singular_bound(existing)
        return {
            **fingerprint,
            **plan,
            "campaign": existing_campaign,
            **({"campaign_inventory_verified_at": checkpoint} if checkpoint else {}),
            **({"legacy_singular_recorded_by": legacy_bound.isoformat()} if legacy_bound else {}),
            "campaign_status": (
                "CURRENT"
                if existing_campaign is not None
                else "BASELINE_UNSET" if campaign_history or mixed_history else "NOT_TRACKED"
            ),
            "campaign_history": campaign_history,
            **({"mixed_reconciliation_history": mixed_history} if mixed_history else {}),
            **({"exposure_review_history": reviews} if reviews else {}),
            "broker_instrument": _row_stock(live_state),
            "proposed_correction": (
                str(candidate.get("proposed_correction")).strip()
                if candidate.get("proposed_correction") is not None
                else None
            ),
            "audit_exception": audit_exception,
            "source_snapshot_at": (
                str(candidate.get("source_snapshot_at") or "").strip() or None
            ),
            "tenant_session_id": str(tenant_session_id or "").strip() or None,
            "source": str(source or "UNKNOWN").strip().upper(),
            "recorded_at": (
                existing.get("recorded_at")
                if isinstance(existing, dict) and existing.get("recorded_at")
                else now
            ),
            "updated_at": now,
        }

    def _allocated_sources_locked(self) -> tuple[set[str], set[str]]:
        used_transitions: set[str] = set()
        used_sources: set[str] = set()

        def reserve_history(entry: dict[str, Any]) -> None:
            for step in entry.get("exposure_review_history", []):
                used_sources.update(row["transaction_id"] for row in step["proof"]["fills"])
            for step in entry.get("mixed_reconciliation_history", []):
                used_sources.update(row["transaction_id"] for row in step["verified_proof"]["fills"])
            for transition in entry.get("campaign_history") or []:
                if not isinstance(transition, dict):
                    raise ValueError("Existing campaign_history is invalid.")
                if transition.get("transition_id"):
                    used_transitions.add(str(transition["transition_id"]))
                used_sources.update(_sale_source_ids(transition))

        for account in self._data["accounts"].values():
            for entry in account["positions"].values():
                reserve_history(entry)
            for history in account.get("archives", {}).values():
                for archive in history:
                    reserve_history(archive["prior_plan"])
                    used_sources.update(s["transaction_id"] for s in archive["verified_sell_sources"])
        return used_transitions, used_sources

    def _prepare_many_locked(
        self,
        rows: Iterable[dict[str, Any]],
        *,
        tenant_session_id: str | None,
        source: str,
    ) -> list[tuple[str, str, dict[str, Any]]]:
        self._ensure_writable()
        prepared: list[tuple[str, str, dict[str, Any]]] = []
        seen: set[tuple[str, str]] = set()
        used_transition_ids, used_source_ids = self._allocated_sources_locked()
        for candidate in rows:
            live_state = candidate.get("live_state")
            if not isinstance(live_state, dict):
                raise ValueError("Every registry candidate requires a live_state.")
            fingerprint = position_strategy_live_fingerprint(live_state)
            key = (fingerprint["account_id"], fingerprint["orderbook_id"])
            if key in seen:
                raise ValueError(
                    "Duplicate registry candidate for account "
                    f"{key[0]} orderbook {key[1]}."
                )
            seen.add(key)
            requested_transition = candidate.get("campaign_transition")
            if isinstance(requested_transition, dict):
                transition_id = str(requested_transition.get("transition_id") or "").strip()
                source_ids = _sale_source_ids(requested_transition)
                if transition_id in used_transition_ids or not used_source_ids.isdisjoint(source_ids):
                    raise ValueError("campaign_transition ID or source is already allocated.")
                used_transition_ids.add(transition_id)
                used_source_ids.update(source_ids)
            review = candidate.get("verified_exposure_review")
            if isinstance(review, dict) and requested_transition is None:
                for fill in review.get("fills", []):
                    source_id = fill.get("transaction_id") if isinstance(fill, dict) else None
                    if not source_id or source_id in used_source_ids:
                        raise ValueError("Exposure review source is missing or already allocated.")
                    used_source_ids.add(source_id)
            current = self._account_positions_locked(key[0]).get(key[1])
            entry = self._entry_from_candidate(
                candidate,
                tenant_session_id=tenant_session_id,
                source=source,
                existing=current,
            )
            if review is not None:
                _validate_mixed_history(entry)
            prepared.append((key[0], key[1], entry))
        return prepared

    def preview_many_existing(
        self,
        candidates: Iterable[dict[str, Any]],
        *,
        tenant_session_id: str | None,
        source: str,
    ) -> list[dict[str, Any]]:
        """Validate a reviewed batch without changing the registry file."""

        rows = list(candidates)
        with self._transaction(write=False):
            prepared = self._prepare_many_locked(
                rows,
                tenant_session_id=tenant_session_id,
                source=source,
            )
            return [deepcopy(entry) for _, _, entry in prepared]

    def register_many_existing(
        self,
        candidates: Iterable[dict[str, Any]],
        *,
        tenant_session_id: str | None,
        source: str,
    ) -> list[dict[str, Any]]:
        """Validate every reviewed plan, then persist in one atomic write."""

        rows = list(candidates)
        with self._transaction(write=bool(rows)):
            prepared = self._prepare_many_locked(
                rows,
                tenant_session_id=tenant_session_id,
                source=source,
            )

            for account_id, orderbook_id, entry in prepared:
                self._account_positions_locked(account_id, create=True)[
                    orderbook_id
                ] = entry
            if prepared:
                self._save_locked()
            return [deepcopy(entry) for _, _, entry in prepared]

    def enrich(self, live_state: dict[str, Any], *, as_of: datetime | None = None) -> dict[str, Any]:
        enriched = dict(live_state)
        fingerprint = position_strategy_live_fingerprint(live_state)
        entry = self.lookup(
            fingerprint["account_id"],
            fingerprint["orderbook_id"],
        )
        if self.load_error:
            enriched.update(
                {
                    "position_strategy_status": POSITION_STRATEGY_REGISTRY_UNAVAILABLE,
                    "position_strategy_mismatches": [],
                    "position_strategy": None,
                    "position_protection_status": POSITION_PROTECTION_REGISTRY_UNAVAILABLE,
                    "position_protection_issues": [],
                }
            )
            return enriched

        if entry is None:
            enriched.update(
                {
                    "position_strategy_status": POSITION_STRATEGY_MISSING,
                    "position_strategy_mismatches": [],
                    "position_strategy": None,
                    "position_protection_status": POSITION_PROTECTION_MISSING,
                    "position_protection_issues": ["position_strategy"],
                }
            )
            return enriched

        mismatches = [
            field
            for field in _LIVE_STATE_FIELDS
            if entry.get(field) != fingerprint.get(field)
        ]
        history = entry.get("mixed_reconciliation_history")
        tip = _review_tip(entry)
        if tip and tip.get("current_orders"):
            expected = [(r["order_id"], r["native_row_sha256"]) for r in tip["current_orders"]]
            actual = live_state.get("open_order_rows", [])
            if (not isinstance(actual, list) or not all(isinstance(r, dict) for r in actual)
                or Counter((r.get("order_id"), r.get("native_row_sha256")) for r in actual) != Counter(expected)):
                mismatches.append("open_order_rows")
        elif (fingerprint["open_buy_count"] or fingerprint["open_sell_count"]) and any(
            step["proof"].get("current_orders") for step in entry.get("exposure_review_history", ())
        ):
            # A later aggregate-only review cannot silently replace an attestation.
            mismatches.append("open_order_rows")
        if tip and "current_buy_stops" in tip:
            for key, field in (("current_stops", "active_sell_rows"), ("current_buy_stops", "active_buy_rows")):
                expected = {r["stop_loss_id"]: r["native_row_sha256"] for r in tip[key]}
                actual = live_state.get(field, [])
                if (not isinstance(actual, list) or len(actual) != len(expected)
                    or not all(isinstance(r, dict) for r in actual)
                    or {r.get("stop_loss_id"): r.get("native_row_sha256") for r in actual} != expected):
                    mismatches.append(field)
        elif campaign_tracks_stop_rows(entry):
            # A legacy aggregate-only refresh superseded a two-sided receipt.
            # No current row attestation survives; totals alone cannot certify it.
            mismatches.extend(("active_sell_rows", "active_buy_rows"))
        elif history:
            verified = _reviewed_sell_rows(entry)
            actual = live_state.get("active_sell_rows", [] if not verified else None)
            if (not isinstance(actual, list) or len(actual) != len(verified)
                or not all(isinstance(r, dict) and isinstance(r.get("stop_loss_id"), str)
                           and type(r.get("antal")) in (int, float) for r in actual)
                or {r["stop_loss_id"]: r["antal"] for r in actual}
                != {r["stop_loss_id"]: r["antal"] for r in verified}):
                mismatches.append("active_sell_rows")
            elif history[-1].get("transition_kind") == "PROTECTION_COMPLETED":
                expected = {r["stop_loss_id"]: stoploss_strategy_fingerprint(r["reviewed_stop_record"])
                            for r in verified}
                if any(r.get("broker_fingerprint") != expected[r["stop_loss_id"]] for r in actual):
                    mismatches.append("active_sell_rows")
        protection_status, protection_issues = _position_protection_evaluation(
            entry, live_state, now=as_of,
        )
        enriched.update(
            {
                "position_strategy_status": (
                    POSITION_STRATEGY_RECORDED
                    if not mismatches
                    else POSITION_STRATEGY_STALE_MISMATCH
                ),
                "position_strategy_mismatches": mismatches,
                "position_protection_status": protection_status,
                "position_protection_issues": protection_issues,
                "position_strategy": {
                    field: entry.get(field)
                    for field in (
                        *_PLAN_TEXT_FIELDS,
                        *_TYPED_PLAN_FIELDS,
                        "campaign",
                        "campaign_status",
                        "proposed_correction",
                        "audit_exception",
                        "source",
                        "source_snapshot_at",
                        "recorded_at",
                        "updated_at",
                    )
                },
                "campaign_history_count": len(entry.get("campaign_history") or []),
                "mixed_reconciliation_count": len(entry.get("mixed_reconciliation_history", [])),
                **({"original_pending_review_fingerprint": history[0]["fingerprint"]}
                   if history and len(history) > 1 and history[0]["reviewed_plan"].get("pending_protection") else {}),
                "latest_campaign_transition": deepcopy(
                    (entry.get("campaign_history") or [None])[-1]
                ),
                "recorded_live_state": {
                    field: entry.get(field) for field in _LIVE_STATE_FIELDS
                },
            }
        )
        compliance = enriched["campaign_compliance"] = _campaign_audit(entry, fingerprint)
        enriched["position_strategy"]["campaign_status"] = compliance["status"]
        exception = entry.get("audit_exception")
        mismatch_fields = set(mismatches)
        allowed_fields = (
            set(exception.get("allowed_mismatches", []))
            if isinstance(exception, dict)
            else set()
        )
        enriched["position_strategy_exception_status"] = (
            "ACKNOWLEDGED_INTENTIONAL_DRIFT"
            if exception and mismatch_fields and mismatch_fields.issubset(allowed_fields)
            else None
        )
        return enriched

    def reconcile_account(
        self,
        account_id: str,
        positions: Iterable[dict[str, Any]],
        stoplosses: Iterable[dict[str, Any]],
        open_orders: Iterable[dict[str, Any]],
        *,
        prune_stale: bool = False,
        orderbook_ids: Iterable[str] | None = None,
        as_of: datetime | None = None,
    ) -> dict[str, Any]:
        """Reconcile live exposure without altering plans in an instrument scope."""
        as_of = as_of or datetime.now(timezone.utc)
        if as_of.utcoffset() is None:
            raise ValueError("An aware review timestamp is required.")

        scope = _validated_orderbook_scope(orderbook_ids)
        if scope is not None and prune_stale:
            raise ValueError("Scoped position audits cannot prune registry plans.")
        account_token = str(account_id or "").strip()
        if scope is not None:
            positions = (
                row for row in positions if _row_orderbook_id(row) in scope
            )
            stoplosses = (
                row for row in stoplosses if _row_orderbook_id(row) in scope
            )
            open_orders = (
                row for row in open_orders if _row_orderbook_id(row) in scope
            )
        # Capture row identity/terms only when a reviewed checkpoint binds them.
        with self._lock:
            self._refresh_locked()
            stop_fingerprint_books = frozenset(
                book for book, plan in self._account_positions_locked(account_token).items()
                if (scope is None or book in scope) and (
                    "current_buy_stops" in (_review_tip(plan) or {})
                    or plan.get("mixed_reconciliation_history")
                    and plan["mixed_reconciliation_history"][-1].get("transition_kind") == "PROTECTION_COMPLETED")
            )
        states = build_position_strategy_live_states(
            account_token,
            positions,
            stoplosses,
            open_orders,
            stop_fingerprint_books=stop_fingerprint_books,
        )
        enriched = [self.enrich(state, as_of=as_of) for state in states]
        for row in enriched:
            row["broker_sell_protection"] = _broker_sell_protection_evaluation(row, now=as_of)
        missing = [
            row
            for row in enriched
            if row.get("position_strategy_status") == POSITION_STRATEGY_MISSING
        ]
        mismatches = [
            row
            for row in enriched
            if row.get("position_strategy_status")
            == POSITION_STRATEGY_STALE_MISMATCH
        ]
        unavailable = [
            row
            for row in enriched
            if row.get("position_strategy_status")
            == POSITION_STRATEGY_REGISTRY_UNAVAILABLE
        ]
        recorded = [
            row
            for row in enriched
            if row.get("position_strategy_status") == POSITION_STRATEGY_RECORDED
        ]
        live_ids = {row["orderbook_id"] for row in states}
        with self._lock:
            self._refresh_locked()
            planned = self._account_positions_locked(account_token).copy()
            planned_ids = set(planned)
        if scope is not None:
            planned_ids.intersection_update(scope)
        registry_health = self.health()
        registry_available = registry_health["available"]
        not_found_ids = (
            sorted(scope - live_ids - planned_ids)
            if scope is not None and registry_available
            else []
        )
        stale_ids = sorted(planned_ids - live_ids)
        pruned_ids: list[str] = []
        if prune_stale and stale_ids:
            with self._transaction(write=True):
                account_positions = self._account_positions_locked(account_token)
                for orderbook_id in stale_ids:
                    entry = account_positions.get(orderbook_id)
                    if entry is None or entry != planned[orderbook_id]:
                        continue
                    if (entry.get("campaign") is not None or entry.get("campaign_history")
                        or entry.get("mixed_reconciliation_history")
                        or entry.get("pending_protection") is not None
                        or orderbook_id in self._data["accounts"][account_token].get("archives", {})):
                        continue
                    del account_positions[orderbook_id]
                    pruned_ids.append(orderbook_id)
                if pruned_ids:
                    self._save_locked()
                stale_ids = sorted(set(stale_ids) - set(pruned_ids))
            registry_health = self.health()

        holding_drift = [
            row
            for row in mismatches
            if "holding" in row.get("position_strategy_mismatches", [])
        ]
        stop_drift = [
            row
            for row in mismatches
            if _STOP_EXPOSURE_FIELDS.intersection(
                row.get("position_strategy_mismatches", [])
            )
            or {"active_sell_rows", "active_buy_rows"}.intersection(row.get("position_strategy_mismatches", []))
        ]
        open_order_drift = [
            row
            for row in mismatches
            if _OPEN_ORDER_DRIFT_FIELDS.intersection(
                row.get("position_strategy_mismatches", [])
            )
        ]
        acknowledged_mismatches = [
            row
            for row in mismatches
            if row.get("position_strategy_exception_status")
            == "ACKNOWLEDGED_INTENTIONAL_DRIFT"
        ]
        unresolved_mismatches = [
            row for row in mismatches if row not in acknowledged_mismatches
        ]
        protection_missing = [
            row
            for row in enriched
            if row.get("position_protection_status") == POSITION_PROTECTION_MISSING
        ]
        protection_invalid = [
            row
            for row in enriched
            if row.get("position_protection_status") == POSITION_PROTECTION_INVALID
        ]
        protection_contradictions = [
            row
            for row in enriched
            if row.get("position_protection_status")
            == POSITION_PROTECTION_CONTRADICTION
        ]
        protection_repairs = [
            row
            for row in enriched
            if row.get("position_protection_status")
            == POSITION_PROTECTION_REPAIR_REQUIRED
        ]
        protection_unavailable = [
            row
            for row in enriched
            if row.get("position_protection_status")
            == POSITION_PROTECTION_REGISTRY_UNAVAILABLE
        ]
        active_sell_positions = [
            row
            for row in enriched
            if int(row.get("active_sell_count") or 0) > 0
            or float(row.get("active_sell_volume") or 0.0) > 0
        ]
        campaign_not_tracked_active_sell = [
            row
            for row in active_sell_positions
            if (row.get("position_strategy") or {}).get("campaign_status")
            == "NOT_TRACKED"
        ]
        campaign_baseline_unset = [
            row
            for row in enriched
            if (row.get("campaign_history_count", 0) > 0
                or row.get("mixed_reconciliation_count", 0) > 0
                or row.get("active_sell_count", 0) or row.get("open_sell_count", 0)
                or any((row.get("position_strategy") or {}).get(key) is not None
                       for key in ("campaign", "protection_target_antal", "pending_protection")))
            and row.get("campaign_compliance", {}).get("baseline_status") != "RECORDED"
        ]
        campaign_violations = [
            row["orderbook_id"] for row in enriched
            if row.get("campaign_compliance", {}).get("status") in {"LIMIT_BREACH", "UNVERIFIED"}
        ]
        unobserved_campaigns = [book for book in stale_ids if planned[book].get("campaign") is not None]
        campaign_review_complete = bool(
            registry_available
            and not (campaign_baseline_unset or campaign_violations or unobserved_campaigns or not_found_ids)
        )
        protection_classification_complete = registry_available and not (
            protection_missing
            or protection_invalid
            or protection_contradictions
            or protection_repairs
            or protection_unavailable
        )
        material_stop_eligible = [
            row
            for row in enriched
            if row["broker_sell_protection"]["material_stop_eligible"]
        ]
        broker_sell_present = [
            row
            for row in material_stop_eligible
            if row["broker_sell_protection"]["broker_sell_present"]
        ]
        broker_sell_fully_protected = [
            row
            for row in material_stop_eligible
            if row["broker_sell_protection"]["broker_sell_fully_protected"]
        ]
        zero_sell_material = [
            row
            for row in material_stop_eligible
            if row["broker_sell_protection"][
                "broker_protection_review_required"
            ]
        ]
        no_stop_evidence_incomplete = [
            row
            for row in zero_sell_material
            if row["broker_sell_protection"].get(
                "no_stop_exception_evidence_complete"
            )
            is False
        ]
        non_stop_evidence_incomplete = [
            row
            for row in enriched
            if _normalized_token(
                (row.get("position_strategy") or {}).get(
                    "protection_classification"
                )
            )
            == "NON_STOP_ELIGIBLE"
            and row["broker_sell_protection"].get(
                "non_stop_eligible_evidence_complete"
            )
            is not True
        ]
        target_population = [
            row for row in enriched
            if (row["broker_sell_protection"]["material_stop_eligible"]
                or row["broker_sell_protection"]["protection_target_antal"] is not None
                or (row.get("position_strategy") or {}).get("pending_protection") is not None)
        ]
        strategy_target_mismatches = [
            row for row in target_population
            if not row["broker_sell_protection"]["strategy_target_coverage_complete"]
        ]
        target_states = Counter(
            row["broker_sell_protection"]["target_coverage_state"] for row in material_stop_eligible
        )
        active_sell_row_count = sum(
            int(row.get("active_sell_count") or 0) for row in enriched
        )
        position_coverage_percent = (
            round(
                100.0
                * len(broker_sell_present)
                / len(material_stop_eligible),
                4,
            )
            if material_stop_eligible
            else None
        )
        broker_sell_presence_complete = (
            registry_available and not zero_sell_material
        )
        broker_sell_protection_complete = (
            registry_available
            and len(broker_sell_fully_protected) == len(material_stop_eligible)
        )
        strategy_target_coverage_complete = (
            registry_available and not strategy_target_mismatches
        )
        if not registry_available:
            broker_coverage_status = "REGISTRY_UNAVAILABLE"
        elif not material_stop_eligible:
            broker_coverage_status = "NOT_APPLICABLE"
        elif zero_sell_material:
            broker_coverage_status = "BROKER_SELL_PROTECTION_ABSENT"
        elif broker_sell_protection_complete:
            broker_coverage_status = "BROKER_SELL_PROTECTION_PRESENT"
        else:
            broker_coverage_status = "BROKER_SELL_PROTECTION_PARTIAL"
        broker_review_status = (
            "PROTECTION_REVIEW_REQUIRED"
            if not registry_available
            or zero_sell_material
            or strategy_target_mismatches
            else "CURRENT"
        )
        protection_complete = bool(
            protection_classification_complete
            and broker_sell_presence_complete
            and strategy_target_coverage_complete
        )
        strict_fingerprint_complete = not (
            missing
            or mismatches
            or unavailable
            or stale_ids
            or not_found_ids
            or not registry_available
        )
        protection_classification_governance_complete = bool(
            protection_classification_complete
            and not missing
            and not unavailable
            and not stale_ids
            and not not_found_ids
            and not unresolved_mismatches
        )
        governance_complete = bool(
            protection_classification_governance_complete
            and broker_sell_presence_complete
            and strategy_target_coverage_complete
            and campaign_review_complete
        )
        complete = bool(
            strict_fingerprint_complete
            and protection_complete
            and campaign_review_complete
        )
        return {
            "account_id": account_token,
            "audit_scope": "INSTRUMENT" if scope is not None else "ACCOUNT",
            "requested_orderbook_ids": sorted(scope) if scope is not None else None,
            "scoped_complete": complete,
            "account_complete": complete if scope is None else None,
            "not_found_count": len(not_found_ids),
            "not_found_orderbook_ids": not_found_ids,
            "complete": complete,
            "review_required": not complete,
            "strict_fingerprint_complete": strict_fingerprint_complete,
            "governance_complete": governance_complete,
            "governance_review_eligible": governance_complete and scope is None,
            "scoped_governance_complete": governance_complete,
            "account_governance_complete": (
                governance_complete if scope is None else None
            ),
            "protection_classification_complete": (
                protection_classification_complete
            ),
            "protection_classification_governance_complete": (
                protection_classification_governance_complete
            ),
            "broker_sell_protected": broker_sell_presence_complete,
            "broker_sell_presence_complete": broker_sell_presence_complete,
            "broker_sell_protection_complete": (
                broker_sell_protection_complete
            ),
            "strategy_target_coverage_complete": (
                strategy_target_coverage_complete
            ),
            "campaign_baseline_unset_count": len(campaign_baseline_unset),
            "campaign_baseline_unset_orderbook_ids": [
                row["orderbook_id"] for row in campaign_baseline_unset
            ],
            "campaign_not_tracked_active_sell_count": len(
                campaign_not_tracked_active_sell
            ),
            "campaign_not_tracked_active_sell_orderbook_ids": [
                row["orderbook_id"] for row in campaign_not_tracked_active_sell
            ],
            "campaign_review_complete": campaign_review_complete,
            "campaign_compliance_issue_count": len(campaign_violations),
            "campaign_compliance_issue_orderbook_ids": campaign_violations,
            "unobserved_campaign_orderbook_ids": unobserved_campaigns,
            "broker_protection_review_required": bool(zero_sell_material),
            "protection_review_required": not protection_complete,
            "protection_complete": protection_complete,
            "broker_sell_protection": {
                "assessment_status": (
                    "ASSESSED" if registry_available else "REGISTRY_UNAVAILABLE"
                ),
                "coverage_status": broker_coverage_status,
                "review_status": broker_review_status,
                "eligible_position_count": len(material_stop_eligible),
                "covered_position_count": len(broker_sell_present),
                "material_stop_eligible_position_count": len(
                    material_stop_eligible
                ),
                "positions_with_active_sell_count": len(
                    broker_sell_present
                ),
                "fully_protected_position_count": len(
                    broker_sell_fully_protected
                ),
                "target_coverage_state_counts": dict(target_states),
                "strategy_target_matched_position_count": target_states["MATCHED"],
                "strategy_target_mismatch_position_count": (
                    len(material_stop_eligible) - target_states["MATCHED"] - target_states["NOT_APPLICABLE"]
                ),
                "active_sell_position_count": len(active_sell_positions),
                "active_sell_row_count": active_sell_row_count,
                "active_sell_positions": [
                    {
                        "account_id": row.get("account_id"),
                        "orderbook_id": row.get("orderbook_id"),
                        "stock": row.get("stock"),
                        "held_antal": row.get("holding"),
                        "active_sell_row_count": row.get(
                            "active_sell_count"
                        ),
                        "active_sell_antal": row.get("active_sell_volume"),
                        "protection_target_antal": row[
                            "broker_sell_protection"
                        ]["protection_target_antal"],
                        "retained_core_antal": row["broker_sell_protection"][
                            "retained_core_antal"
                        ],
                        "campaign_status": (
                            row.get("position_strategy") or {}
                        ).get("campaign_status"),
                        "strategy_target_coverage_status": row[
                            "broker_sell_protection"
                        ]["strategy_target_coverage_status"],
                        "active_sell_rows": deepcopy(
                            row.get("active_sell_rows") or []
                        ),
                    }
                    for row in active_sell_positions
                ],
                "position_coverage_percent": position_coverage_percent,
                "zero_sell_material_positions": [
                    {
                        "orderbook_id": row.get("orderbook_id"),
                        "holding_antal": row["broker_sell_protection"][
                            "held_antal"
                        ],
                    }
                    for row in zero_sell_material
                ],
                "per_instrument": [
                    {
                        **{key: row["broker_sell_protection"][key] for key in (
                            "pending_protection", "pending_protection_review_status",
                            "pending_sell_gap_antal", "trade_authority",
                        ) if key in row["broker_sell_protection"]},
                        "orderbook_id": row.get("orderbook_id"),
                        "holding_antal": row["broker_sell_protection"][
                            "held_antal"
                        ],
                        "active_sell_row_count": row[
                            "broker_sell_protection"
                        ]["active_sell_row_count"],
                        "active_sell_antal": row[
                            "broker_sell_protection"
                        ]["active_sell_antal"],
                        "protected_antal": row[
                            "broker_sell_protection"
                        ]["protected_antal"],
                        "protection_target_antal": row[
                            "broker_sell_protection"
                        ]["protection_target_antal"],
                        "retained_core_antal": row["broker_sell_protection"][
                            "retained_core_antal"
                        ],
                        "strategy_target_coverage_status": row[
                            "broker_sell_protection"
                        ]["strategy_target_coverage_status"],
                        "no_stop_exception_evidence_status": row[
                            "broker_sell_protection"
                        ]["no_stop_exception_evidence_status"],
                        "no_stop_exception_decision_current": row[
                            "broker_sell_protection"
                        ]["no_stop_exception_decision_current"],
                        "no_stop_exception_protection_choice": row[
                            "broker_sell_protection"
                        ]["no_stop_exception_protection_choice"],
                        "no_stop_exception_protection_action_required": row[
                            "broker_sell_protection"
                        ]["no_stop_exception_protection_action_required"],
                        "no_stop_exception_evidence": deepcopy(
                            (row.get("position_strategy") or {}).get(
                                "no_stop_exception_evidence"
                            )
                        ),
                        "active_sell_rows": deepcopy(
                            row.get("active_sell_rows") or []
                        ),
                    }
                    for row in material_stop_eligible
                ],
                "material_positions": [
                    {
                        "account_id": row.get("account_id"),
                        "orderbook_id": row.get("orderbook_id"),
                        "stock": row.get("stock"),
                        "status": row["broker_sell_protection"]["status"],
                        "held_antal": row["broker_sell_protection"][
                            "held_antal"
                        ],
                        "active_sell_row_count": row[
                            "broker_sell_protection"
                        ]["active_sell_row_count"],
                        "active_sell_antal": row["broker_sell_protection"][
                            "active_sell_antal"
                        ],
                        "protected_antal": row["broker_sell_protection"][
                            "protected_antal"
                        ],
                        "unprotected_antal": row[
                            "broker_sell_protection"
                        ]["unprotected_antal"],
                        "protection_target_antal": row[
                            "broker_sell_protection"
                        ]["protection_target_antal"],
                        "retained_core_antal": row["broker_sell_protection"][
                            "retained_core_antal"
                        ],
                        "strategy_target_coverage_status": row[
                            "broker_sell_protection"
                        ]["strategy_target_coverage_status"],
                        "active_sell_rows": deepcopy(
                            row.get("active_sell_rows") or []
                        ),
                    }
                    for row in material_stop_eligible
                ],
                "verified_non_stop_eligible_position_count": sum(
                    row["broker_sell_protection"].get(
                        "non_stop_eligible_verified"
                    )
                    is True
                    for row in enriched
                ),
                "verified_non_stop_eligible_positions": [
                    {
                        "account_id": row.get("account_id"),
                        "orderbook_id": row.get("orderbook_id"),
                        "stock": row.get("stock"),
                        "holding_antal": row.get("holding"),
                        "non_stop_eligible_evidence_status": row[
                            "broker_sell_protection"
                        ]["non_stop_eligible_evidence_status"],
                        "non_stop_eligible_evidence": deepcopy(
                            (row.get("position_strategy") or {}).get(
                                "non_stop_eligible_evidence"
                            )
                        ),
                    }
                    for row in enriched
                    if row["broker_sell_protection"].get(
                        "non_stop_eligible_verified"
                    )
                    is True
                ],
                "coverage_semantics": (
                    "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY"
                ),
                "cross_instrument_antal_aggregated": False,
            },
            "zero_sell_material_position_count": len(zero_sell_material),
            "zero_sell_material_positions": [
                {
                    "account_id": row.get("account_id"),
                    "orderbook_id": row.get("orderbook_id"),
                    "stock": row.get("stock"),
                    "held_antal": row.get("holding"),
                    "active_sell_row_count": row.get("active_sell_count"),
                    "active_sell_antal": row.get("active_sell_volume"),
                    "protection_classification": (
                        (row.get("position_strategy") or {}).get(
                            "protection_classification"
                        )
                    ),
                    "position_protection_status": row.get(
                        "position_protection_status"
                    ),
                    "no_stop_exception_evidence_status": row[
                        "broker_sell_protection"
                    ]["no_stop_exception_evidence_status"],
                    "no_stop_exception_evidence_complete": row[
                        "broker_sell_protection"
                    ]["no_stop_exception_evidence_complete"],
                    "no_stop_exception_evidence_issues": row[
                        "broker_sell_protection"
                    ]["no_stop_exception_evidence_issues"],
                    "no_stop_exception_decision_current": row[
                        "broker_sell_protection"
                    ]["no_stop_exception_decision_current"],
                    "no_stop_exception_protection_choice": row[
                        "broker_sell_protection"
                    ]["no_stop_exception_protection_choice"],
                    "no_stop_exception_protection_action_required": row[
                        "broker_sell_protection"
                    ]["no_stop_exception_protection_action_required"],
                    "no_stop_exception_evidence": deepcopy(
                        (row.get("position_strategy") or {}).get(
                            "no_stop_exception_evidence"
                        )
                    ),
                }
                for row in zero_sell_material
            ],
            "no_stop_exception_evidence_incomplete_count": len(
                no_stop_evidence_incomplete
            ),
            "no_stop_exception_evidence_incomplete_orderbook_ids": [
                row["orderbook_id"] for row in no_stop_evidence_incomplete
            ],
            "non_stop_eligible_evidence_incomplete_count": len(
                non_stop_evidence_incomplete
            ),
            "non_stop_eligible_evidence_incomplete_orderbook_ids": [
                row["orderbook_id"] for row in non_stop_evidence_incomplete
            ],
            "strategy_target_coverage_state_counts": dict(Counter(
                row["broker_sell_protection"]["target_coverage_state"] for row in target_population
            )),
            "strategy_target_coverage_mismatch_count": len(
                strategy_target_mismatches
            ),
            "strategy_target_coverage_mismatch_orderbook_ids": [
                row["orderbook_id"] for row in strategy_target_mismatches
            ],
            "row_count": len(enriched),
            "planned_count": len(planned_ids) - len(pruned_ids),
            "recorded_count": len(recorded),
            "missing_count": len(missing),
            "mismatch_count": len(mismatches),
            "registry_unavailable_count": len(unavailable),
            "stale_plan_count": len(stale_ids),
            "holding_drift_count": len(holding_drift),
            "stop_exposure_drift_count": len(stop_drift),
            "open_order_drift_count": len(open_order_drift),
            "acknowledged_mismatch_count": len(acknowledged_mismatches),
            "unresolved_mismatch_count": len(unresolved_mismatches),
            "protection_missing_count": len(protection_missing),
            "protection_invalid_count": len(protection_invalid),
            "protection_contradiction_count": len(protection_contradictions),
            "protection_repair_required_count": len(protection_repairs),
            "protection_registry_unavailable_count": len(protection_unavailable),
            "acknowledged_mismatch_orderbook_ids": [
                row["orderbook_id"] for row in acknowledged_mismatches
            ],
            "unresolved_mismatch_orderbook_ids": [
                row["orderbook_id"] for row in unresolved_mismatches
            ],
            "protection_missing_orderbook_ids": [
                row["orderbook_id"] for row in protection_missing
            ],
            "protection_invalid_orderbook_ids": [
                row["orderbook_id"] for row in protection_invalid
            ],
            "protection_contradiction_orderbook_ids": [
                row["orderbook_id"] for row in protection_contradictions
            ],
            "protection_repair_required_orderbook_ids": [
                row["orderbook_id"] for row in protection_repairs
            ],
            "protection_registry_unavailable_orderbook_ids": [
                row["orderbook_id"] for row in protection_unavailable
            ],
            "missing_orderbook_ids": [row["orderbook_id"] for row in missing],
            "mismatched_orderbook_ids": [
                row["orderbook_id"] for row in mismatches
            ],
            "stale_plan_orderbook_ids": stale_ids,
            "pruned_count": len(pruned_ids),
            "pruned_orderbook_ids": pruned_ids,
            "positions": enriched,
            "registry": registry_health,
        }
