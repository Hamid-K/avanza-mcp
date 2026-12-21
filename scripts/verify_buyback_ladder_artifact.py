#!/usr/bin/env python3
"""Validate the local buyback-ladder presentation contract.

This is deliberately read-only. It checks that the rendered table cannot
silently promote broker inventory or stale templates into active ladders.
"""

from __future__ import annotations

import json
import argparse
import hashlib
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from scripts.governance_scope import (
        get_governance_scope,
        governance_expectation,
        pin_governance_scope,
        render_scope_text,
    )
except ModuleNotFoundError:  # Direct script execution resolves sibling modules.
    from governance_scope import (
        get_governance_scope,
        governance_expectation,
        pin_governance_scope,
        render_scope_text,
    )

pin_governance_scope()


ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = ROOT / "output" / "PORTFOLIO_BUYBACK_LADDER_LIVE_REFRESH_20260806.json"
TABLE_PATH = ROOT / "output" / "PORTFOLIO_BUYBACK_LADDER_TABLE_20260806.md"
DAILY_COVERAGE_PATH = ROOT / "output" / "PORTFOLIO_BUYBACK_DAILY_COVERAGE_20260806.md"
DAILY_COVERAGE_JSON_PATH = ROOT / "output" / "PORTFOLIO_BUYBACK_DAILY_COVERAGE_20260806.json"
CANDIDATE_OVERLAY_PATH = ROOT / "output" / "PORTFOLIO_BUYBACK_CANDIDATE_LIVE_OVERLAY_20260806_0311.json"
DYNAMIC_LIVE_GLOB = "PORTFOLIO_BUYBACK_LIVE_COVERAGE_[0-9]*.json"
SOLD_MARKER_REMEDIATION_GLOB = "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_[0-9]*.json"
SOLD_MARKER_FULL_PATH_GLOB = "PORTFOLIO_SOLD_MARKER_FULL_PATH_AUDIT_[0-9]*.json"
R17_MIGRATION_WORKLIST_GLOB = "PORTFOLIO_R17_MULTI_SALE_MIGRATION_WORKLIST_[0-9]*.json"
R17_OPEN_PATH_EVIDENCE_GLOB = "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_[0-9]*.json"
FULL_HISTORY_CANONICAL_GLOB = "PORTFOLIO_FULL_HISTORY_CANONICAL_[0-9]*.json"
FULL_DYNAMIC_GOVERNANCE_MIRROR_GLOB = (
    "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_[0-9]*.json"
)
OFFICIAL_CLOSE_REACHABILITY_GLOB = (
    "PORTFOLIO_R*_OFFICIAL_CLOSE_REACHABILITY_[0-9]*.json"
)
CURRENT_RAW_BOUNDARY_GLOB = "PORTFOLIO_R*_FULL_RAW_BOUNDARY_*.json"

FIVE_ROLE_PUBLICATION_ARTIFACT = "FULL_GOVERNANCE_ATOMIC_PUBLICATION"
FIVE_ROLE_PUBLICATION_SCHEMA_VERSION = 2
FIVE_ROLE_SPECS = {
    "canonical": ("PORTFOLIO_FULL_HISTORY_CANONICAL", 3),
    "remediation": ("PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE", 6),
    "dynamic": ("PORTFOLIO_BUYBACK_LIVE_COVERAGE", 10),
    "path": ("PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE", 2),
    "mirror": ("PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR", 3),
}
FIVE_ROLE_BINDING_FIELDS = (
    "generation_id",
    "normalized_graph_sha256",
    "pinned_input_set_sha256",
    "lifecycle_event_set_sha256",
    "native_mcp_generation_id",
    "native_mcp_declared_source_set_sha256",
    "native_mcp_consumer_binding_set_sha256",
    "native_mcp_account_bindings_sha256",
    "role_projection_set_sha256",
)
INDEPENDENT_TARGET_BUILD_CLASS = "INDEPENDENT_TARGET_BUILD_ACTIVE_BUY"
_TRANSITION_RECEIPTS = governance_expectation("source_transition_receipts")
FIVE_ROLE_REPLACEMENT_RECEIPT_ARTIFACT = _TRANSITION_RECEIPTS["replacement_artifact"]
FIVE_ROLE_DURABLE_FILL_RECEIPT_ARTIFACT = _TRANSITION_RECEIPTS["durable_fill_artifact"]
BUY_SOURCE_RECOVERY_CLASSIFICATIONS = frozenset(
    {
        "FIFO_RECOVERY_ALLOCATED",
        "QUALIFYING_FILLED_RECOVERY",
        "QUALIFYING_FILLED_RECOVERY_EXACT_DRY_RENDER",
        "QUALIFYING_FILLED_RECOVERY_EXACT_NATIVE",
        "REVIEWED_ECONOMIC_FILLED_RECOVERY",
    }
)
BUY_SOURCE_NON_RECOVERY_CLASSIFICATIONS = frozenset(
    {
        "CORE_OR_SURPLUS_NON_RECOVERY",
        "PRE_SALE_CORE_OR_CORPORATE_ACTION_INVENTORY",
        "PRE_SALE_OR_CORPORATE_ACTION_CORE_INVENTORY",
        "SURPLUS_CORE_NON_RECOVERY",
    }
)
BUY_SOURCE_UNATTRIBUTED_CLASSIFICATIONS = frozenset(
    {
        "DURABLE_UNATTRIBUTED_BUY",
        "UNATTRIBUTED_BUY_FILL",
    }
)
BUY_SOURCE_MIXED_CLASSIFICATIONS = frozenset(
    {"MIXED_RECOVERY_AND_NON_RECOVERY"}
)
FIVE_ROLE_FAIL_CLOSED_PATH_STATES = {
    "PATH_EVIDENCE_INCOMPLETE",
    "REPAIR_REQUIRED_MISSED_PATH",
}
FIVE_ROLE_PATH_EVIDENCE_SURFACES = frozenset(
    {
        "RAW_TRANSACTION_CHRONOLOGY",
        "ACTIVE_ORDER_STOP_EVIDENCE",
        "NATIVE_CHART_EVIDENCE",
        "EXCHANGE_CALENDAR",
        "ADJUSTMENT_CORPORATE_ACTION_BASIS",
        "PATH_BOUNDARY",
        "SESSION_COVERAGE",
        "PRICE_PATH",
        "FIRST_8PCT_REVIEW_ALARM",
        "RECORDED_STAGE_SERVICE",
    }
)
FIVE_ROLE_FAIL_CLOSED_PATH_CREDIT_FIELDS = (
    "planning_credit_quantity_exact",
    "accounting_credit_quantity_exact",
    "executed_recovery_credit_quantity_exact",
    "economic_restoration_credit_quantity_exact",
)
FIVE_ROLE_FAIL_CLOSED_ATTEMPT_OUTCOMES = frozenset(
    {"FAILED", "INCOMPLETE", "UNAVAILABLE"}
)
FIVE_ROLE_NATIVE_SCOPES = {
    (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")),
    (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")),
}
FIVE_ROLE_NATIVE_MAX_AGE = timedelta(hours=1)
FIVE_ROLE_NATIVE_SEMANTIC_ROLES = (
    "ACCOUNT_INVENTORY",
    "INITIAL_CAPABILITY_STATE",
    "LIVE_PORTFOLIO_SNAPSHOT",
    "POSITION_STRATEGY_AUDIT",
    "STOPLOSS_STRATEGY_AUDIT",
    "ONGOING_ORDER_STATE",
    "RAW_OPEN_ORDER_STATE",
    "RAW_FAILED_ORDER_VERIFICATION",
    "RECENT_FILL_PROTECTION",
    "TRANSACTION_CHRONOLOGY",
    "PROTECTION_GAP_AUDIT",
    "RECOVERY_REACHABILITY",
    "FINAL_AUTHORIZATION_READBACK",
)
FIVE_ROLE_NATIVE_TOOL_SEMANTICS = {
    "avanza_accounts": "ACCOUNT_INVENTORY",
    "avanza_live_snapshot": "LIVE_PORTFOLIO_SNAPSHOT",
    "avanza_position_strategy_audit": "POSITION_STRATEGY_AUDIT",
    "avanza_stoploss_strategy_audit": "STOPLOSS_STRATEGY_AUDIT",
    "avanza_ongoing_orders": "ONGOING_ORDER_STATE",
    "avanza_open_orders_raw": "RAW_OPEN_ORDER_STATE",
    "avanza_verify_no_raw_failed_orders": "RAW_FAILED_ORDER_VERIFICATION",
    "avanza_recent_fills_needing_protection": "RECENT_FILL_PROTECTION",
    "avanza_transactions": "TRANSACTION_CHRONOLOGY",
    "avanza_protection_gaps": "PROTECTION_GAP_AUDIT",
    "avanza_recovery_reachability": "RECOVERY_REACHABILITY",
    "avanza_status": "FINAL_AUTHORIZATION_READBACK",
}
FIVE_ROLE_PROJECTION_COMMON_FIELDS = (
    "effective_lineages",
    "immutable_sale_lots",
    "active_recovery_sources",
    "independent_target_build_sources",
    "active_recovery_allocations",
    "current_terminal_closures",
    "terminal_withdrawal_events",
    "immutable_terminal_withdrawal_history",
)

DYNAMIC_BUYBACK_STATES = {
    "LADDER_ACTIVE",
    "LADDER_DORMANT",
    "LEDGER_ONLY",
    "LADDER_GAP",
    "REPAIR_REQUIRED",
    "NAMED_EXCEPTION",
}
DYNAMIC_LOW_EXPOSURE_STATES = {
    "BUILD_REVIEW",
    "INTENTIONAL_MARKER_OR_CORE_HOLD",
    "EXIT_OR_NO_REENTRY_REVIEW",
    "NAMED_EXCEPTION",
    "NON_STOP_ELIGIBLE",
    "REPAIR_REQUIRED",
}
DYNAMIC_NON_STOP_ELIGIBLE_PROTECTION_CLASSES = {
    "NON_STOP_ELIGIBLE",
    "NON_STOP_ELIGIBLE_FUND",
    "NON_STOP_ELIGIBLE_FULL_EXIT",
}
BROKER_SELL_ASSESSMENT_STATUSES = {"ASSESSED", "NOT_ASSESSED"}
BROKER_SELL_COVERAGE_STATUSES = {
    "BROKER_SELL_PROTECTION_PRESENT",
    "BROKER_SELL_PROTECTION_PARTIAL",
    "BROKER_SELL_PROTECTION_ABSENT",
    "NOT_APPLICABLE",
    "NOT_ASSESSED",
}
BROKER_SELL_REVIEW_STATUSES = {
    "CURRENT",
    "PROTECTION_REVIEW_REQUIRED",
    "NOT_ASSESSED",
}
STRATEGY_TARGET_MISMATCH_STATUSES = {
    "UNDERCOVERED", "OVERCOVERED", "MISSING", "ROW_MISMATCH",
    "INVALID", "OVERCOMMITTED", "REVIEW_REQUIRED",
}
STRATEGY_TARGET_COVERAGE_STATUSES = STRATEGY_TARGET_MISMATCH_STATUSES | {"MATCHED", "NOT_APPLICABLE"}
NO_STOP_EVIDENCE_STATUSES = {
    "CURRENT",
    "MISSING",
    "INVALID",
    "EXPIRED",
    "NOT_APPLICABLE",
}
NO_STOP_PROTECTION_CHOICES = {
    "TACTICAL_PROFIT_SLICE",
    "WIDER_CALIBRATED_CORE_ROW",
    "DELIBERATELY_UNPROTECTED_CORE",
}
NO_STOP_EVIDENCE_FIELDS = {
    "decision_at",
    "evidence_as_of",
    "next_review_at",
    "valid_until",
    "gap_risk_statement",
    "evidence_source_ids",
    "protection_choice",
}
NON_STOP_ELIGIBLE_EVIDENCE_FIELDS = {
    "evidence_as_of",
    "valid_until",
    "capability_statement",
    "evidence_source_ids",
}
EXPECTED_DYNAMIC_SCOPES = {
    (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")),
    (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")),
}
NO_REENTRY_MAX_VALIDITY = timedelta(days=14)
SMALL_HOLD_MAX_REGULAR_SESSIONS = 5
SMALL_HOLD_CALENDAR_BASIS = "CONSERVATIVE_WEEKDAY_CEILING"
SMALL_HOLD_REVALIDATION_STATUSES = {"CURRENT", "EXPIRED", "MISSING", "INVALID"}
STOCKHOLM = ZoneInfo("Europe/Stockholm")
PATH_CONTEXT_FIELD = "instrument_specific_path_context"
PATH_RECONCILIATION_MARKER = " Complete authenticated path evidence records a maximum "


def _expected_path_reconciled_reason(context: dict[str, Any], *, named: bool) -> str:
    maximum = context.get("maximum_open_lot_drop_percent")
    maximum_text = (
        f"{float(maximum):.2f}%"
        if isinstance(maximum, (int, float)) and not isinstance(maximum, bool)
        else "an authenticated amount"
    )
    result = (
        f"{str(context.get('coverage_reason') or '').strip()}"
        f"{PATH_RECONCILIATION_MARKER}{maximum_text} drop below the applicable sold markers "
        "and an unserved 8% review-alarm crossing. A later rebound does not erase that crossing."
    )
    if named:
        result += " The named-instrument restrictions remain binding."
    return result


def _require(condition: bool, message: str, errors: list[str]) -> None:
    if not condition:
        errors.append(message)


def latest_dynamic_coverage_path() -> Path | None:
    """Return the latest dated live-universe artifact without a fixed row count."""

    paths = sorted((ROOT / "output").glob(DYNAMIC_LIVE_GLOB))
    return paths[-1] if paths else None


def latest_sold_marker_remediation_path() -> Path | None:
    """Return the newest complete-path sold-marker remediation overlay."""

    paths = sorted((ROOT / "output").glob(SOLD_MARKER_REMEDIATION_GLOB))
    return paths[-1] if paths else None


def latest_sold_marker_full_path_path() -> Path | None:
    """Return the newest account-scoped sold-marker full-path universe."""

    paths = sorted((ROOT / "output").glob(SOLD_MARKER_FULL_PATH_GLOB))
    return paths[-1] if paths else None


def latest_r17_migration_worklist_path() -> Path | None:
    """Return the newest raw-chronology R17 migration worklist."""

    paths = sorted((ROOT / "output").glob(R17_MIGRATION_WORKLIST_GLOB))
    return paths[-1] if paths else None


def latest_r17_open_path_evidence_path() -> Path | None:
    """Return the newest exact open-sale complete-path evidence artifact."""

    paths = sorted((ROOT / "output").glob(R17_OPEN_PATH_EVIDENCE_GLOB))
    return paths[-1] if paths else None


def _latest_output_path(pattern: str) -> Path | None:
    paths = sorted((ROOT / "output").glob(pattern))
    return paths[-1] if paths else None


def latest_full_history_canonical_path() -> Path | None:
    return _latest_output_path(FULL_HISTORY_CANONICAL_GLOB)


def latest_full_dynamic_governance_mirror_path(
    canonical_payload_sha256: str,
) -> Path | None:
    """Return the newest mirror bound to the selected canonical payload."""

    expected_sha256 = str(canonical_payload_sha256 or "").strip().lower()
    if not expected_sha256:
        return None
    paths = sorted(
        (ROOT / "output").glob(FULL_DYNAMIC_GOVERNANCE_MIRROR_GLOB),
        reverse=True,
    )
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        canonical_contract = payload.get("canonical_contract")
        if not isinstance(canonical_contract, dict):
            continue
        observed_sha256 = str(
            canonical_contract.get("payload_sha256") or ""
        ).strip().lower()
        if observed_sha256 == expected_sha256:
            return path
    return None


def latest_official_close_reachability_path() -> Path | None:
    return _latest_output_path(OFFICIAL_CLOSE_REACHABILITY_GLOB)


def latest_current_raw_boundary_path() -> Path | None:
    return _latest_output_path(CURRENT_RAW_BOUNDARY_GLOB)


def _canonical_json_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8") + b"\n"
    return hashlib.sha256(encoded).hexdigest()


def _exact_decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _is_sha256(value: Any) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _aware_datetime(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _exact_nonnegative(value: Any) -> Decimal | None:
    parsed = _exact_decimal(value)
    if parsed is None or not parsed.is_finite() or parsed < 0:
        return None
    return parsed


def _canonical_trade_date(value: Any) -> str:
    text = str(value or "")
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return ""
    return text if len(text) == 10 and parsed.isoformat() == text else ""


def _quantity_from_fields(row: dict[str, Any], *fields: str) -> Decimal | None:
    for field in fields:
        if field in row:
            return _exact_nonnegative(row.get(field))
    return None


def _source_id(row: dict[str, Any]) -> str:
    for field in (
        "active_recovery_source_id",
        "buy_transaction_id",
        "buy_source_id",
        "source_id",
        "source_buy_id",
    ):
        value = str(row.get(field) or "")
        if value:
            return value
    return ""


def _buy_source_semantic_classifications_cover_quantities(
    source: dict[str, Any],
    *,
    allocated: Decimal,
    non_recovery: Decimal,
    unattributed: Decimal,
) -> bool:
    raw_classifications = source.get("classifications")
    if (
        not isinstance(raw_classifications, list)
        or not raw_classifications
        or any(
            not isinstance(value, str) or not value
            for value in raw_classifications
        )
        or len(raw_classifications) != len(set(raw_classifications))
    ):
        return False
    classifications = set(raw_classifications)
    mixed = bool(classifications & BUY_SOURCE_MIXED_CLASSIFICATIONS)
    return (
        (
            allocated == 0
            or mixed
            or bool(classifications & BUY_SOURCE_RECOVERY_CLASSIFICATIONS)
        )
        and (
            non_recovery == 0
            or mixed
            or bool(classifications & BUY_SOURCE_NON_RECOVERY_CLASSIFICATIONS)
        )
        and (
            unattributed == 0
            or bool(classifications & BUY_SOURCE_UNATTRIBUTED_CLASSIFICATIONS)
        )
    )


def _five_role_release_preimage(receipt: dict[str, Any]) -> dict[str, Any] | None:
    roles = receipt.get("roles")
    sources = receipt.get("source_bindings")
    if not isinstance(roles, dict) or not isinstance(sources, list):
        return None
    role_raw_sha256 = {
        role: str(metadata.get("raw_sha256") or "")
        for role, metadata in sorted(roles.items())
        if isinstance(metadata, dict)
    }
    source_raw_sha256: dict[str, str] = {}
    for source in sources:
        if not isinstance(source, dict):
            return None
        key = f"{source.get('role')}:{source.get('path')}"
        if key in source_raw_sha256:
            return None
        source_raw_sha256[key] = str(source.get("raw_sha256") or "")
    return {
        "schema_version": FIVE_ROLE_PUBLICATION_SCHEMA_VERSION,
        "role_raw_sha256": role_raw_sha256,
        "source_raw_sha256": dict(sorted(source_raw_sha256.items())),
        "publication_evidence_sha256": str(
            receipt.get("publication_evidence_sha256") or ""
        ),
    }


def _normalized_graph_surface(
    pinned: dict[str, Any], canonical: dict[str, Any]
) -> dict[str, Any] | None:
    graph = pinned.get("normalized_graph")
    if not isinstance(graph, dict):
        graph = canonical.get("normalized_governance_graph")
    if not isinstance(graph, dict):
        return None
    return graph


def _graph_rows(graph: dict[str, Any], field: str) -> list[dict[str, Any]]:
    preimage = graph.get("normalized_graph_preimage")
    value = preimage.get(field) if isinstance(preimage, dict) else None
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _bound_json_path(path_value: Any) -> Path:
    path = Path(str(path_value or ""))
    return path if path.is_absolute() else ROOT / path


def _load_bound_json(binding: dict[str, Any]) -> tuple[dict[str, Any] | None, Path | None, str | None]:
    """Load one pinned input and recheck both byte and canonical payload hashes."""

    path = _bound_json_path(binding.get("path"))
    try:
        raw = path.read_bytes()
        payload = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return None, path, None
    if not isinstance(payload, dict):
        return None, path, hashlib.sha256(raw).hexdigest()
    return payload, path, hashlib.sha256(raw).hexdigest()


def _native_timestamp(value: Any, evaluation: datetime | None) -> datetime | None:
    """Parse native evidence timestamps, treating legacy naive values as local capture time."""

    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        if evaluation is None or evaluation.tzinfo is None:
            return None
        parsed = parsed.replace(tzinfo=evaluation.tzinfo)
    return parsed


def _native_semantic_role(row: dict[str, Any]) -> str:
    tool = str(row.get("tool") or "")
    if tool == "avanza_capabilities":
        purpose = str(row.get("purpose") or "")
        if purpose == "final_live_authorization_readback":
            return "FINAL_AUTHORIZATION_READBACK"
        return "INITIAL_CAPABILITY_STATE" if not purpose else ""
    return FIVE_ROLE_NATIVE_TOOL_SEMANTICS.get(tool, "")


def _native_result_surface(result: Any) -> Any:
    if (
        isinstance(result, dict)
        and result.get("ok") is True
        and "result" in result
    ):
        return result.get("result")
    return result


def _native_bundle_paper_mode_consistent(payload: dict[str, Any]) -> bool:
    """Observe paper mode without treating it as read-only publication authority."""

    safety = payload.get("safety_state")
    root = payload.get("live_authorization_state")
    base = safety if isinstance(safety, dict) else root
    if not isinstance(base, dict) or type(base.get("paper_trading_enabled")) is not bool:
        return False
    mode = base["paper_trading_enabled"]
    surfaces = [payload, root, safety]
    roles = set()
    rows = payload.get("sources", payload.get("calls", []))
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict):
            return False
        role = _native_semantic_role(row)
        if role not in {"INITIAL_CAPABILITY_STATE", "FINAL_AUTHORIZATION_READBACK", "LIVE_PORTFOLIO_SNAPSHOT"}:
            continue
        roles.add(role)
        result = row.get("result")
        if result is None:
            result = row.get("structured_result")
        surface = _native_result_surface(result)
        if role == "LIVE_PORTFOLIO_SNAPSHOT":
            surfaces.append(surface)
            surface = surface.get("capabilities") if isinstance(surface, dict) else None
        if not isinstance(surface, dict) or type(surface.get("paper_trading_enabled")) is not bool:
            return False
        surfaces.append(surface)
    if roles != {"INITIAL_CAPABILITY_STATE", "FINAL_AUTHORIZATION_READBACK", "LIVE_PORTFOLIO_SNAPSHOT"}:
        return False
    for surface in surfaces:
        if not isinstance(surface, dict):
            continue
        nested = surface.get("live_authorization")
        for candidate in (surface, nested):
            if isinstance(candidate, dict) and "paper_trading_enabled" in candidate:
                value = candidate["paper_trading_enabled"]
                if type(value) is not bool or value is not mode:
                    return False
    return True


def _native_authorization_off(surface: Any, account_id: str) -> bool:
    if not isinstance(surface, dict):
        return False
    authorization = surface.get("live_authorization")
    return (
        isinstance(authorization, dict)
        and str(
            surface.get("selected_account_id")
            or authorization.get("selected_account_id")
            or authorization.get("active_account_id")
            or account_id
        )
        == account_id
        and authorization.get("authorization_state") == "NONE"
        and type(authorization.get("authorized_account_count")) is int
        and authorization.get("authorized_account_count") == 0
        and authorization.get("authorized_accounts") == []
        and authorization.get("live_trading") is False
        and type(surface.get("paper_trading_enabled")) is bool
        and surface.get("live_trading_allowed_for_this_session") is False
        and surface.get("live_trading_allowed_for_account") is False
        and all(surface.get(field) is False for field in ("can_place_live_orders", "can_cancel_live_orders") if field in surface)
    )


def _native_semantic_result_valid(
    semantic_role: str, result: Any, account_id: str
) -> bool:
    """Require each semantic role to bind evidence that proves its stated surface."""

    surface = _native_result_surface(result)
    if semantic_role == "ACCOUNT_INVENTORY":
        return isinstance(surface, list) and any(
            isinstance(row, dict)
            and str(row.get("ID") or row.get("account_id") or "") == account_id
            for row in surface
        )
    if not isinstance(surface, dict):
        return False
    observed_account = str(
        surface.get("account_id")
        or surface.get("selected_account_id")
        or account_id
    )
    if observed_account != account_id:
        return False
    if semantic_role in {"INITIAL_CAPABILITY_STATE", "FINAL_AUTHORIZATION_READBACK"}:
        return _native_authorization_off(surface, account_id)
    if semantic_role == "LIVE_PORTFOLIO_SNAPSHOT":
        portfolio = surface.get("portfolio")
        return (
            isinstance(portfolio, dict)
            and isinstance(portfolio.get("positions"), list)
            and isinstance(surface.get("realtime_quotes"), list)
            and isinstance(surface.get("open_orders"), dict)
            and isinstance(surface["open_orders"].get("orders"), list)
            and isinstance(surface.get("stoplosses"), dict)
            and isinstance(surface["stoplosses"].get("stoplosses"), list)
            and _native_authorization_off(surface.get("capabilities"), account_id)
            and surface.get("live_trading_allowed_for_this_session") is False
            and surface.get("live_trading_allowed_for_account") is False
        and all(surface.get(field) is False for field in ("can_place_live_orders", "can_cancel_live_orders") if field in surface)
        )
    if semantic_role == "POSITION_STRATEGY_AUDIT":
        return "position_strategy" in surface and "stoploss_strategy" in surface
    if semantic_role == "STOPLOSS_STRATEGY_AUDIT":
        return isinstance(surface.get("stoplosses"), list) or isinstance(
            surface.get("rows"), list
        )
    if semantic_role == "ONGOING_ORDER_STATE":
        return isinstance(surface.get("open_orders"), list) and isinstance(
            surface.get("stoplosses"), list
        )
    if semantic_role == "RAW_OPEN_ORDER_STATE":
        return isinstance(surface.get("orders"), list) and isinstance(
            surface.get("raw"), dict
        )
    if semantic_role == "RAW_FAILED_ORDER_VERIFICATION":
        return (
            isinstance(surface.get("failed_orders"), list)
            or isinstance(surface.get("rows"), list)
            or surface.get("failed_order_count") == 0
        )
    if semantic_role == "RECENT_FILL_PROTECTION":
        return isinstance(surface.get("items"), list) and isinstance(
            surface.get("review_items"), list
        )
    if semantic_role == "TRANSACTION_CHRONOLOGY":
        return isinstance(surface.get("transactions"), list) and isinstance(
            surface.get("raw_payload"), dict
        )
    if semantic_role == "PROTECTION_GAP_AUDIT":
        return isinstance(surface.get("gaps"), list) or isinstance(
            surface.get("rows"), list
        )
    if semantic_role == "RECOVERY_REACHABILITY":
        return isinstance(surface.get("rows"), list) or isinstance(
            surface.get("recovery_rows"), list
        )
    return False


def _validate_five_role_native_generation(
    graph: dict[str, Any], receipt: dict[str, Any]
) -> list[str]:
    """Validate the pinned native generation receipt and its immutable bundle."""

    errors: list[str] = []
    source_bindings = graph.get("source_bindings")
    if not isinstance(source_bindings, list):
        return ["five-role native source bindings are missing"]
    candidates: list[tuple[dict[str, Any], Path]] = []
    for binding in source_bindings:
        if not isinstance(binding, dict):
            continue
        payload, path, raw_sha256 = _load_bound_json(binding)
        if payload is None or path is None or raw_sha256 is None:
            continue
        if (
            isinstance(payload.get("source_bindings"), dict)
            and isinstance(payload.get("identity_bindings"), dict)
            and payload.get("bundle_path")
        ):
            _require(
                raw_sha256 == binding.get("raw_sha256")
                and _canonical_json_sha256(payload) == binding.get("payload_sha256"),
                f"five-role native generation receipt hash mismatch: {path}",
                errors,
            )
            candidates.append((payload, path))
    _require(
        len(candidates) == 1,
        "five-role publication must bind exactly one native MCP generation receipt",
        errors,
    )
    if len(candidates) != 1:
        return errors
    native_receipt, receipt_path = candidates[0]
    bundle_path_value = Path(str(native_receipt.get("bundle_path") or ""))
    if bundle_path_value.is_absolute():
        bundle_path = bundle_path_value
    else:
        root_candidate = ROOT / bundle_path_value
        bundle_path = (
            root_candidate
            if root_candidate.exists()
            else receipt_path.parent / bundle_path_value.name
        )
    try:
        bundle_raw = bundle_path.read_bytes()
        bundle = json.loads(bundle_raw)
    except (OSError, json.JSONDecodeError):
        return errors + ["five-role native MCP generation bundle cannot be read"]
    _require(
        isinstance(bundle, dict)
        and hashlib.sha256(bundle_raw).hexdigest()
        == native_receipt.get("bundle_file_sha256"),
        "five-role native MCP generation bundle raw hash mismatch",
        errors,
    )
    if not isinstance(bundle, dict):
        return errors

    generation_id = str(native_receipt.get("generation_id") or "")
    _require(
        bool(generation_id)
        and bundle.get("generation_id") == generation_id
        and graph.get("native_mcp_generation_id") == generation_id
        and receipt.get("native_mcp_generation_id") == generation_id,
        "five-role native MCP generation identity mismatch",
        errors,
    )
    bindings = native_receipt.get("source_bindings")
    results = bundle.get("source_results")
    identities = native_receipt.get("identity_bindings")
    _require(
        isinstance(bindings, dict)
        and isinstance(results, dict)
        and isinstance(identities, dict)
        and set(bindings) == set(results),
        "five-role native MCP receipt/bundle source bindings are incomplete",
        errors,
    )
    if not (
        isinstance(bindings, dict)
        and isinstance(results, dict)
        and isinstance(identities, dict)
    ):
        return errors
    declared_sources = identities.get("declared_source_set")
    declared_sha256 = identities.get("declared_source_set_sha256")
    consumer_sha256 = identities.get("consumer_binding_set_sha256")
    _require(
        isinstance(declared_sources, list)
        and declared_sources == sorted(set(map(str, declared_sources)))
        and set(declared_sources) == set(results)
        and declared_sha256 == _canonical_json_sha256(declared_sources)
        and declared_sha256 == graph.get("native_mcp_declared_source_set_sha256")
        and declared_sha256 == receipt.get("native_mcp_declared_source_set_sha256"),
        "five-role native MCP declared source-set digest mismatch",
        errors,
    )
    _require(
        consumer_sha256 == _canonical_json_sha256(bindings)
        and consumer_sha256 == graph.get("native_mcp_consumer_binding_set_sha256")
        and consumer_sha256 == receipt.get("native_mcp_consumer_binding_set_sha256"),
        "five-role native MCP consumer binding-set digest mismatch",
        errors,
    )
    evaluation = _aware_datetime(graph.get("evaluated_at"))
    started = _native_timestamp(native_receipt.get("evidence_started_at"), evaluation)
    completed = _native_timestamp(native_receipt.get("evidence_completed_at"), evaluation)
    _require(
        evaluation is not None
        and started is not None
        and completed is not None
        and started <= completed <= evaluation
        and evaluation - completed <= FIVE_ROLE_NATIVE_MAX_AGE
        and bundle.get("evidence_started_at") == native_receipt.get("evidence_started_at")
        and bundle.get("evidence_completed_at")
        == native_receipt.get("evidence_completed_at")
        and receipt.get("evaluated_at") == graph.get("evaluated_at"),
        "five-role native MCP generation is stale or chronologically invalid",
        errors,
    )
    bundle_scopes = {
        (str(row.get("tenant_session_id") or ""), str(row.get("account_id") or ""))
        for row in bundle.get("scope", [])
        if isinstance(row, dict)
    }
    _require(
        bundle_scopes == FIVE_ROLE_NATIVE_SCOPES,
        "five-role native MCP generation exact account scopes are incomplete",
        errors,
    )
    for source_id, binding in bindings.items():
        result = results.get(source_id)
        evidence_time = _native_timestamp(
            binding.get("evidence_timestamp") if isinstance(binding, dict) else None,
            evaluation,
        )
        _require(
            isinstance(binding, dict)
            and isinstance(result, dict)
            and binding.get("ok") is True
            and binding.get("payload_sha256") == _canonical_json_sha256(result)
            and evidence_time is not None
            and evaluation is not None
            and evidence_time <= evaluation
            and evaluation - evidence_time <= FIVE_ROLE_NATIVE_MAX_AGE,
            f"five-role native MCP generation source is invalid: {source_id}",
            errors,
        )
    assertions = native_receipt.get("assertions")
    _require(
        isinstance(assertions, dict),
        "five-role native MCP generation authorization assertions are missing",
        errors,
    )
    if isinstance(assertions, dict):
        for tenant, _ in FIVE_ROLE_NATIVE_SCOPES:
            _require(
                assertions.get(f"{tenant}_live_authorization_state") == "NONE"
                and assertions.get(f"{tenant}_authorized_accounts") == [],
                f"five-role native MCP generation authorization is not off: {tenant}",
                errors,
            )
    return errors


def _validate_five_role_native_account_bundles(
    graph: dict[str, Any], receipt: dict[str, Any]
) -> list[str]:
    """Validate the two exact thirteen-call native bundles used by the publisher."""

    errors: list[str] = []
    evaluation = _aware_datetime(graph.get("evaluated_at"))
    _require(
        evaluation is not None and receipt.get("evaluated_at") == graph.get("evaluated_at"),
        "five-role native evaluation time is invalid or differs from receipt",
        errors,
    )
    source_bindings = graph.get("source_bindings")
    if not isinstance(source_bindings, list):
        return errors + ["five-role native source bindings are missing"]

    observed: dict[
        tuple[str, str], tuple[dict[str, Any], dict[str, Any], Path, str]
    ] = {}
    for binding in source_bindings:
        if not isinstance(binding, dict):
            continue
        payload, path, raw_sha256 = _load_bound_json(binding)
        if payload is None or path is None or raw_sha256 is None:
            errors.append(f"five-role pinned native input cannot be read: {path}")
            continue
        _require(
            raw_sha256 == binding.get("raw_sha256")
            and _canonical_json_sha256(payload) == binding.get("payload_sha256"),
            f"five-role pinned native input hash mismatch: {path}",
            errors,
        )
        candidate_rows = payload.get("sources")
        if candidate_rows is None:
            candidate_rows = payload.get("calls")
        if not isinstance(candidate_rows, list) or not candidate_rows:
            continue
        scope = payload.get("scope")
        if not isinstance(scope, dict):
            continue
        identity = (
            str(scope.get("tenant_session_id") or ""),
            str(scope.get("account_id") or ""),
        )
        if identity not in FIVE_ROLE_NATIVE_SCOPES:
            continue
        _require(
            identity not in observed,
            f"five-role duplicate native MCP account bundle: {identity}",
            errors,
        )
        observed[identity] = (payload, binding, path, raw_sha256)

    _require(
        set(observed) == FIVE_ROLE_NATIVE_SCOPES,
        "five-role native MCP exact account bundles are incomplete",
        errors,
    )
    if set(observed) != FIVE_ROLE_NATIVE_SCOPES:
        return errors

    generation_ids: set[str] = set()
    computed_account_rows: list[dict[str, Any]] = []
    for identity in ((render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")), (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__"))):
        payload, binding, path, raw_sha256 = observed[identity]
        rows = payload.get("sources")
        if rows is None:
            rows = payload.get("calls")
        _require(
            isinstance(rows, list)
            and len(rows) == 13
            and all(isinstance(row, dict) for row in rows),
            f"five-role native MCP bundle must contain 13 source calls: {identity}",
            errors,
        )
        if not isinstance(rows, list):
            continue
        tools = [str(row.get("tool") or "") for row in rows if isinstance(row, dict)]
        semantic_roles = [
            _native_semantic_role(row) for row in rows if isinstance(row, dict)
        ]
        _require(
            len(tools) == 13
            and all(tools)
            and len(semantic_roles) == 13
            and len(set(semantic_roles)) == 13
            and set(semantic_roles) == set(FIVE_ROLE_NATIVE_SEMANTIC_ROLES),
            f"five-role native MCP semantic source set is incomplete: {identity}",
            errors,
        )
        generated_at = _native_timestamp(payload.get("generated_at"), evaluation)
        _require(
            evaluation is not None
            and generated_at is not None
            and generated_at <= evaluation
            and evaluation - generated_at <= FIVE_ROLE_NATIVE_MAX_AGE
            and generated_at.astimezone(STOCKHOLM).date()
            == evaluation.astimezone(STOCKHOLM).date(),
            f"five-role native MCP account bundle is stale: {identity}",
            errors,
        )
        generation_id = str(payload.get("generation_id") or "")
        generation_ids.add(generation_id)

        by_semantic_role: dict[str, dict[str, Any]] = {}
        semantic_bindings: list[dict[str, Any]] = []
        for source_index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            tool = str(row.get("tool") or "")
            semantic_role = _native_semantic_role(row)
            args = row.get("args")
            result = row.get("result")
            if result is None:
                result = row.get("structured_result")
            evidence_time = _native_timestamp(
                row.get("evidence_timestamp")
                or row.get("called_at")
                or row.get("captured_at"),
                evaluation,
            )
            result_sha256 = (
                _canonical_json_sha256(result) if isinstance(result, dict) else ""
            )
            account_arg = str(args.get("account_id") or "") if isinstance(args, dict) else ""
            _require(
                (row.get("ok") is True or row.get("is_error") is False)
                and isinstance(args, dict)
                and args.get("tenant_session_id") == identity[0]
                and (
                    account_arg == identity[1]
                    or (
                        semantic_role == "ACCOUNT_INVENTORY"
                        and account_arg == ""
                    )
                )
                and isinstance(result, dict)
                and _native_semantic_result_valid(
                    semantic_role, result, identity[1]
                )
                and row.get("transport_is_error") in (None, False)
                and row.get("parse_error") in (None, "")
                and (
                    row.get("payload_sha256") in (None, result_sha256)
                )
                and evidence_time is not None
                and evaluation is not None
                and evidence_time <= evaluation
                and evaluation - evidence_time <= FIVE_ROLE_NATIVE_MAX_AGE,
                f"five-role native MCP source call is invalid: {identity}/{semantic_role}",
                errors,
            )
            if semantic_role:
                by_semantic_role[semantic_role] = row
            semantic_binding = {
                "semantic_role": semantic_role,
                "tool": tool,
                "source_index": source_index,
                "args_sha256": _canonical_json_sha256(args)
                if isinstance(args, dict)
                else "",
                "payload_sha256": result_sha256,
            }
            semantic_bindings.append(semantic_binding)
        semantic_bindings.sort(key=lambda row: row["semantic_role"])

        snapshot_call = by_semantic_role.get("LIVE_PORTFOLIO_SNAPSHOT", {})
        snapshot_result = snapshot_call.get("result")
        if snapshot_result is None:
            snapshot_result = snapshot_call.get("structured_result")
        snapshot = _native_result_surface(snapshot_result)
        capabilities = snapshot.get("capabilities") if isinstance(snapshot, dict) else None
        live_authorization = (
            capabilities.get("live_authorization")
            if isinstance(capabilities, dict)
            else None
        )
        _require(
            isinstance(snapshot, dict)
            and str(snapshot.get("account_id") or "") == identity[1]
            and isinstance(snapshot.get("portfolio"), dict)
            and isinstance(snapshot["portfolio"].get("positions"), list)
            and isinstance(snapshot.get("realtime_quotes"), list)
            and isinstance(snapshot.get("open_orders"), dict)
            and isinstance(snapshot["open_orders"].get("orders"), list)
            and isinstance(snapshot.get("stoplosses"), dict)
            and isinstance(snapshot["stoplosses"].get("stoplosses"), list)
            and isinstance(live_authorization, dict)
            and live_authorization.get("authorization_state") == "NONE"
            and type(live_authorization.get("authorized_account_count")) is int
            and live_authorization.get("authorized_account_count") == 0
            and live_authorization.get("authorized_accounts") == []
            and live_authorization.get("live_trading") is False
            and snapshot.get("live_trading_allowed_for_this_session") is False
            and snapshot.get("live_trading_allowed_for_account") is False,
            f"five-role native MCP snapshot semantics or authorization are invalid: {identity}",
            errors,
        )
        safety = payload.get("safety_state")
        root_authorization_state = payload.get("live_authorization_state")
        root_authorization = (
            root_authorization_state.get("live_authorization")
            if isinstance(root_authorization_state, dict)
            and isinstance(root_authorization_state.get("live_authorization"), dict)
            else root_authorization_state
        )
        safety_off = (
            type(safety.get("paper_trading_enabled")) is bool
            and safety.get("can_place_live_orders") is False
            and safety.get("can_cancel_live_orders") is False
            if isinstance(safety, dict)
            else isinstance(root_authorization_state, dict)
            and type(root_authorization_state.get("paper_trading_enabled")) is bool
            and root_authorization_state.get("live_trading_allowed_for_this_session") is False
            and root_authorization_state.get("live_trading_allowed_for_account") is False
            and root_authorization_state.get("can_place_live_orders") is False
            and root_authorization_state.get("can_cancel_live_orders") is False
        )
        _require(
            isinstance(root_authorization, dict)
            and root_authorization.get("authorization_state") == "NONE"
            and type(root_authorization.get("authorized_account_count")) is int
            and root_authorization.get("authorized_account_count") == 0
            and root_authorization.get("authorized_accounts") == []
            and root_authorization.get("live_trading") is False
            and safety_off
            and _native_bundle_paper_mode_consistent(payload),
            f"five-role native MCP bundle authorization is not off: {identity}",
            errors,
        )

        transaction_call = by_semantic_role.get("TRANSACTION_CHRONOLOGY", {})
        transaction_result = transaction_call.get("result")
        if transaction_result is None:
            transaction_result = transaction_call.get("structured_result")
        transaction = _native_result_surface(transaction_result)
        transaction_args = transaction_call.get("args")
        raw_payload = transaction.get("raw_payload") if isinstance(transaction, dict) else None
        raw_scope = transaction.get("raw_scope") if isinstance(transaction, dict) else None
        transactions = transaction.get("transactions") if isinstance(transaction, dict) else None
        raw_transactions = raw_payload.get("transactions") if isinstance(raw_payload, dict) else None
        _require(
            isinstance(transaction, dict)
            and str(transaction.get("account_id") or "") == identity[1]
            and transaction.get("executed_only") is True
            and isinstance(transaction_args, dict)
            and transaction_args.get("include_raw") is True
            and transaction_args.get("executed_only") is True
            and transaction_args.get("max_elements") == 1000
            and transaction_args.get("types") == ["BUY", "SELL"]
            and transaction.get("max_elements") == 1000
            and transaction.get("truncation_risk") is False
            and isinstance(transactions, list)
            and isinstance(raw_transactions, list)
            and all(isinstance(row, dict) for row in raw_transactions)
            and transaction.get("returned_count") == len(transactions)
            and transaction.get("fetched_count") == len(raw_transactions)
            and isinstance(raw_scope, dict)
            and raw_scope.get("exact_account_scope") is True
            and str(raw_scope.get("account_id") or "") == identity[1]
            and raw_scope.get("foreign_rows_filtered") == 0
            and all(str(row.get("id") or "") for row in raw_transactions),
            f"five-role native MCP raw transaction boundary is incomplete: {identity}",
            errors,
        )

        _require(
            payload.get("source_count") == 13
            and payload.get("successful_source_count") == 13
            and payload.get("failed_sources") in ([], 0)
            and payload.get("source_failures") in (None, [], 0),
            f"five-role native MCP bundle source counts are invalid: {identity}",
            errors,
        )
        computed_account_rows.append(
            {
                "tenant_session_id": identity[0],
                "account_id": identity[1],
                "source_count": 13,
                "successful_source_count": 13,
                "authorization_off": True,
                "generated_at": generated_at.isoformat(timespec="seconds")
                if generated_at is not None
                else "",
                "binding_role": str(binding.get("role") or ""),
                "path": str(binding.get("path") or ""),
                "raw_sha256": raw_sha256,
                "payload_sha256": str(binding.get("payload_sha256") or ""),
                "semantic_source_roles": list(FIVE_ROLE_NATIVE_SEMANTIC_ROLES),
                "semantic_source_bindings": semantic_bindings,
                "semantic_source_binding_set_sha256": _canonical_json_sha256(
                    semantic_bindings
                ),
            }
        )

    _require(
        generation_ids == {str(graph.get("native_mcp_generation_id") or "")}
        and receipt.get("native_mcp_generation_id")
        == graph.get("native_mcp_generation_id"),
        "five-role native MCP bundle/publication generation mismatch",
        errors,
    )
    published_account_rows = receipt.get("native_mcp_account_bindings")
    _require(
        published_account_rows == computed_account_rows
        and receipt.get("native_mcp_account_bindings_sha256")
        == _canonical_json_sha256(computed_account_rows)
        and graph.get("native_mcp_account_bindings_sha256")
        == receipt.get("native_mcp_account_bindings_sha256"),
        "five-role native MCP account bundle receipt/hash parity mismatch",
        errors,
    )
    return errors


def _has_ambiguous_buy_execution(value: Any, orderbook_id: str, *, execution_context: bool = False,
         recent_fill_surface: bool = False) -> bool:
    """Any possible same-book BUY execution blocks absence-based retirement.

    Quantity equality is deliberately irrelevant. Distinct ACTIVE orders are
    not execution evidence; partial fills remain evidence after cancellation.
    """
    if isinstance(value, list):
        return any(_has_ambiguous_buy_execution(row, orderbook_id, execution_context=execution_context,
                       recent_fill_surface=recent_fill_surface) for row in value)
    if not isinstance(value, dict):
        return False
    books = [value[key] for key in ("orderbook_id", "orderBookId", "Order Book ID") if value.get(key) is not None]
    if isinstance(value.get("orderbook"), dict) and value["orderbook"].get("id") is not None:
        books.append(value["orderbook"]["id"])
    sides = {str(value[key]).upper() for key in ("side", "type", "Type", "buyOrSell") if value.get(key) is not None}
    statuses = {str(value[key]).upper() for key in ("status", "Status") if value.get(key) is not None}
    execution_status = bool(statuses & {"FILLED", "PARTIALLY_FILLED", "EXECUTED", "PARTIAL", "PENDING_SETTLEMENT"})
    quantity_fields = ("filled_volume", "filledVolume", "executed_volume", "executedVolume",
                       "filled_quantity", "filled_quantity_exact", "tradedVolume", "matchedVolume")
    partial_quantity = False
    for field in quantity_fields:
        if field not in value:
            continue
        raw = value[field]
        if isinstance(raw, dict): raw = raw.get("value")
        try:
            amount = Decimal(str(raw))
            partial_quantity = partial_quantity or not amount.is_finite() or amount != 0
        except (InvalidOperation, ValueError):
            partial_quantity = True
    execution_signal = (
        execution_context or partial_quantity
        or execution_status
        or any(value.get(field) is True for field in ("intraday", "executed", "is_filled", "partially_filled"))
    )
    candidate = sides != {"SELL"} and (bool(books) or execution_context or "BUY" in sides)
    possible_book = not books or orderbook_id in {str(book) for book in books}
    if candidate and possible_book and execution_signal and (
        value.get("cancelled") is not True or partial_quantity
        or execution_status
    ):
        return True
    for key, child in value.items():
        child_context = key in {"transactions", "fills", "executions", "deals"} or (
            recent_fill_surface and key == "items"
        )
        if _has_ambiguous_buy_execution(child, orderbook_id, execution_context=child_context,
                recent_fill_surface=recent_fill_surface):
            return True
    return False


def _validate_absent_source_retirements(graph: dict[str, Any]) -> list[str]:
    """Independently verify absent-source reservations without inferring executions."""
    errors: list[str] = []
    preimage = graph.get("normalized_graph_preimage", {})
    evidence = preimage.get("source_transition_evidence", {})
    events = evidence.get("absent_retirement_events", [])
    manifests = []
    bound = {}
    for binding in graph.get("source_bindings", []):
        payload, path, digest = _load_bound_json(binding)
        if not isinstance(payload, dict): continue
        bound[str(binding.get("path"))] = (payload, digest)
        if payload.get("artifact") == "PORTFOLIO_ABSENT_ACTIVE_BUY_RESERVATION_RETIREMENTS":
            _require(digest == binding.get("raw_sha256") and _canonical_json_sha256(payload) == binding.get("payload_sha256"), "absent-source manifest hash changed", errors)
            manifests.append(payload)
    if not events and not manifests:
        return errors
    _require(isinstance(events,list) and bool(events) and all(isinstance(e,dict) for e in events), "absent-source event array is invalid", errors)
    if not isinstance(events,list) or not all(isinstance(e,dict) for e in events): return errors
    rows = manifests[0].get("retirements") if len(manifests)==1 else None
    _require(len(manifests)==1 and type(manifests[0].get("schema_version")) is int and manifests[0].get("schema_version")==1 and isinstance(rows,list) and all(isinstance(r,dict) for r in rows) and sorted(rows, key=lambda r:str(r.get("event_id") or "")) == [e.get("retirement") for e in events], "absent-source exact retirement receipt is missing or differs", errors)
    _require(evidence.get("absent_retirement_set_sha256")==_canonical_json_sha256(events),"absent-source event digest differs",errors)
    parity=graph.get("current_parity",{}).get("source_transition",{})
    _require(parity.get("absent_retirement_event_count")==len(events) and parity.get("absent_retirement_set_sha256")==_canonical_json_sha256(events),"absent-source parity summary differs",errors)
    seen_ids=set(); seen_sources=set(); seen_lots=set()
    current_sources=preimage.get("active_recovery_sources",[])+preimage.get("independent_target_build_sources",[])
    current_allocations=preimage.get("active_recovery_allocations",[])
    current_lots={str(l.get("sale_lot_id")):l for l in preimage.get("immutable_sale_lots",[])}
    conflicts={str(e.get(k) or "") for e in evidence.get("replacement_events",[]) for k in ("old_source_id","replacement_source_id")}
    conflicts.update(str(e.get("parent_source_id") or "") for e in evidence.get("durable_fill_events",[]))
    for event in events:
        row=event.get("retirement")
        if not isinstance(row,dict):
            errors.append("absent-source retirement row is invalid"); continue
        source_id=str(row.get("source_id") or ""); event_id=str(row.get("event_id") or "")
        scope={k:str(row.get(k) or "") for k in ("tenant_session_id","account_id","orderbook_id")}
        quantity=_exact_nonnegative(row.get("quantity_exact"))
        _require(bool(source_id) and bool(event_id) and source_id not in seen_sources and event_id not in seen_ids and source_id not in conflicts and row.get("cause")=="UNKNOWN" and quantity is not None and quantity>0, "absent-source duplicate, conflicting or invalid identity/cause",errors)
        seen_ids.add(event_id);seen_sources.add(source_id)
        _require(event.get("event_type")=="ACTIVE_BUY_SOURCE_ABSENT_RESERVATION_RELEASED" and event.get("execution_state")=="UNKNOWN" and _exact_decimal(event.get("executed_recovery_credit_quantity_exact"))==0 and _exact_decimal(event.get("economic_restoration_credit_quantity_exact"))==0, "absent-source event infers execution or economic credit",errors)
        _require(not any(_source_id(x)==source_id for x in current_sources+current_allocations),"absent-source retired reservation remains current",errors)
        _require(preimage.get("active_source_lifecycle_history",[]).count(event)==1,"absent-source immutable event history is missing or duplicated",errors)
        binding=row.get("native_bundle_binding")
        bundle,digest=bound.get(str(binding.get("path")),({},None)) if isinstance(binding,dict) else ({},None)
        validated_paths={(x.get("tenant_session_id"),x.get("account_id"),x.get("path"),x.get("raw_sha256")) for x in graph.get("native_mcp_account_bindings",[]) if isinstance(x,dict)}
        _require(isinstance(binding,dict) and (scope["tenant_session_id"],scope["account_id"],binding.get("path"),binding.get("raw_sha256")) in validated_paths and digest is not None and digest==binding.get("raw_sha256") and bundle.get("scope")=={k:scope[k] for k in ("tenant_session_id","account_id")}, "absent-source native account/hash differs",errors)
        calls=bundle.get("sources",bundle.get("calls",[]))
        _require(isinstance(calls,list) and len(calls)==13 and {_native_semantic_role(c) for c in calls if isinstance(c,dict)}==set(FIVE_ROLE_NATIVE_SEMANTIC_ROLES),"absent-source complete native readback missing",errors)
        def inspect(value: Any) -> None:
            if isinstance(value,dict):
                _require(not any(value.get(k) is not False for k in ("truncated","truncation_risk","has_more") if k in value) and not any(value.get(k) not in (None,"",[],{}) for k in ("error","errors")),"absent-source readback incomplete",errors)
                _require(not (("account_id" in value and str(value["account_id"])!=scope["account_id"]) or (isinstance(value.get("account"),dict) and "id" in value["account"] and str(value["account"]["id"])!=scope["account_id"])),"absent-source foreign account inventory",errors)
                for child in value.values(): inspect(child)
            elif isinstance(value,list):
                for child in value: inspect(child)
            elif isinstance(value,(str,int,float)) and not isinstance(value,bool):
                _require(str(value)!=source_id,"absent-source ID still present in unfiltered readback",errors)
        for call in calls if isinstance(calls,list) else []:
            if isinstance(call,dict) and _native_semantic_role(call) in {"LIVE_PORTFOLIO_SNAPSHOT","ONGOING_ORDER_STATE","RAW_OPEN_ORDER_STATE","RAW_FAILED_ORDER_VERIFICATION","RECENT_FILL_PROTECTION","TRANSACTION_CHRONOLOGY"}:
                result=call.get("result")
                surface = _native_result_surface(result if result is not None else call.get("structured_result"))
                inspect(surface)
                _require(not _has_ambiguous_buy_execution(
                    surface, scope["orderbook_id"],
                    recent_fill_surface=_native_semantic_role(call) == "RECENT_FILL_PROTECTION",
                ), "absent-source same-account/book BUY execution is ambiguous", errors)
        source=row.get("original_source"); allocations=row.get("original_allocations"); before_lots=row.get("lot_preimages");after_lots=event.get("lot_postimages")
        _require(isinstance(source,dict) and _source_id(source)==source_id and all(str(source.get(k) or "")==v for k,v in scope.items()) and _exact_nonnegative(source.get("source_quantity_exact"))==quantity and _exact_nonnegative(source.get("allocated_recovery_quantity_exact"))==quantity and _exact_nonnegative(source.get("unattributed_quantity_exact"))==0,"absent-source original source differs",errors)
        if not isinstance(allocations,list) or not allocations or not all(isinstance(a,dict) for a in allocations) or not isinstance(before_lots,list) or not all(isinstance(l,dict) for l in before_lots) or not isinstance(after_lots,list):
            errors.append("absent-source original allocation or lot set invalid");continue
        _require(isinstance(source,dict) and all(_exact_decimal(source.get(field,"0"))==0 for field in ("economic_restoration_credit_quantity_exact","executed_recovery_credit_quantity_exact")) and all(_exact_decimal(a.get(field,"0"))==0 for a in allocations for field in ("economic_restoration_credit_quantity_exact","executed_recovery_credit_quantity_exact")),"absent-source original reservation claims execution credit",errors)
        ids=[str(a.get("allocation_id") or "") for a in allocations];quantities=[_exact_nonnegative(a.get("quantity_exact")) for a in allocations]
        _require(all(ids) and len(set(ids))==len(ids) and all(_source_id(a)==source_id for a in allocations) and all(q is not None and q>0 for q in quantities) and sum((q or Decimal(0) for q in quantities),Decimal(0))==quantity,"absent-source full allocation parity differs",errors)
        before_map={str(l.get("sale_lot_id") or ""):l for l in before_lots}
        _require(len(before_map)==len(before_lots) and set(before_map)=={str(a.get("sale_lot_id") or "") for a in allocations},"absent-source exact lot preimage set differs",errors)
        _require(not seen_lots.intersection(before_map),"absent-source overlapping-lot batch requires explicit cumulative transition",errors)
        seen_lots.update(before_map)
        expected=[]
        for lot_id,before in sorted(before_map.items()):
            _require(all(str(before.get(k) or "")==v for k,v in scope.items()) and all(a.get("effective_lineage_id")==before.get("effective_lineage_id") for a in allocations if a.get("sale_lot_id")==lot_id),"absent-source lot scope/lineage differs",errors)
            released=sum((_exact_nonnegative(a.get("quantity_exact")) or Decimal(0) for a in allocations if a.get("sale_lot_id")==lot_id),Decimal(0))
            active=_exact_nonnegative(before.get("active_recovery_quantity_exact"));remaining=_exact_nonnegative(before.get("remaining_open_quantity_exact"))
            if active is None or remaining is None or active<released:
                errors.append("absent-source lot release underflows");continue
            after=dict(before);after["active_recovery_quantity_exact"]=format(active-released,"f").rstrip("0").rstrip(".") if "." in format(active-released,"f") else format(active-released,"f");after["remaining_open_quantity_exact"]=format(remaining+released,"f").rstrip("0").rstrip(".") if "." in format(remaining+released,"f") else format(remaining+released,"f")
            expected.append(after)
            _require(current_lots.get(lot_id)==after,"absent-source current lot differs from zero-credit release",errors)
        _require(after_lots==expected,"absent-source immutable lot postimages differ",errors)
    return errors


def _validate_five_role_current_source_transitions(
    graph: dict[str, Any], receipt: dict[str, Any]
) -> list[str]:
    """Reconcile current BUY sources and posted fills to exact native evidence.

    Bound transition receipts explain how source IDs changed. They cannot make
    a cancelled stop active or turn an unposted provisional BUY into a fill.
    """

    errors: list[str] = []
    preimage = graph.get("normalized_graph_preimage")
    bindings = graph.get("source_bindings")
    if not isinstance(preimage, dict) or not isinstance(bindings, list):
        return ["five-role current source transition graph or bindings are missing"]

    native_bundles: dict[tuple[str, str], dict[str, Any]] = {}
    transition_receipts: dict[str, dict[str, Any]] = {}
    for binding in bindings:
        if not isinstance(binding, dict):
            continue
        payload, path, raw_sha256 = _load_bound_json(binding)
        if not isinstance(payload, dict):
            continue
        scope = payload.get("scope")
        rows = payload.get("sources", payload.get("calls"))
        if (
            isinstance(scope, dict)
            and isinstance(rows, list)
            and len(rows) == len(FIVE_ROLE_NATIVE_SEMANTIC_ROLES)
            and all(isinstance(row, dict) for row in rows)
            and {_native_semantic_role(row) for row in rows}
            == set(FIVE_ROLE_NATIVE_SEMANTIC_ROLES)
        ):
            identity = (
                str(scope.get("tenant_session_id") or ""),
                str(scope.get("account_id") or ""),
            )
            if identity in FIVE_ROLE_NATIVE_SCOPES:
                _require(
                    identity not in native_bundles,
                    f"five-role duplicate native transition scope: {identity}",
                    errors,
                )
                native_bundles[identity] = payload
        artifact = str(payload.get("artifact") or "")
        if artifact in {
            FIVE_ROLE_REPLACEMENT_RECEIPT_ARTIFACT,
            FIVE_ROLE_DURABLE_FILL_RECEIPT_ARTIFACT,
        }:
            _require(
                artifact not in transition_receipts
                and raw_sha256 == binding.get("raw_sha256")
                and _canonical_json_sha256(payload) == binding.get("payload_sha256"),
                f"five-role bound source transition receipt is duplicate or changed: {artifact}",
                errors,
            )
            transition_receipts[artifact] = payload
    _require(
        set(native_bundles) == FIVE_ROLE_NATIVE_SCOPES,
        "five-role current BUY source native bundles are incomplete",
        errors,
    )
    if set(native_bundles) != FIVE_ROLE_NATIVE_SCOPES:
        return errors

    native_active: list[dict[str, str]] = []
    native_raw_buys: dict[tuple[str, str, str], tuple[str, Decimal, str]] = {}
    for identity in sorted(FIVE_ROLE_NATIVE_SCOPES):
        bundle = native_bundles[identity]
        by_role = {
            _native_semantic_role(row): row
            for row in bundle.get("sources", bundle.get("calls", []))
            if isinstance(row, dict)
        }
        native_by_surface: list[list[dict[str, str]]] = []
        for semantic_role in ("LIVE_PORTFOLIO_SNAPSHOT", "ONGOING_ORDER_STATE"):
            call = by_role.get(semantic_role, {})
            result = call.get("result", call.get("structured_result"))
            surface = _native_result_surface(result)
            stop_container = surface.get("stoplosses") if isinstance(surface, dict) else None
            stop_rows = (
                stop_container.get("stoplosses")
                if isinstance(stop_container, dict)
                else stop_container
            )
            _require(
                isinstance(stop_rows, list),
                f"five-role native active BUY stop rows are missing: {identity}/{semantic_role}",
                errors,
            )
            normalized_rows: list[dict[str, str]] = []
            if isinstance(stop_rows, list):
                for row in stop_rows:
                    if not isinstance(row, dict) or str(row.get("side") or "").upper() != "BUY":
                        continue
                    if str(row.get("status") or "").upper() != "ACTIVE":
                        continue
                    source_id = str(row.get("stop_loss_id") or "")
                    account = str(row.get("account_id") or "")
                    orderbook = str(row.get("orderbook_id") or "")
                    quantity = _exact_nonnegative(row.get("volume"))
                    _require(
                        bool(source_id)
                        and account == identity[1]
                        and bool(orderbook)
                        and quantity is not None
                        and quantity > 0,
                        f"five-role native active BUY row has invalid exact identity: {identity}/{source_id}",
                        errors,
                    )
                    if source_id and quantity is not None:
                        normalized_rows.append(
                            {
                                "source_id": source_id,
                                "tenant_session_id": identity[0],
                                "account_id": account,
                                "orderbook_id": orderbook,
                                "quantity_exact": format(quantity.normalize(), "f"),
                                "side": "BUY",
                                "status": "ACTIVE",
                            }
                        )
            normalized_rows.sort(
                key=lambda row: (
                    row["tenant_session_id"], row["account_id"],
                    row["orderbook_id"], row["source_id"],
                )
            )
            _require(
                len({row["source_id"] for row in normalized_rows}) == len(normalized_rows),
                f"five-role native active BUY source ID is duplicated: {identity}/{semantic_role}",
                errors,
            )
            native_by_surface.append(normalized_rows)
            regular_orders = surface.get("open_orders") if isinstance(surface, dict) else None
            if isinstance(regular_orders, dict):
                regular_orders = regular_orders.get("orders")
            _require(
                isinstance(regular_orders, list)
                and not any(
                    isinstance(row, dict)
                    and str(row.get("side") or row.get("order_type") or "").upper() == "BUY"
                    for row in regular_orders
                ),
                f"five-role native active regular BUY requires explicit source reconciliation: {identity}/{semantic_role}",
                errors,
            )
        if len(native_by_surface) == 2:
            _require(
                native_by_surface[0] == native_by_surface[1],
                f"five-role native active BUY source snapshot/ongoing mismatch: {identity}",
                errors,
            )
            native_active.extend(native_by_surface[0])

        raw_order_call = by_role.get("RAW_OPEN_ORDER_STATE", {})
        raw_order_surface = _native_result_surface(
            raw_order_call.get("result", raw_order_call.get("structured_result"))
        )
        raw_open_orders = (
            raw_order_surface.get("orders")
            if isinstance(raw_order_surface, dict)
            else None
        )
        _require(
            isinstance(raw_open_orders, list)
            and not any(
                isinstance(row, dict)
                and str(row.get("side") or row.get("order_type") or "").upper() == "BUY"
                for row in raw_open_orders
            ),
            f"five-role raw active regular BUY requires explicit source reconciliation: {identity}",
            errors,
        )

        transaction_call = by_role.get("TRANSACTION_CHRONOLOGY", {})
        transaction_surface = _native_result_surface(
            transaction_call.get("result", transaction_call.get("structured_result"))
        )
        raw_payload = (
            transaction_surface.get("raw_payload")
            if isinstance(transaction_surface, dict)
            else None
        )
        transactions = (
            raw_payload.get("transactions") if isinstance(raw_payload, dict) else None
        )
        if not isinstance(transactions, list):
            errors.append(f"five-role durable BUY native chronology is missing: {identity}")
            continue
        for row in transactions:
            if not isinstance(row, dict) or str(row.get("type") or "").upper() != "BUY":
                continue
            source_id = str(row.get("id") or "")
            raw_account = row.get("account")
            raw_orderbook = row.get("orderbook")
            volume = row.get("volume")
            account = str(raw_account.get("id") or "") if isinstance(raw_account, dict) else ""
            orderbook = str(raw_orderbook.get("id") or "") if isinstance(raw_orderbook, dict) else ""
            quantity = _exact_nonnegative(
                volume.get("value") if isinstance(volume, dict) else volume
            )
            key = (identity[0], identity[1], source_id)
            _require(
                bool(source_id)
                and key not in native_raw_buys
                and account == identity[1]
                and bool(orderbook)
                and quantity is not None
                and quantity > 0,
                f"five-role durable BUY native transaction is duplicated or foreign: {identity}/{source_id}",
                errors,
            )
            if source_id and quantity is not None:
                native_raw_buys[key] = (
                    orderbook,
                    quantity,
                    str(row.get("tradeDate") or ""),
                )

    native_active.sort(
        key=lambda row: (
            row["tenant_session_id"], row["account_id"],
            row["orderbook_id"], row["source_id"],
        )
    )
    graph_active: list[dict[str, str]] = []
    active_rows = _graph_rows(graph, "active_recovery_sources")
    independent_rows = _graph_rows(graph, "independent_target_build_sources")
    for row in active_rows + independent_rows:
        quantity = _exact_nonnegative(row.get("source_quantity_exact"))
        graph_active.append(
            {
                "source_id": _source_id(row),
                "tenant_session_id": str(row.get("tenant_session_id") or ""),
                "account_id": str(row.get("account_id") or ""),
                "orderbook_id": str(row.get("orderbook_id") or ""),
                "quantity_exact": format(quantity.normalize(), "f") if quantity is not None else "",
                "side": "BUY",
                "status": "ACTIVE",
            }
        )
    graph_active.sort(
        key=lambda row: (
            row["tenant_session_id"], row["account_id"],
            row["orderbook_id"], row["source_id"],
        )
    )
    _require(
        native_active == graph_active,
        "five-role native active BUY source set differs from normalized graph",
        errors,
    )

    transition_evidence = preimage.get("source_transition_evidence")
    if transition_evidence is None and not transition_receipts:
        return errors
    _require(
        isinstance(transition_evidence, dict)
        and transition_evidence.get("schema_version") == 1,
        "five-role source transition evidence is missing or invalid",
        errors,
    )
    if not isinstance(transition_evidence, dict):
        return errors
    native_claim = transition_evidence.get("native_active_buy_sources")
    _require(
        native_claim == native_active
        and transition_evidence.get("native_active_buy_set_sha256")
        == _canonical_json_sha256(native_active),
        "five-role source transition native active BUY set differs from broker bundles",
        errors,
    )

    replacement_events = transition_evidence.get("replacement_events")
    durable_events = transition_evidence.get("durable_fill_events")
    scoped_seed_contract = preimage.get("post_base_scope_contract_version") == 1
    _require(
        isinstance(replacement_events, list)
        and isinstance(durable_events, list)
        and all(isinstance(row, dict) for row in replacement_events + durable_events),
        "five-role source transition event arrays are invalid",
        errors,
    )
    if not isinstance(replacement_events, list) or not isinstance(durable_events, list):
        return errors
    _require(
        transition_evidence.get("replacement_set_sha256")
        == _canonical_json_sha256(replacement_events)
        and transition_evidence.get("durable_fill_set_sha256")
        == _canonical_json_sha256(durable_events),
        "five-role source transition event digest mismatch",
        errors,
    )
    transition_parity = graph.get("current_parity", {}).get("source_transition")
    _require(
        isinstance(transition_parity, dict)
        and transition_parity.get("replacement_event_count") == len(replacement_events)
        and transition_parity.get("replacement_set_sha256")
        == transition_evidence.get("replacement_set_sha256")
        and transition_parity.get("durable_fill_event_count") == len(durable_events)
        and transition_parity.get("durable_fill_set_sha256")
        == transition_evidence.get("durable_fill_set_sha256")
        and transition_parity.get("native_active_buy_source_count") == len(native_active)
        and transition_parity.get("native_active_buy_set_sha256")
        == transition_evidence.get("native_active_buy_set_sha256"),
        "five-role source transition current parity differs from graph evidence",
        errors,
    )

    native_by_id = {row["source_id"]: row for row in native_active}
    _require(
        len(native_by_id) == len(native_active),
        "five-role native active BUY source IDs are duplicated across accounts",
        errors,
    )
    graph_by_id = {_source_id(row): row for row in active_rows + independent_rows}
    buy_sources = _graph_rows(graph, "buy_sources")
    buy_by_id = {_source_id(row): row for row in buy_sources}
    fill_allocations = _graph_rows(graph, "qualifying_fill_allocations")
    lots = {str(row.get("sale_lot_id") or ""): row for row in _graph_rows(graph, "immutable_sale_lots")}

    if replacement_events:
        replacement_receipt = transition_receipts.get(FIVE_ROLE_REPLACEMENT_RECEIPT_ARTIFACT)
        _require(
            isinstance(replacement_receipt, dict)
            and isinstance(replacement_receipt.get("source_replacements"), list),
            "five-role source replacement receipt is not pinned",
            errors,
        )
        receipt_rows = (
            replacement_receipt.get("source_replacements", [])
            if isinstance(replacement_receipt, dict)
            else []
        )
        _require(
            all(
                isinstance(row, dict)
                and row.get("side") == "BUY"
                and row.get("old_source_absent_current") is True
                and row.get("replacement_source_active") is True
                and _exact_decimal(row.get("fill_credit_quantity_exact")) == 0
                and _exact_decimal(row.get("economic_restoration_credit_quantity_exact")) == 0
                for row in receipt_rows
            ),
            "five-role source replacement receipt claims fill credit or lacks exact active readback",
            errors,
        )
        projected = [
            {
                "old_source_id": str(row.get("old_source_id") or ""),
                "replacement_source_id": str(row.get("replacement_source_id") or ""),
                "source_class": str(row.get("source_class") or ""),
                "tenant_session_id": str(row.get("tenant_session_id") or ""),
                "account_id": str(row.get("account_id") or ""),
                "orderbook_id": str(row.get("orderbook_id") or ""),
                "quantity_exact": str(row.get("quantity_exact") or ""),
            }
            for row in receipt_rows if isinstance(row, dict)
        ]
        projected.sort(key=lambda row: (
            row["tenant_session_id"], row["account_id"],
            row["orderbook_id"], row["old_source_id"],
        ))
        replacement_fields = (
            "old_source_id", "replacement_source_id", "source_class",
            "tenant_session_id", "account_id", "orderbook_id", "quantity_exact",
        )
        _require(
            [
                {field: row.get(field) for field in replacement_fields}
                for row in replacement_events if isinstance(row, dict)
            ] == projected
            and len(receipt_rows) == len(projected) == _TRANSITION_RECEIPTS["replacement_rows"],
            "five-role source replacement events differ from the configured bound receipt rows",
            errors,
        )
    elif FIVE_ROLE_REPLACEMENT_RECEIPT_ARTIFACT in transition_receipts:
        errors.append("five-role bound source replacement receipt is omitted from graph")

    replacement_old_ids: set[str] = set()
    replacement_new_ids: set[str] = set()
    for row in replacement_events:
        if not isinstance(row, dict):
            continue
        old_id = str(row.get("old_source_id") or "")
        new_id = str(row.get("replacement_source_id") or "")
        identity = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        quantity = _exact_nonnegative(row.get("quantity_exact"))
        current = graph_by_id.get(new_id)
        native = native_by_id.get(new_id)
        independent = row.get("source_class") == "INDEPENDENT_TARGET_BUILD"
        original_targets = row.get("original_target_allocations")
        current_targets = [
            {
                "sale_lot_id": str(item.get("sale_lot_id") or ""),
                "quantity_exact": str(item.get("quantity_exact") or ""),
            }
            for item in _graph_rows(graph, "active_recovery_allocations")
            if _source_id(item) == new_id
        ]
        current_targets.sort(key=lambda item: item["sale_lot_id"])
        _require(
            bool(old_id) and bool(new_id) and old_id != new_id
            and old_id not in replacement_old_ids
            and new_id not in replacement_new_ids
            and identity in FIVE_ROLE_NATIVE_SCOPES
            and old_id not in graph_by_id
            and old_id not in native_by_id
            and old_id not in buy_by_id
            and current is not None and native is not None
            and (new_id in {_source_id(item) for item in independent_rows}) == independent
            and row.get("source_class") in {"RECOVERY", "INDEPENDENT_TARGET_BUILD"}
            and str(current.get("tenant_session_id") or "") == identity[0]
            and str(current.get("account_id") or "") == identity[1]
            and str(current.get("orderbook_id") or "") == str(row.get("orderbook_id") or "")
            and native.get("tenant_session_id") == identity[0]
            and native.get("account_id") == identity[1]
            and native.get("orderbook_id") == str(row.get("orderbook_id") or "")
            and quantity is not None and quantity > 0
            and _exact_nonnegative(current.get("source_quantity_exact")) == quantity
            and _exact_nonnegative(native.get("quantity_exact")) == quantity
            and isinstance(original_targets, list)
            and original_targets == current_targets
            and (original_targets == [] if independent else bool(original_targets))
            and sum(
                (_exact_nonnegative(item.get("quantity_exact")) or Decimal("0"))
                for item in original_targets
            ) == (Decimal("0") if independent else quantity),
            f"five-role source replacement identity or quantity mismatch: {old_id}->{new_id}",
            errors,
        )
        replacement_old_ids.add(old_id)
        replacement_new_ids.add(new_id)

    if durable_events:
        durable_receipt = transition_receipts.get(FIVE_ROLE_DURABLE_FILL_RECEIPT_ARTIFACT)
        _require(
            isinstance(durable_receipt, dict)
            and isinstance(durable_receipt.get("transitions"), list),
            "five-role durable BUY transition receipt is not pinned",
            errors,
        )
        receipt_rows = (
            durable_receipt.get("transitions", [])
            if isinstance(durable_receipt, dict)
            else []
        )
        transition_ids = [
            str(row.get("transition_id") or "")
            for row in receipt_rows if isinstance(row, dict)
        ]
        provisional_aliases = [
            str(alias)
            for row in receipt_rows if isinstance(row, dict)
            for alias in (row.get("provisional_aliases") or [])
        ]
        _require(
            all(transition_ids)
            and len(set(transition_ids)) == len(transition_ids)
            and all(
                isinstance(row.get("provisional_aliases"), list)
                for row in receipt_rows if isinstance(row, dict)
            )
            and all(provisional_aliases)
            and len(set(provisional_aliases)) == len(provisional_aliases)
            and not (set(provisional_aliases) & set(graph_by_id))
            and not (set(provisional_aliases) & set(buy_by_id))
            and not any(
                _source_id(allocation) in provisional_aliases
                for allocation in fill_allocations
            ),
            "five-role durable BUY transition ID or provisional alias is replayed as a source",
            errors,
        )
        projected = [
            {
                "parent_source_id": str(row.get("parent_source_id") or ""),
                "durable_source_id": str(row.get("durable_source_id") or ""),
                "target_sale_lot_id": str(row.get("target_sale_lot_id") or ""),
                "tenant_session_id": str(row.get("tenant_session_id") or ""),
                "account_id": str(row.get("account_id") or ""),
                "orderbook_id": str(row.get("orderbook_id") or ""),
                "quantity_exact": format(
                    (_exact_nonnegative(row.get("quantity")) or Decimal("0")).normalize(),
                    "f",
                ),
            }
            for row in receipt_rows if isinstance(row, dict)
        ]
        if scoped_seed_contract:
            for row in projected:
                raw = native_raw_buys.get(
                    (
                        row["tenant_session_id"],
                        row["account_id"],
                        row["durable_source_id"],
                    )
                )
                row["trade_date"] = raw[2] if raw is not None else ""
        projected.sort(key=lambda row: (
            row["tenant_session_id"], row["account_id"],
            row["orderbook_id"], row["parent_source_id"],
            row["durable_source_id"],
        ))
        _require(
            durable_events == projected
            and len(receipt_rows) == len(projected) == _TRANSITION_RECEIPTS["durable_fill_rows"],
            "five-role durable BUY events differ from the configured bound receipt rows",
            errors,
        )
    elif FIVE_ROLE_DURABLE_FILL_RECEIPT_ARTIFACT in transition_receipts:
        errors.append("five-role bound durable BUY receipt is omitted from graph")

    durable_parents: set[str] = set()
    durable_ids: set[str] = set()
    for row in durable_events:
        if not isinstance(row, dict):
            continue
        parent_id = str(row.get("parent_source_id") or "")
        durable_id = str(row.get("durable_source_id") or "")
        lot_id = str(row.get("target_sale_lot_id") or "")
        identity = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        orderbook = str(row.get("orderbook_id") or "")
        quantity = _exact_nonnegative(row.get("quantity_exact"))
        raw = native_raw_buys.get((identity[0], identity[1], durable_id))
        buy = buy_by_id.get(durable_id)
        lot = lots.get(lot_id)
        allocations = [
            item for item in fill_allocations if _source_id(item) == durable_id
        ]
        _require(
            bool(parent_id) and bool(durable_id) and parent_id != durable_id
            and parent_id not in durable_parents
            and durable_id not in durable_ids
            and identity in FIVE_ROLE_NATIVE_SCOPES
            and parent_id not in graph_by_id
            and parent_id not in native_by_id
            and parent_id not in buy_by_id
            and durable_id not in graph_by_id
            and raw is not None and raw[0] == orderbook
            and buy is not None and lot is not None
            and str(buy.get("tenant_session_id") or "") == identity[0]
            and str(buy.get("account_id") or "") == identity[1]
            and str(buy.get("orderbook_id") or orderbook) == orderbook
            and str(lot.get("tenant_session_id") or "") == identity[0]
            and str(lot.get("account_id") or "") == identity[1]
            and str(lot.get("orderbook_id") or "") == orderbook
            and quantity is not None and quantity > 0
            and raw[1] == quantity
            and (
                not scoped_seed_contract
                or (
                    _canonical_trade_date(raw[2]) == raw[2]
                    and row.get("trade_date") == raw[2]
                )
            )
            and _exact_nonnegative(buy.get("source_quantity_exact")) == quantity
            and len(allocations) == 1
            and str(allocations[0].get("sale_lot_id") or "") == lot_id
            and _exact_nonnegative(allocations[0].get("quantity_exact")) == quantity,
            f"five-role durable BUY transition native/source/lot parity mismatch: {parent_id}->{durable_id}",
            errors,
        )
        durable_parents.add(parent_id)
        durable_ids.add(durable_id)

    return errors


def _five_role_open_lot_sets(preimage: dict[str, Any]) -> tuple[list[str], list[str]]:
    lots = [
        row
        for row in preimage.get("immutable_sale_lots", [])
        if isinstance(row, dict)
    ]
    accounting = sorted(
        str(row.get("sale_lot_id") or "")
        for row in lots
        if (_exact_nonnegative(row.get("remaining_open_quantity_exact")) or Decimal("0"))
        > 0
    )
    economic = sorted(
        str(row.get("sale_lot_id") or "")
        for row in lots
        if (
            _exact_nonnegative(row.get("economic_unrestored_quantity_exact"))
            or Decimal("0")
        )
        > 0
    )
    return accounting, economic


def _expected_five_role_projection_fields(
    role: str, preimage: dict[str, Any]
) -> dict[str, Any]:
    accounting, economic = _five_role_open_lot_sets(preimage)
    if role == "canonical":
        field_names = (
            "source_identity_to_lineage_map",
            "effective_lineages",
            "immutable_sale_lots",
            "buy_sources",
            "qualifying_fill_allocations",
            "active_recovery_sources",
            "independent_target_build_sources",
            "active_recovery_allocations",
            "current_terminal_closures",
            "terminal_withdrawal_events",
            "historical_terminal_closures",
            "immutable_terminal_withdrawal_history",
        )
        return {field: preimage.get(field, []) for field in field_names}
    if role in {"remediation", "dynamic", "mirror"}:
        fields = {
            field: preimage.get(field, [])
            for field in FIVE_ROLE_PROJECTION_COMMON_FIELDS
        }
        fields["current_accounting_open_lot_ids"] = accounting
        fields["current_economically_unrestored_lot_ids"] = economic
        return fields
    required_ids = set(accounting) | set(economic)
    return {
        "current_accounting_open_lot_ids": accounting,
        "current_economically_unrestored_lot_ids": economic,
        "open_lot_projection": [
            row
            for row in preimage.get("immutable_sale_lots", [])
            if isinstance(row, dict) and str(row.get("sale_lot_id") or "") in required_ids
        ],
    }


def _five_role_semantic_row_lot_ids(
    role: str, row: dict[str, Any]
) -> list[str] | None:
    if role == "remediation":
        sale_lots = row.get("sale_lots")
        if not isinstance(sale_lots, list) or any(
            not isinstance(lot, dict) for lot in sale_lots
        ):
            return None
        return [str(lot.get("sale_lot_id") or "") for lot in sale_lots]
    sale_lot_ids = row.get("sale_lot_ids")
    if not isinstance(sale_lot_ids, list):
        return None
    return [str(lot_id or "") for lot_id in sale_lot_ids]


def _five_role_quantity_sum(
    rows: list[dict[str, Any]], field: str
) -> Decimal | None:
    values = [_exact_nonnegative(row.get(field)) for row in rows]
    if any(value is None for value in values):
        return None
    return sum((value for value in values if value is not None), Decimal("0"))


def _validate_five_role_semantic_rows(
    graph: dict[str, Any], roles: dict[str, dict[str, Any]], receipt: dict[str, Any]
) -> list[str]:
    """Recompute native role-row meaning from the normalized graph.

    Hash and projection equality alone do not prove that remediation, dynamic,
    and mirror rows contain the graph's actual lots and quantities.
    """

    errors: list[str] = []
    preimage = graph.get("normalized_graph_preimage")
    if not isinstance(preimage, dict):
        return ["five-role normalized graph preimage is missing"]
    lots = {
        str(row.get("sale_lot_id") or ""): row
        for row in preimage.get("immutable_sale_lots", [])
        if isinstance(row, dict)
    }
    lineages = {
        str(row.get("effective_lineage_id") or ""): row
        for row in preimage.get("effective_lineages", [])
        if isinstance(row, dict)
    }
    receipt_parity = receipt.get("role_semantic_parity")
    graph_parity = graph.get("role_semantic_parity")

    for role in ("remediation", "dynamic", "mirror"):
        payload = roles.get(role)
        rows_value = payload.get("rows") if isinstance(payload, dict) else None
        _require(
            isinstance(rows_value, list)
            and all(isinstance(row, dict) for row in rows_value)
            and (bool(rows_value) or not lots),
            f"five-role {role} semantic rows are missing or empty",
            errors,
        )
        rows = (
            [row for row in rows_value if isinstance(row, dict)]
            if isinstance(rows_value, list)
            else []
        )
        referenced: set[str] = set()
        semantic_row_count = 0
        for row_index, row in enumerate(rows):
            row_ids = _five_role_semantic_row_lot_ids(role, row)
            row_label = f"{role}[{row_index}]"
            _require(
                isinstance(row_ids, list)
                and bool(row_ids)
                and all(row_ids)
                and len(row_ids) == len(set(row_ids)),
                f"five-role {row_label} normalized sale-lot scope is invalid",
                errors,
            )
            if not isinstance(row_ids, list) or not row_ids:
                continue
            semantic_row_count += 1
            _require(
                not referenced.intersection(row_ids)
                and all(lot_id in lots for lot_id in row_ids),
                f"five-role {row_label} sale-lot scope is duplicated or unknown",
                errors,
            )
            if any(lot_id not in lots for lot_id in row_ids):
                continue
            referenced.update(row_ids)
            lineage_ids = {
                str(lots[lot_id].get("effective_lineage_id") or "")
                for lot_id in row_ids
            }
            lineage_id = next(iter(lineage_ids)) if len(lineage_ids) == 1 else ""
            lineage = lineages.get(lineage_id)
            expected_ids = (
                [str(value) for value in lineage.get("sale_lot_ids", [])]
                if isinstance(lineage, dict)
                else []
            )
            _require(
                len(lineage_ids) == 1
                and isinstance(lineage, dict)
                and row_ids == expected_ids,
                f"five-role {row_label} lineage/lot projection differs from graph",
                errors,
            )
            lineage_lots = [lots[lot_id] for lot_id in row_ids]
            first = lineage_lots[0]
            for field in ("tenant_session_id", "account_id", "orderbook_id"):
                expected_scope = str(
                    (lineage.get(field) if isinstance(lineage, dict) else None)
                    or first.get(field)
                    or ""
                )
                _require(
                    not expected_scope or str(row.get(field) or "") == expected_scope,
                    f"five-role {row_label} {field} differs from graph",
                    errors,
                )
            _require(
                row.get("effective_lineage_id") in (None, "", lineage_id),
                f"five-role {row_label} effective lineage differs from graph",
                errors,
            )

            sold = _five_role_quantity_sum(
                lineage_lots, "normalized_sold_quantity_exact"
            )
            filled = _five_role_quantity_sum(
                lineage_lots, "qualifying_filled_quantity_exact"
            )
            active = _five_role_quantity_sum(
                lineage_lots, "active_recovery_quantity_exact"
            )
            terminal = _five_role_quantity_sum(
                lineage_lots, "terminal_closure_quantity_exact"
            )
            remaining = _five_role_quantity_sum(
                lineage_lots, "remaining_open_quantity_exact"
            )
            economic = _five_role_quantity_sum(
                lineage_lots, "economic_unrestored_quantity_exact"
            )
            expected_quantities = {
                "remediation": {
                    "normalized_sale_quantity_total": sold,
                    "later_filled_quantity": filled,
                    "sale_attributed_active_buy_quantity": active,
                    "closed_no_reentry_quantity": terminal,
                    "remaining_open_quantity": remaining,
                    "economic_unrestored_quantity_exact": economic,
                },
                "dynamic": {
                    "sale_attributed_active_buy_quantity": active,
                    "accounting_unreserved_quantity_exact": remaining,
                    "economic_unrestored_quantity_exact": economic,
                },
                "mirror": {
                    "sale_attributed_active_buy_quantity": active,
                    "accounting_unreserved_quantity_exact": remaining,
                    "economic_unrestored_quantity_exact": economic,
                    "r137_normalized_sold_quantity_exact": sold,
                    "r137_qualifying_filled_quantity_exact": filled,
                    "r137_active_recovery_quantity_exact": active,
                    "r137_terminal_closure_quantity_exact": terminal,
                    "r137_remaining_open_quantity_exact": remaining,
                    "remaining_open_quantity_exact": remaining,
                    "terminal_closure_quantity_exact": terminal,
                },
            }[role]
            for field, expected in expected_quantities.items():
                _require(
                    expected is not None
                    and _exact_nonnegative(row.get(field)) == expected,
                    f"five-role {row_label} {field} differs from graph",
                    errors,
                )
            for field in (
                "current_planning_credit_quantity",
                "current_economic_restoration_credit_quantity",
            ):
                _require(
                    field in row and _exact_decimal(row.get(field)) == 0,
                    f"five-role {row_label} grants or omits unfilled {field}",
                    errors,
                )
            if role in {"dynamic", "mirror"}:
                _require(
                    _exact_decimal(
                        row.get("unfilled_active_reservation_economic_credit_quantity")
                    )
                    == 0,
                    f"five-role {row_label} grants unfilled economic credit",
                    errors,
                )
                accounting_ids = sorted(
                    lot_id
                    for lot_id in row_ids
                    if (_exact_nonnegative(lots[lot_id].get("remaining_open_quantity_exact")) or Decimal("0"))
                    > 0
                )
                economic_ids = sorted(
                    lot_id
                    for lot_id in row_ids
                    if (_exact_nonnegative(lots[lot_id].get("economic_unrestored_quantity_exact")) or Decimal("0"))
                    > 0
                )
                for field, expected_ids_for_field in (
                    ("open_sale_lot_ids", accounting_ids),
                    ("accounting_open_sale_lot_ids", accounting_ids),
                    ("economically_unrestored_sale_lot_ids", economic_ids),
                ):
                    _require(
                        [str(value) for value in row.get(field, [])]
                        == expected_ids_for_field,
                        f"five-role {row_label} {field} differs from graph",
                        errors,
                    )
                if role == "mirror":
                    _require(
                        [str(value) for value in row.get("r137_sale_lot_ids", [])]
                        == row_ids,
                        f"five-role {row_label} r137 sale-lot scope differs from graph",
                        errors,
                    )
            else:
                for nested, lot_id in zip(row.get("sale_lots", []), row_ids):
                    canonical = lots[lot_id]
                    _require(
                        str(nested.get("sale_transaction_id") or "")
                        == str(canonical.get("sale_transaction_id") or "")
                        and str(nested.get("sale_timestamp") or "")
                        == str(canonical.get("sale_timestamp") or "")
                        and _exact_nonnegative(nested.get("sold_quantity"))
                        == _exact_nonnegative(
                            canonical.get("normalized_sold_quantity_exact")
                        )
                        and _exact_nonnegative(
                            nested.get("qualifying_filled_quantity")
                        )
                        == _exact_nonnegative(
                            canonical.get("qualifying_filled_quantity_exact")
                        )
                        and _exact_nonnegative(nested.get("active_recovery_quantity"))
                        == _exact_nonnegative(
                            canonical.get("active_recovery_quantity_exact")
                        )
                        and _exact_nonnegative(nested.get("closed_no_reentry_quantity"))
                        == _exact_nonnegative(
                            canonical.get("terminal_closure_quantity_exact")
                        )
                        and _exact_nonnegative(nested.get("remaining_open_quantity"))
                        == _exact_nonnegative(
                            canonical.get("remaining_open_quantity_exact")
                        )
                        and _exact_nonnegative(
                            nested.get("economic_unrestored_quantity_exact")
                        )
                        == _exact_nonnegative(
                            canonical.get("economic_unrestored_quantity_exact")
                        ),
                        f"five-role {row_label} nested sale lot differs from graph: {lot_id}",
                        errors,
                    )

        _require(
            referenced == set(lots),
            f"five-role {role} semantic rows do not cover the normalized lot set",
            errors,
        )
        expected_parity = {
            "status": "PASSED",
            "native_row_count": len(rows),
            "semantic_row_count": semantic_row_count,
            "referenced_sale_lot_count": len(referenced),
            "complete_sale_lot_parity": referenced == set(lots),
            "native_rows_sha256": _canonical_json_sha256(rows),
            "semantic_projection_sha256": payload.get(
                "normalized_graph_projection_sha256"
            )
            if isinstance(payload, dict)
            else None,
        }
        payload_parity = (
            payload.get("normalized_graph_semantic_parity")
            if isinstance(payload, dict)
            else None
        )
        receipt_role_parity = (
            receipt_parity.get(role) if isinstance(receipt_parity, dict) else None
        )
        graph_role_parity = (
            graph_parity.get(role) if isinstance(graph_parity, dict) else None
        )
        _require(
            payload_parity == expected_parity
            and receipt_role_parity == expected_parity
            and graph_role_parity == expected_parity,
            f"five-role {role} semantic row parity differs from normalized graph",
            errors,
        )
    return errors


def _validate_five_role_semantic_projections(
    graph: dict[str, Any], roles: dict[str, dict[str, Any]], receipt: dict[str, Any]
) -> list[str]:
    """Reject role files that are bound by hash but do not represent the graph."""

    errors: list[str] = []
    preimage = graph.get("normalized_graph_preimage")
    if not isinstance(preimage, dict):
        return ["five-role normalized graph preimage is missing"]
    receipt_roles = receipt.get("roles")
    receipt_parity = receipt.get("role_semantic_parity")
    _require(
        isinstance(receipt_roles, dict) and isinstance(receipt_parity, dict),
        "five-role receipt semantic projection parity is missing",
        errors,
    )
    expected_projections: dict[str, dict[str, Any]] = {}
    for role in FIVE_ROLE_SPECS:
        payload = roles.get(role)
        metadata = receipt_roles.get(role) if isinstance(receipt_roles, dict) else None
        projection = (
            payload.get("normalized_graph_projection")
            if isinstance(payload, dict)
            else None
        )
        top_digest = (
            payload.get("normalized_graph_projection_sha256")
            if isinstance(payload, dict)
            else None
        )
        _require(
            isinstance(projection, dict),
            f"five-role normalized graph projection is missing: {role}",
            errors,
        )
        if not isinstance(projection, dict):
            continue
        embedded_digest = projection.get("projection_sha256")
        projection_preimage = dict(projection)
        projection_preimage.pop("projection_sha256", None)
        observed_digest = _canonical_json_sha256(projection_preimage)
        expected_fields = _expected_five_role_projection_fields(role, preimage)
        expected_projection = {
            "schema_version": 1,
            "role": role,
            "normalized_graph_sha256": graph.get("normalized_graph_sha256"),
            "fields": expected_fields,
        }
        expected_projection["projection_sha256"] = _canonical_json_sha256(
            expected_projection
        )
        expected_projections[role] = expected_projection
        _require(
            projection.get("schema_version") == 1
            and projection.get("role") == role
            and projection.get("normalized_graph_sha256")
            == graph.get("normalized_graph_sha256")
            and _is_sha256(top_digest)
            and top_digest == embedded_digest == observed_digest,
            f"five-role normalized graph projection digest is invalid: {role}",
            errors,
        )
        _require(
            projection == expected_projection,
            f"five-role {role} semantic projection differs from normalized graph",
            errors,
        )
        _require(
            isinstance(metadata, dict)
            and metadata.get("semantic_projection_sha256") == observed_digest,
            f"five-role receipt semantic projection digest mismatch: {role}",
            errors,
        )
        parity_row = receipt_parity.get(role) if isinstance(receipt_parity, dict) else None
        _require(
            isinstance(parity_row, dict)
            and parity_row.get("status") == "PASSED"
            and parity_row.get("semantic_projection_sha256") == observed_digest,
            f"five-role receipt semantic parity did not pass: {role}",
            errors,
        )
    _require(
        isinstance(receipt_parity, dict)
        and set(receipt_parity) == set(FIVE_ROLE_SPECS),
        "five-role receipt semantic parity role set is incomplete",
        errors,
    )
    _require(
        graph.get("role_projections") == expected_projections
        and receipt.get("role_projection_set_sha256")
        == _canonical_json_sha256(expected_projections)
        and graph.get("role_projection_set_sha256")
        == receipt.get("role_projection_set_sha256"),
        "five-role role-projection set digest mismatch",
        errors,
    )
    return errors


def _validate_five_role_envelope(
    pinned: dict[str, Any],
    *,
    expected_release_id: str | None,
) -> tuple[list[str], dict[str, dict[str, Any]], dict[str, Any] | None]:
    errors: list[str] = []
    receipt = pinned.get("receipt")
    _require(isinstance(receipt, dict), "five-role publication receipt is missing", errors)
    if not isinstance(receipt, dict):
        return errors, {}, None

    release_id = str(pinned.get("release_id") or "")
    _require(_is_sha256(release_id), "five-role release id is invalid", errors)
    _require(
        receipt.get("artifact") == FIVE_ROLE_PUBLICATION_ARTIFACT,
        "five-role publication receipt artifact is invalid",
        errors,
    )
    _require(
        receipt.get("schema_version") == FIVE_ROLE_PUBLICATION_SCHEMA_VERSION,
        "five-role publication receipt schema must be 2",
        errors,
    )
    _require(
        receipt.get("structural_status") == "PASSED",
        "five-role publication receipt is not structurally passed",
        errors,
    )
    _require(
        isinstance(receipt.get("completion_blocker_codes"), list),
        "five-role publication blocker list is missing",
        errors,
    )
    _require(
        receipt.get("release_id") == release_id,
        "five-role pinned release and receipt identity differ",
        errors,
    )
    if expected_release_id is not None:
        _require(
            release_id == expected_release_id,
            "five-role pinned reader did not return the expected current release",
            errors,
        )

    authority = receipt.get("authority")
    _require(isinstance(authority, dict), "five-role receipt authority is missing", errors)
    if isinstance(authority, dict):
        _require(
            set(authority)
            == {
                "trade_authority",
                "broker_mutation",
                "paper_mutation",
                "tracked_repository_mutation",
            },
            "five-role receipt authority fields are not exact",
            errors,
        )
        for field in (
            "trade_authority",
            "broker_mutation",
            "paper_mutation",
            "tracked_repository_mutation",
        ):
            _require(
                authority.get(field) is False,
                f"five-role receipt {field} must be false",
                errors,
            )

    receipt_roles = receipt.get("roles")
    _require(isinstance(receipt_roles, dict), "five-role receipt role map is missing", errors)
    if not isinstance(receipt_roles, dict):
        return errors, {}, None
    _require(
        set(receipt_roles) == set(FIVE_ROLE_SPECS),
        "five-role publication role set mismatch",
        errors,
    )

    loaded_roles = pinned.get("roles")
    if not isinstance(loaded_roles, dict):
        loaded_roles = {
            role: pinned.get(role)
            for role in FIVE_ROLE_SPECS
            if isinstance(pinned.get(role), dict)
        }
    roles = {
        role: payload
        for role, payload in loaded_roles.items()
        if role in FIVE_ROLE_SPECS and isinstance(payload, dict)
    }
    _require(
        set(roles) == set(FIVE_ROLE_SPECS),
        "five-role pinned reader payload set mismatch",
        errors,
    )

    binding = {
        field: receipt.get(field)
        for field in FIVE_ROLE_BINDING_FIELDS
    }
    for field in FIVE_ROLE_BINDING_FIELDS:
        value = binding[field]
        if field.endswith("sha256"):
            _require(_is_sha256(value), f"five-role binding {field} is invalid", errors)
        else:
            _require(bool(str(value or "")), f"five-role binding {field} is missing", errors)

    for role, (artifact, schema_version) in FIVE_ROLE_SPECS.items():
        payload = roles.get(role)
        metadata = receipt_roles.get(role)
        if not isinstance(payload, dict) or not isinstance(metadata, dict):
            continue
        _require(
            metadata.get("artifact") == artifact
            and metadata.get("schema_version") == schema_version,
            f"five-role receipt identity mismatch for {role}",
            errors,
        )
        _require(
            payload.get("artifact") == artifact
            and payload.get("schema_version") == schema_version,
            f"five-role payload identity mismatch for {role}",
            errors,
        )
        _require(
            Path(str(metadata.get("filename") or "")).name
            == str(metadata.get("filename") or "")
            and str(metadata.get("filename") or "") not in {"", "publication.json"},
            f"five-role receipt filename is invalid for {role}",
            errors,
        )
        _require(
            _is_sha256(metadata.get("raw_sha256"))
            and _is_sha256(metadata.get("payload_sha256")),
            f"five-role receipt hashes are invalid for {role}",
            errors,
        )
        _require(
            metadata.get("payload_sha256") == _canonical_json_sha256(payload),
            f"five-role payload hash mismatch for {role}",
            errors,
        )
        _require(
            payload.get("governance_binding") == binding,
            f"five-role governance binding mismatch for {role}",
            errors,
        )
        _require(
            all(payload.get(field) == value for field, value in binding.items()),
            f"five-role top-level binding mismatch for {role}",
            errors,
        )

    filenames = [
        str(metadata.get("filename") or "")
        for metadata in receipt_roles.values()
        if isinstance(metadata, dict)
    ]
    _require(
        len(filenames) == len(set(filenames)) == len(FIVE_ROLE_SPECS),
        "five-role receipt filenames are missing or duplicated",
        errors,
    )

    sources = receipt.get("source_bindings")
    _require(isinstance(sources, list), "five-role source bindings are missing", errors)
    if isinstance(sources, list):
        source_keys: list[tuple[str, str]] = []
        for source in sources:
            if not isinstance(source, dict):
                errors.append("five-role source binding is not an object")
                continue
            key = (str(source.get("role") or ""), str(source.get("path") or ""))
            source_keys.append(key)
            _require(
                all(key)
                and _is_sha256(source.get("raw_sha256"))
                and _is_sha256(source.get("payload_sha256")),
                f"five-role source binding is invalid for {key}",
                errors,
            )
        _require(
            source_keys == sorted(source_keys) and len(source_keys) == len(set(source_keys)),
            "five-role source bindings are not uniquely sorted",
            errors,
        )
        _require(
            receipt.get("source_binding_sha256") == _canonical_json_sha256(sources),
            "five-role source binding digest mismatch",
            errors,
        )
        _require(
            receipt.get("pinned_input_set_sha256") == _canonical_json_sha256(sources),
            "five-role pinned input digest mismatch",
            errors,
        )

    evidence = receipt.get("publication_evidence")
    _require(
        isinstance(evidence, dict)
        and receipt.get("publication_evidence_sha256")
        == _canonical_json_sha256(evidence),
        "five-role publication evidence digest mismatch",
        errors,
    )
    release_preimage = _five_role_release_preimage(receipt)
    _require(release_preimage is not None, "five-role release preimage is incomplete", errors)
    if release_preimage is not None:
        _require(
            _canonical_json_sha256(release_preimage) == release_id,
            "five-role release id does not bind the receipt",
            errors,
        )

    canonical = roles.get("canonical", {})
    graph = _normalized_graph_surface(pinned, canonical)
    _require(graph is not None, "five-role normalized graph is missing", errors)
    if graph is not None:
        _require(
            canonical.get("normalized_governance_graph") == graph,
            "five-role canonical normalized graph differs from the pinned graph",
            errors,
        )
        _require(
            graph.get("artifact") == "PORTFOLIO_GOVERNANCE_NORMALIZED_GRAPH"
            and graph.get("schema_version") == 1,
            "five-role normalized graph identity is invalid",
            errors,
        )
        preimage = graph.get("normalized_graph_preimage")
        _require(isinstance(preimage, dict), "five-role normalized graph preimage is missing", errors)
        if isinstance(preimage, dict):
            _require(
                graph.get("normalized_graph_sha256") == _canonical_json_sha256(preimage),
                "five-role normalized graph hash mismatch",
                errors,
            )
            events = preimage.get("terminal_withdrawal_events", [])
            _require(
                isinstance(events, list)
                and graph.get("lifecycle_event_set_sha256")
                == _canonical_json_sha256(events),
                "five-role lifecycle event digest mismatch",
                errors,
            )
        for field, value in binding.items():
            _require(
                graph.get(field) == value,
                f"five-role normalized graph binding mismatch for {field}",
                errors,
            )
        if isinstance(sources, list):
            _require(
                graph.get("source_bindings") == sources,
                "five-role normalized graph source bindings differ from the receipt",
                errors,
            )
        _require(
            graph.get("current_parity") == receipt.get("current_parity"),
            "five-role normalized graph parity differs from the receipt",
            errors,
        )
        _require(
            sorted(graph.get("completion_blocker_codes", []))
            == sorted(receipt.get("completion_blocker_codes", [])),
            "five-role normalized graph blockers differ from the receipt",
            errors,
        )
    return errors, roles, graph


def _validate_date_only_sale_lot(lot: dict[str, Any]) -> list[str]:
    """Independent guard: a reporting day grants neither order nor recovery proof."""
    if lot.get("sale_timestamp_precision") != "BROKER_DATE_ONLY" and "date_only_evidence" not in lot:
        return []
    errors: list[str] = []
    lot_id = str(lot.get("sale_lot_id") or "")
    evidence = lot.get("date_only_evidence")
    valid = isinstance(evidence, dict) and set(evidence) == {
        "schema_version", "raw_date", "reporting_timezone", "timezone_basis",
        "day_start_inclusive", "day_end_exclusive",
    }
    if valid:
        day = str(evidence.get("raw_date") or "")
        try:
            lower = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=ZoneInfo(str(evidence.get("reporting_timezone"))))
            upper = lower + timedelta(days=1)
            valid = (
                len(day) == 10 and day == lower.strftime("%Y-%m-%d")
                and type(evidence.get("schema_version")) is int
                and evidence.get("schema_version") == 1
                and evidence.get("timezone_basis") == "AUTHENTICATED_BROKER_REPORTING_TIMEZONE"
                and evidence.get("day_start_inclusive") == lower.isoformat()
                and evidence.get("day_end_exclusive") == upper.isoformat()
                and lot.get("sale_timestamp") in (day, day + "T00:00:00")
            )
        except (ValueError, KeyError):
            valid = False
    _require(valid and lot.get("sale_timestamp_precision") == "BROKER_DATE_ONLY",
             f"date-only sale precision or day bounds are invalid: {lot_id}", errors)
    sold = _exact_nonnegative(lot.get("normalized_sold_quantity_exact"))
    _require(
        sold is not None and sold > 0
        and all(_exact_decimal(lot.get(field)) == 0 for field in (
            "qualifying_filled_quantity_exact", "active_recovery_quantity_exact",
            "terminal_closure_quantity_exact", "explicit_current_target_reduction_quantity_exact",
        ))
        and _exact_decimal(lot.get("remaining_open_quantity_exact")) == sold
        and _exact_decimal(lot.get("economic_unrestored_quantity_exact")) == sold
        and lot.get("terminal_closure_ids", []) == []
        and all(lot.get(field) is None for field in ("sequence", "sale_sequence", "execution_sequence"))
        and lot.get("path_governance_state") == "PATH_EVIDENCE_INCOMPLETE",
        f"date-only sale must remain fully unresolved without order or credit claims: {lot_id}", errors,
    )
    return errors


def _validate_normalized_graph_source_parity(
    graph: dict[str, Any],
    canonical: dict[str, Any],
    receipt: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    preimage = graph.get("normalized_graph_preimage")
    if not isinstance(preimage, dict):
        return ["five-role normalized graph preimage is missing"]

    array_fields = (
        "immutable_sale_lots",
        "buy_sources",
        "qualifying_fill_allocations",
        "active_recovery_sources",
        "independent_target_build_sources",
        "active_recovery_allocations",
        "current_terminal_closures",
        "terminal_withdrawal_events",
        "historical_terminal_closures",
        "immutable_terminal_withdrawal_history",
    )
    arrays: dict[str, list[dict[str, Any]]] = {}
    for field in array_fields:
        value = preimage.get(field)
        _require(
            isinstance(value, list) and all(isinstance(row, dict) for row in value),
            f"five-role normalized graph {field} must be an object array",
            errors,
        )
        arrays[field] = (
            [row for row in value if isinstance(row, dict)]
            if isinstance(value, list)
            else []
        )

    graph_parity = graph.get("current_parity")
    _require(isinstance(graph_parity, dict), "five-role current parity is missing", errors)
    if isinstance(graph_parity, dict):
        _require(
            graph_parity.get("sold_lot_parity") is True
            and graph_parity.get("current_source_parity") is True
            and graph_parity.get("duplicate_source_count") == 0
            and graph_parity.get("duplicate_allocation_count") == 0
            and graph_parity.get("duplicate_lot_count") == 0
            and graph_parity.get("omitted_source_count") == 0
            and graph_parity.get("orphan_allocation_source_count") == 0
            and graph_parity.get("overallocation_count") == 0
            and graph_parity.get("mismatch_count") == 0,
            "five-role current parity summary is not clean",
            errors,
        )
        component_hashes = graph_parity.get("component_sha256")
        expected_components = {
            field: _canonical_json_sha256(preimage.get(field, []) or [])
            for field in (
                "immutable_sale_lots",
                "active_recovery_sources",
                "independent_target_build_sources",
                "active_recovery_allocations",
                "terminal_withdrawal_events",
                "current_terminal_closures",
            )
        }
        _require(
            component_hashes == dict(sorted(expected_components.items())),
            "five-role current parity component hashes are stale",
            errors,
        )

    canonical_field_map = {
        "immutable_sale_lots": "immutable_sale_lots",
        "buy_sources": "buy_sources",
        "qualifying_fill_allocations": "qualifying_fill_allocations",
        "active_recovery_sources": "active_recovery_sources",
        "independent_target_build_sources": "independent_target_build_sources",
        "active_recovery_allocations": "active_recovery_allocations",
        "current_terminal_closures": "terminal_closures",
        "terminal_withdrawal_events": "terminal_withdrawal_events",
        "historical_terminal_closures": "historical_terminal_closures",
        "immutable_terminal_withdrawal_history": "immutable_terminal_withdrawal_history",
    }
    for graph_field, canonical_field in canonical_field_map.items():
        if canonical_field in canonical:
            _require(
                canonical.get(canonical_field) == preimage.get(graph_field),
                f"five-role canonical projection differs from normalized graph for {graph_field}",
                errors,
            )

    # The arrays are the authority for the current release. A stale summary can
    # otherwise claim sold-lot coverage that no longer exists after a stop
    # replacement or fill, even when every underlying lot and source reconciles.
    _require(
        canonical.get("summary") == preimage.get("summary"),
        "five-role canonical summary differs from normalized graph",
        errors,
    )
    expected_summary_counts = {
        "buy_source_count": len(arrays["buy_sources"]),
        "qualifying_fill_allocation_count": len(arrays["qualifying_fill_allocations"]),
        "active_recovery_source_count": len(arrays["active_recovery_sources"]),
        "active_recovery_allocation_count": len(arrays["active_recovery_allocations"]),
        "terminal_closure_count": len(arrays["current_terminal_closures"]),
        "withdrawn_expired_terminal_event_count": len(arrays["terminal_withdrawal_events"]),
    }
    open_quantities = [
        _exact_nonnegative(row.get("remaining_open_quantity_exact"))
        for row in arrays["immutable_sale_lots"]
    ]
    economic_quantities = [
        _exact_nonnegative(row.get("economic_unrestored_quantity_exact"))
        for row in arrays["immutable_sale_lots"]
    ]
    active_quantities = [
        _exact_nonnegative(row.get("source_quantity_exact"))
        for row in arrays["active_recovery_sources"]
    ]
    active_economic_credit = [
        _exact_nonnegative(row.get("economic_restoration_credit_quantity_exact"))
        for row in arrays["active_recovery_sources"]
    ]
    _require(
        all(
            value is not None
            for values in (
                open_quantities,
                economic_quantities,
                active_quantities,
                active_economic_credit,
            )
            for value in values
        ),
        "five-role current summary source quantity is missing or invalid",
        errors,
    )
    if all(
        value is not None
        for values in (
            open_quantities,
            economic_quantities,
            active_quantities,
            active_economic_credit,
        )
        for value in values
    ):
        expected_summary_counts.update(
            {
                "open_sale_lot_count": sum(value > 0 for value in open_quantities),
                "economically_unrestored_sale_lot_count": sum(
                    value > 0 for value in economic_quantities
                ),
            }
        )
        expected_summary_quantities = {
            "open_sale_quantity_exact": sum(open_quantities, Decimal("0")),
            "economically_unrestored_quantity_exact": sum(
                economic_quantities, Decimal("0")
            ),
            "current_unfilled_active_source_quantity_exact": sum(
                active_quantities, Decimal("0")
            ),
            "current_unfilled_active_source_economic_credit_exact": sum(
                active_economic_credit, Decimal("0")
            ),
        }
    else:
        expected_summary_quantities = {}
    for role_name, summary in (
        ("normalized graph", preimage.get("summary")),
        ("canonical", canonical.get("summary")),
    ):
        _require(
            isinstance(summary, dict),
            f"five-role {role_name} current summary is missing",
            errors,
        )
        if not isinstance(summary, dict):
            continue
        for field, expected in expected_summary_counts.items():
            actual = summary.get(field)
            _require(
                isinstance(actual, int)
                and not isinstance(actual, bool)
                and actual == expected,
                f"five-role {role_name} current summary {field} differs from current rows",
                errors,
            )
        for field, expected in expected_summary_quantities.items():
            _require(
                _exact_nonnegative(summary.get(field)) == expected,
                f"five-role {role_name} current summary {field} differs from current rows",
                errors,
            )

    # The post-base counters describe a bounded seed chronology. Later durable
    # fills change the current rows, so the counters must carry their exact
    # historical window rather than appear to be current cumulative metrics.
    seed_history = preimage.get("post_base_transaction_history")
    seed_summary = preimage.get("summary")
    seed_metric_keys = (
        {
            key for key in seed_summary
            if key.startswith("post_base_") and key != "post_base_metrics_scope"
        }
        if isinstance(seed_summary, dict) else set()
    )
    seed_contract_version = preimage.get("post_base_scope_contract_version")
    _require(
        seed_contract_version is None
        or (isinstance(seed_contract_version, int)
            and not isinstance(seed_contract_version, bool)
            and seed_contract_version == 1),
        "five-role post-base scope contract version is invalid",
        errors,
    )
    scope_required = seed_contract_version == 1
    if scope_required:
        _require(
            bool(seed_metric_keys),
            "five-role post-base scope contract has no seed metrics",
            errors,
        )
        _require(
            isinstance(seed_history, list)
            and bool(seed_history)
            and all(isinstance(row, dict) for row in seed_history),
            "five-role post-base seed metrics lack bounded object history",
            errors,
        )
        if isinstance(seed_history, list) and seed_history and all(
            isinstance(row, dict) for row in seed_history
        ):
            _require(
                canonical.get("post_base_transaction_history") == seed_history,
                "five-role canonical post-base seed history differs from normalized graph",
                errors,
            )
            seed_dates = [
                _canonical_trade_date(row.get("trade_date")) for row in seed_history
            ]
            seed_sides = [str(row.get("side") or "").upper() for row in seed_history]
            _require(
                all(seed_dates) and all(side in {"BUY", "SELL"} for side in seed_sides),
                "five-role post-base seed history has invalid trade dates or sides",
                errors,
            )
            if all(seed_dates) and all(
                side in {"BUY", "SELL"} for side in seed_sides
            ):
                for field, side in (
                    ("post_base_buy_source_count", "BUY"),
                    ("post_base_sale_lot_count", "SELL"),
                ):
                    if field in seed_metric_keys:
                        actual = seed_summary.get(field)
                        expected = seed_sides.count(side)
                        _require(
                            isinstance(actual, int)
                            and not isinstance(actual, bool)
                            and actual == expected,
                            f"five-role historical seed {field} differs from bounded history",
                            errors,
                        )
                transition = preimage.get("source_transition_evidence")
                events = (
                    transition.get("durable_fill_events")
                    if isinstance(transition, dict) else None
                )
                _require(
                    isinstance(events, list)
                    and all(isinstance(event, dict) for event in events),
                    "five-role post-base later durable-fill events are invalid",
                    errors,
                )
                if isinstance(events, list) and all(
                    isinstance(event, dict) for event in events
                ):
                    event_dates = [
                        _canonical_trade_date(event.get("trade_date"))
                        for event in events
                    ]
                    _require(
                        all(event_dates),
                        "five-role post-base durable-fill trade date is invalid",
                        errors,
                    )
                    if all(event_dates):
                        cutoff = max(seed_dates)
                        expected_scope = {
                            "classification": "HISTORICAL_SEED_WINDOW_ONLY",
                            "first_trade_date": min(seed_dates),
                            "through_trade_date": cutoff,
                            "source_row_count": len(seed_history),
                            "source_set_sha256": _canonical_json_sha256(seed_history),
                            "later_durable_fill_transition_count": sum(
                                trade_date > cutoff for trade_date in event_dates
                            ),
                        }
                        _require(
                            isinstance(seed_summary, dict)
                            and seed_summary.get("post_base_metrics_scope") == expected_scope,
                            "five-role historical seed metrics scope is missing or stale",
                            errors,
                        )
    else:
        _require(
            not isinstance(seed_summary, dict)
            or "post_base_metrics_scope" not in seed_summary,
            "five-role post-base scope is missing its contract marker",
            errors,
        )

    lineages = _graph_rows(graph, "effective_lineages")
    lineage_by_id = {
        str(row.get("effective_lineage_id") or ""): row for row in lineages
    }
    _require(
        all(lineage_by_id) and len(lineage_by_id) == len(lineages),
        "five-role normalized graph lineage identity is missing or duplicated",
        errors,
    )

    lots = arrays["immutable_sale_lots"]
    lot_by_id = {str(row.get("sale_lot_id") or ""): row for row in lots}
    _require(
        all(lot_by_id) and len(lot_by_id) == len(lots),
        "five-role normalized graph sale-lot identity is missing or duplicated",
        errors,
    )
    for lot_id, lot in lot_by_id.items():
        lineage_id = str(lot.get("effective_lineage_id") or "")
        lineage = lineage_by_id.get(lineage_id)
        _require(
            lineage is not None
            and lot_id in [str(value) for value in lineage.get("sale_lot_ids", [])],
            f"five-role sale lot is missing from its lineage: {lot_id}",
            errors,
        )
        quantities = {
            field: _exact_nonnegative(lot.get(field))
            for field in (
                "normalized_sold_quantity_exact",
                "qualifying_filled_quantity_exact",
                "active_recovery_quantity_exact",
                "terminal_closure_quantity_exact",
                "remaining_open_quantity_exact",
                "economic_unrestored_quantity_exact",
            )
        }
        _require(
            all(value is not None for value in quantities.values()),
            f"five-role sale-lot quantity is invalid: {lot_id}",
            errors,
        )
        if all(value is not None for value in quantities.values()):
            sold = quantities["normalized_sold_quantity_exact"]
            filled = quantities["qualifying_filled_quantity_exact"]
            active = quantities["active_recovery_quantity_exact"]
            terminal = quantities["terminal_closure_quantity_exact"]
            remaining = quantities["remaining_open_quantity_exact"]
            economic = quantities["economic_unrestored_quantity_exact"]
            target_reduction = _exact_nonnegative(
                lot.get(
                    "explicit_current_target_reduction_quantity_exact",
                    lot.get("explicit_target_reduction_quantity_exact", "0"),
                )
            )
            assert sold is not None
            assert filled is not None
            assert active is not None
            assert terminal is not None
            assert remaining is not None
            assert economic is not None
            assert target_reduction is not None
            _require(
                sold == filled + active + terminal + remaining,
                f"five-role sale-lot accounting parity mismatch: {lot_id}",
                errors,
            )
            _require(
                economic == sold - filled - target_reduction - terminal,
                f"five-role sale-lot economic parity mismatch: {lot_id}",
                errors,
            )
            if "parity_delta_exact" in lot:
                _require(
                    _exact_decimal(lot.get("parity_delta_exact")) == 0,
                    f"five-role sale-lot parity delta is nonzero: {lot_id}",
                    errors,
                )

    for lot in lot_by_id.values():
        errors.extend(_validate_date_only_sale_lot(lot))

    buy_sources = arrays["buy_sources"]
    buy_by_id = {
        _source_id(row): row for row in buy_sources
    }
    _require(
        all(buy_by_id) and len(buy_by_id) == len(buy_sources),
        "five-role buy-source identity is missing or duplicated",
        errors,
    )
    fill_allocations = arrays["qualifying_fill_allocations"]
    fill_ids: set[str] = set()
    filled_by_source: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    filled_by_lot: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for allocation in fill_allocations:
        allocation_id = str(allocation.get("allocation_id") or "")
        source_id = _source_id(allocation)
        lot_id = str(allocation.get("sale_lot_id") or "")
        quantity = _exact_nonnegative(allocation.get("quantity_exact"))
        _require(
            bool(allocation_id) and allocation_id not in fill_ids,
            f"five-role fill allocation identity is missing or duplicated: {allocation_id}",
            errors,
        )
        fill_ids.add(allocation_id)
        _require(
            source_id in buy_by_id and lot_id in lot_by_id and quantity is not None,
            f"five-role fill allocation source, lot, or quantity is invalid: {allocation_id}",
            errors,
        )
        if source_id in buy_by_id and lot_id in lot_by_id and quantity is not None:
            source_lineage = buy_by_id[source_id].get("effective_lineage_id")
            lot_lineage = lot_by_id[lot_id].get("effective_lineage_id")
            _require(
                allocation.get("effective_lineage_id")
                == lot_lineage
                and source_lineage in (None, "", lot_lineage),
                f"five-role fill allocation lineage mismatch: {allocation_id}",
                errors,
            )
            filled_by_source[source_id] += quantity
            filled_by_lot[lot_id] += quantity
    for source_id, source in buy_by_id.items():
        exact_quantity_fields = (
            "source_quantity_exact",
            "allocated_recovery_quantity_exact",
            "non_recovery_quantity_exact",
            "unattributed_quantity_exact",
        )
        exact_quantities = {
            field: _exact_nonnegative(source.get(field))
            for field in exact_quantity_fields
        }
        exact_classifications_present = all(
            field in source and exact_quantities[field] is not None
            for field in exact_quantity_fields
        )
        total = exact_quantities["source_quantity_exact"]
        allocated = exact_quantities["allocated_recovery_quantity_exact"]
        non_recovery = exact_quantities["non_recovery_quantity_exact"]
        unattributed = exact_quantities["unattributed_quantity_exact"]
        semantic_classifications_valid = (
            exact_classifications_present
            and _buy_source_semantic_classifications_cover_quantities(
                source,
                allocated=allocated,
                non_recovery=non_recovery,
                unattributed=unattributed,
            )
        )
        is_independent = source.get("classification") == INDEPENDENT_TARGET_BUILD_CLASS
        if is_independent:
            _require(
                total is not None
                and total > 0
                and source.get("target_allocations") == []
                and _exact_decimal(source.get("planning_accounting_reservation_quantity_exact")) == 0
                and _exact_decimal(source.get("economic_restoration_credit_quantity_exact")) == 0
                and _exact_decimal(source.get("executed_recovery_credit_quantity_exact")) == 0
                and allocated == 0
                and filled_by_source[source_id] == 0
                and source.get("counts_for_factor_capacity_duplicate_risk") is True,
                f"five-role independent buy-source semantics are invalid: {source_id}",
                errors,
            )
        else:
            _require(
                exact_classifications_present,
                f"five-role buy-source exact quantity classifications are missing or invalid: {source_id}",
                errors,
            )
            _require(
                exact_classifications_present
                and total == allocated + non_recovery + unattributed,
                f"five-role buy-source quantity parity mismatch: {source_id}",
                errors,
            )
            _require(
                exact_classifications_present
                and not (
                    unattributed > 0
                    and (allocated > 0 or non_recovery > 0)
                ),
                f"five-role buy-source is both exactly classified and unattributed: {source_id}",
                errors,
            )
            _require(
                semantic_classifications_valid,
                f"five-role buy-source semantic classifications do not cover exact quantity buckets: {source_id}",
                errors,
            )
        _require(
            allocated is not None and filled_by_source[source_id] == allocated,
            f"five-role buy-source allocation parity mismatch: {source_id}",
            errors,
        )
    for lot_id, lot in lot_by_id.items():
        _require(
            filled_by_lot[lot_id]
            == _exact_nonnegative(lot.get("qualifying_filled_quantity_exact")),
            f"five-role filled lot parity mismatch: {lot_id}",
            errors,
        )

    active_sources = arrays["active_recovery_sources"]
    active_by_id = {
        _source_id(row): row
        for row in active_sources
    }
    _require(
        all(active_by_id) and len(active_by_id) == len(active_sources),
        "five-role active-source identity is missing or duplicated",
        errors,
    )
    active_allocations = arrays["active_recovery_allocations"]
    active_allocation_ids: set[str] = set()
    active_by_source: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    active_by_lot: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for allocation in active_allocations:
        allocation_id = str(allocation.get("allocation_id") or "")
        source_id = _source_id(allocation)
        lot_id = str(allocation.get("sale_lot_id") or "")
        quantity = _exact_nonnegative(allocation.get("quantity_exact"))
        _require(
            bool(allocation_id) and allocation_id not in active_allocation_ids,
            f"five-role active allocation identity is missing or duplicated: {allocation_id}",
            errors,
        )
        active_allocation_ids.add(allocation_id)
        _require(
            source_id in active_by_id and lot_id in lot_by_id and quantity is not None,
            f"five-role active allocation source, lot, or quantity is invalid: {allocation_id}",
            errors,
        )
        if source_id in active_by_id and lot_id in lot_by_id and quantity is not None:
            source = active_by_id[source_id]
            lineage = lot_by_id[lot_id].get("effective_lineage_id")
            _require(
                allocation.get("effective_lineage_id") == lineage
                and source.get("effective_lineage_id") in (None, "", lineage),
                f"five-role active allocation lineage mismatch: {allocation_id}",
                errors,
            )
            active_by_source[source_id] += quantity
            active_by_lot[lot_id] += quantity

    for source_id, source in active_by_id.items():
        total = _exact_nonnegative(source.get("source_quantity_exact"))
        allocated = _exact_nonnegative(source.get("allocated_recovery_quantity_exact"))
        unattributed = _exact_nonnegative(source.get("unattributed_quantity_exact", "0"))
        _require(
            source.get("classification") != INDEPENDENT_TARGET_BUILD_CLASS
            and None not in {total, allocated, unattributed}
            and total == allocated + unattributed
            and (
                (allocated == total and unattributed == 0)
                or (allocated == 0 and unattributed == total)
            ),
            f"five-role active-source quantity parity mismatch: {source_id}",
            errors,
        )
        _require(
            allocated is not None and active_by_source[source_id] == allocated,
            f"five-role active-source allocation parity mismatch: {source_id}",
            errors,
        )
        _require(
            "economic_restoration_credit_quantity_exact" in source
            and "executed_recovery_credit_quantity_exact" in source
            and _exact_decimal(
                source.get("economic_restoration_credit_quantity_exact")
            )
            == 0
            and _exact_decimal(source.get("executed_recovery_credit_quantity_exact"))
            == 0,
            f"five-role active unfilled source grants economic or executed credit: {source_id}",
            errors,
        )
    for lot_id, lot in lot_by_id.items():
        _require(
            active_by_lot[lot_id]
            == _exact_nonnegative(lot.get("active_recovery_quantity_exact")),
            f"five-role active lot parity mismatch: {lot_id}",
            errors,
        )

    independent_sources = arrays["independent_target_build_sources"]
    independent_by_id = {_source_id(row): row for row in independent_sources}
    _require(
        all(independent_by_id)
        and len(independent_by_id) == len(independent_sources),
        "five-role independent target-build source identity is missing or duplicated",
        errors,
    )
    for source_id, source in independent_by_id.items():
        _require(
            source.get("classification") == INDEPENDENT_TARGET_BUILD_CLASS
            and (_exact_nonnegative(source.get("source_quantity_exact")) or Decimal("0")) > 0
            and _exact_decimal(source.get("allocated_recovery_quantity_exact")) == 0
            and _exact_decimal(source.get("planning_accounting_reservation_quantity_exact")) == 0
            and _exact_decimal(source.get("sold_lot_allocation_antal", 0)) == 0
            and _exact_decimal(source.get("planning_credit_antal", 0)) == 0
            and _exact_decimal(source.get("fill_credit_antal", 0)) == 0
            and _exact_decimal(source.get("economic_restoration_credit_quantity_exact")) == 0
            and _exact_decimal(source.get("economic_restoration_credit_antal", 0)) == 0
            and _exact_decimal(source.get("executed_recovery_credit_quantity_exact")) == 0
            and _exact_decimal(source.get("executed_recovery_credit_antal", 0)) == 0
            and source.get("target_allocations") == []
            and source.get("counts_for_factor_capacity_duplicate_risk") is True
            and source_id not in active_by_id
            and source_id not in buy_by_id
            and source_id not in filled_by_source,
            f"five-role independent target-build semantics are invalid: {source_id}",
            errors,
        )
    graph_parity = graph.get("current_parity")
    _require(
        isinstance(graph_parity, dict),
        "five-role normalized graph current parity is missing",
        errors,
    )
    if isinstance(graph_parity, dict):
        recovery_quantity = sum(
            (_exact_nonnegative(row.get("source_quantity_exact")) or Decimal("0"))
            for row in active_sources
        )
        independent_quantity = sum(
            (_exact_nonnegative(row.get("source_quantity_exact")) or Decimal("0"))
            for row in independent_sources
        )
        _require(
            graph_parity.get("current_source_count")
            == len(active_sources) + len(independent_sources)
            and graph_parity.get("sold_lot_recovery_source_count") == len(active_sources),
            "five-role current source counts misclassify independent inventory",
            errors,
        )
        _require(
            _exact_nonnegative(graph_parity.get("current_source_quantity_antal"))
            == recovery_quantity + independent_quantity
            and _exact_nonnegative(
                graph_parity.get("sold_lot_recovery_source_quantity_antal")
            ) == recovery_quantity
            and graph_parity.get("independent_target_build_source_count")
            == len(independent_sources)
            and _exact_nonnegative(
                graph_parity.get("independent_target_build_source_quantity_antal")
            ) == independent_quantity,
            "five-role current source quantity totals misclassify independent inventory",
            errors,
        )
        target_parity_rows = graph_parity.get("independent_target_build_sources")
        expected_target_parity_rows = [
            {
                "source_id": source_id,
                "tenant_session_id": source.get("tenant_session_id"),
                "account_id": str(source.get("account_id") or ""),
                "orderbook_id": str(source.get("orderbook_id") or ""),
                "classification": INDEPENDENT_TARGET_BUILD_CLASS,
                "quantity_antal": _exact_nonnegative(source.get("source_quantity_exact")),
                "sold_lot_allocation_antal": Decimal("0"),
                "planning_credit_antal": Decimal("0"),
                "economic_restoration_credit_antal": Decimal("0"),
                "executed_recovery_credit_antal": Decimal("0"),
                "counts_for_factor_capacity_duplicate_risk": True,
                "target_allocations": [],
            }
            for source_id, source in sorted(
                independent_by_id.items(),
                key=lambda item: (
                    str(item[1].get("tenant_session_id") or ""),
                    str(item[1].get("account_id") or ""),
                    str(item[1].get("orderbook_id") or ""),
                    item[0],
                ),
            )
        ]
        _require(
            isinstance(target_parity_rows, list)
            and len(target_parity_rows) == len(expected_target_parity_rows)
            and all(isinstance(row, dict) for row in target_parity_rows)
            and [str(row.get("source_id") or "") for row in target_parity_rows]
            == [row["source_id"] for row in expected_target_parity_rows]
            and all(
                row.get("source_id") == expected["source_id"]
                and row.get("tenant_session_id") == expected["tenant_session_id"]
                and str(row.get("account_id") or "") == expected["account_id"]
                and str(row.get("orderbook_id") or "") == expected["orderbook_id"]
                and row.get("classification") == expected["classification"]
                and _exact_nonnegative(row.get("quantity_antal")) == expected["quantity_antal"]
                and _exact_decimal(row.get("sold_lot_allocation_antal")) == 0
                and _exact_decimal(row.get("planning_credit_antal")) == 0
                and _exact_decimal(row.get("economic_restoration_credit_antal")) == 0
                and _exact_decimal(row.get("executed_recovery_credit_antal")) == 0
                and row.get("counts_for_factor_capacity_duplicate_risk") is True
                and row.get("target_allocations") == []
                for row, expected in zip(target_parity_rows, expected_target_parity_rows)
            ),
            "five-role current parity independent target-build sources differ from graph",
            errors,
        )
        singleton = graph_parity.get("independent_target_build")
        _require(
            (len(independent_sources) == 1 and singleton == target_parity_rows[0])
            if isinstance(target_parity_rows, list) and len(target_parity_rows) == 1
            else singleton in (None, {}),
            "five-role legacy independent target-build singleton differs from current source array",
            errors,
        )

    current_closures = arrays["current_terminal_closures"]
    terminal_by_lot: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    current_decision_ids: set[str] = set()
    current_closure_keys: set[tuple[str, str]] = set()
    evaluated_at = _aware_datetime(graph.get("evaluated_at"))
    _require(evaluated_at is not None, "five-role trusted evaluation time is invalid", errors)
    for closure in current_closures:
        decision_id = str(closure.get("decision_id") or "")
        lot_id = str(closure.get("sale_lot_id") or "")
        closure_key = (decision_id, lot_id)
        quantity = _quantity_from_fields(
            closure,
            "quantity_exact",
            "closed_quantity_exact",
            "terminal_closure_quantity_exact",
            "canonical_terminal_closure_antal_exact",
            "terminal_closure_antal_exact",
        )
        _require(
            bool(decision_id)
            and closure_key not in current_closure_keys
            and lot_id in lot_by_id
            and quantity is not None,
            f"five-role current terminal closure identity or quantity is invalid: {closure_key}",
            errors,
        )
        current_closure_keys.add(closure_key)
        current_decision_ids.add(decision_id)
        expiry = _aware_datetime(closure.get("expires_at"))
        if evaluated_at is not None:
            _require(
                expiry is not None and expiry > evaluated_at,
                f"five-role expired terminal decision retains current credit: {decision_id}",
                errors,
            )
        _require(
            closure.get("contradiction_status") in (None, "NONE"),
            f"five-role contradicted terminal decision retains current credit: {decision_id}",
            errors,
        )
        if lot_id in lot_by_id and quantity is not None:
            terminal_by_lot[lot_id] += quantity
    for lot_id, lot in lot_by_id.items():
        _require(
            terminal_by_lot[lot_id]
            == _exact_nonnegative(lot.get("terminal_closure_quantity_exact")),
            f"five-role terminal lot parity mismatch: {lot_id}",
            errors,
        )

    historical = arrays["historical_terminal_closures"]
    historical_ids: set[tuple[str, str]] = set()
    for item in historical:
        original = item.get("original_terminal_closure")
        record = original if isinstance(original, dict) else item
        if item.get("withdrawal_event_id") or record.get("withdrawal_event_id"):
            _require(
                item.get("current_closure_credit") is False
                or record.get("current_closure_credit") is False,
                "five-role withdrawn terminal history still claims current credit",
                errors,
            )
        historical_ids.add(
            (
                str(record.get("decision_id") or ""),
                str(record.get("sale_lot_id") or ""),
            )
        )
    event_ids: set[str] = set()
    for event in arrays["terminal_withdrawal_events"]:
        event_id = str(event.get("event_id") or "")
        decision_id = str(event.get("decision_id") or "")
        lot_id = str(event.get("sale_lot_id") or "")
        prior = _exact_nonnegative(event.get("prior_current_credit_antal"))
        withdrawn = _exact_nonnegative(event.get("withdrawal_antal"))
        post = _exact_nonnegative(event.get("post_event_current_credit_antal"))
        expiry = _aware_datetime(event.get("expires_at"))
        _require(
            bool(event_id) and event_id not in event_ids,
            f"five-role terminal withdrawal event is missing or duplicated: {event_id}",
            errors,
        )
        event_ids.add(event_id)
        _require(
            prior is not None
            and withdrawn is not None
            and post == 0
            and prior == withdrawn
            and withdrawn > 0,
            f"five-role terminal withdrawal quantity mismatch: {event_id}",
            errors,
        )
        _require(
            event.get("historical_record_action") in {
                "PRESERVE_IMMUTABLY",
                "PRESERVE_ORIGINAL_OBJECT_IMMUTABLY",
            }
            and event.get("current_projection_action") == "REMOVE_CREDIT",
            f"five-role terminal withdrawal lifecycle action is invalid: {event_id}",
            errors,
        )
        if evaluated_at is not None:
            _require(
                expiry is not None and expiry <= evaluated_at,
                f"five-role terminal withdrawal was not elapsed at evaluation: {event_id}",
                errors,
            )
        _require(
            decision_id not in current_decision_ids
            and (decision_id, lot_id) not in current_closure_keys,
            f"five-role withdrawn terminal decision still has current credit: {event_id}",
            errors,
        )
        _require(
            any(
                historical_decision == decision_id
                and historical_lot == lot_id
                for historical_decision, historical_lot in historical_ids
            ),
            f"five-role withdrawn terminal history is missing: {event_id}",
            errors,
        )
        _require(
            any(
                str(item.get("event_id") or "") == event_id
                and str(item.get("decision_id") or "") == decision_id
                and str(item.get("sale_lot_id") or "") == lot_id
                and _exact_decimal(item.get("current_credit_antal")) == 0
                and _exact_nonnegative(item.get("withdrawal_antal")) == withdrawn
                and item.get("historical_record_action") == "PRESERVE_IMMUTABLY"
                and item.get("current_projection_action") == "REMOVE_CREDIT"
                for item in arrays["immutable_terminal_withdrawal_history"]
            ),
            f"five-role immutable terminal withdrawal history is missing: {event_id}",
            errors,
        )
    withdrawal_events_by_id = {
        str(event.get("event_id") or ""): event
        for event in arrays["terminal_withdrawal_events"]
    }
    for lot_id, lot in lot_by_id.items():
        # Older graphs omit this optional reverse index. When present, it must
        # identify this exact sold lot, not merely another lot of the ticker.
        references = lot.get("withdrawal_event_ids", [])
        valid_references = (
            isinstance(references, list)
            and all(isinstance(value, str) and bool(value.strip()) for value in references)
            and len(references) == len(set(references))
        )
        _require(
            valid_references,
            f"five-role lot withdrawal references are malformed or duplicated: {lot_id}",
            errors,
        )

        def matches_exact_lot(event: dict[str, Any]) -> bool:
            return str(event.get("sale_lot_id") or "") == lot_id and all(
                str(event.get(field) or "") == str(lot.get(field) or "")
                for field in (
                    "tenant_session_id", "account_id", "orderbook_id",
                    "recovery_cycle_id", "sale_transaction_id", "sale_timestamp",
                )
                if lot.get(field) not in (None, "")
            )

        if valid_references:
            for event_id in references:
                event = withdrawal_events_by_id.get(event_id)
                _require(
                    event is not None and matches_exact_lot(event),
                    f"five-role lot withdrawal reference is unknown or belongs to a different exact lot: {lot_id}/{event_id}",
                    errors,
                )
        if lot.get("current_terminal_credit_state") == "WITHDRAWN_EXPIRED_HISTORY_RETAINED":
            _require(
                any(matches_exact_lot(event) for event in withdrawal_events_by_id.values()),
                f"five-role withdrawn lot credit state has no same-lot withdrawal event: {lot_id}",
                errors,
            )

    terminal_summary = (
        graph_parity.get("terminal_withdrawal")
        if isinstance(graph_parity, dict)
        else None
    )
    events = arrays["terminal_withdrawal_events"]
    total_withdrawn = sum(
        (
            _exact_nonnegative(event.get("withdrawal_antal")) or Decimal("0")
            for event in events
        ),
        Decimal("0"),
    )
    _require(
        isinstance(terminal_summary, dict)
        and terminal_summary.get("event_count") == len(events)
        and terminal_summary.get("sale_lot_count")
        == len({str(event.get("sale_lot_id") or "") for event in events})
        and _exact_nonnegative(terminal_summary.get("withdrawal_antal"))
        == total_withdrawn
        and _exact_decimal(terminal_summary.get("current_credit_antal")) == 0
        and terminal_summary.get("event_set_sha256")
        == _canonical_json_sha256(events)
        and terminal_summary.get("history_preserved") is True
        and terminal_summary.get("expired_credit_removed") is True,
        "five-role terminal withdrawal parity summary is stale",
        errors,
    )
    return errors


def _five_role_path_attempt_reason_code(value: Any) -> bool:
    text = str(value or "")
    return (
        bool(text)
        and text == text.upper()
        and all(character.isalnum() or character == "_" for character in text)
    )


def _validate_five_role_fail_closed_path_evidence(
    graph: dict[str, Any],
    path_row: dict[str, Any],
    *,
    lot_id: str,
    tenant: str,
    account_id: str,
    orderbook_id: str,
    sale_transaction_id: str,
    path_state: str,
    invalid_surfaces: set[str],
    errors: list[str],
) -> set[str]:
    """Validate immutable evidence-attempt records without granting path credit."""

    evidence = path_row.get("fail_closed_evidence")
    expected_evidence_fields = {
        "schema_version",
        "state",
        "immutable",
        "attempts",
        "attempt_set_sha256",
        "governance_credit",
    }
    _require(
        isinstance(evidence, dict)
        and set(evidence) == expected_evidence_fields
        and evidence.get("schema_version") == 1
        and evidence.get("state") == path_state
        and evidence.get("immutable") is True,
        f"five-role fail-closed path evidence envelope is invalid: {lot_id}",
        errors,
    )
    if not isinstance(evidence, dict):
        return set()

    credit = evidence.get("governance_credit")
    _require(
        isinstance(credit, dict)
        and set(credit) == set(FIVE_ROLE_FAIL_CLOSED_PATH_CREDIT_FIELDS)
        and all(
            _exact_decimal(credit.get(field)) == 0
            for field in FIVE_ROLE_FAIL_CLOSED_PATH_CREDIT_FIELDS
        ),
        f"five-role fail-closed path grants planning/accounting/executed/economic credit: {lot_id}",
        errors,
    )
    for field in (
        *FIVE_ROLE_FAIL_CLOSED_PATH_CREDIT_FIELDS,
        "current_planning_credit_quantity",
        "current_accounting_credit_quantity",
        "current_executed_recovery_credit_quantity",
        "current_economic_restoration_credit_quantity",
        "unfilled_reservation_economic_credit_quantity_exact",
    ):
        if field in path_row:
            _require(
                _exact_decimal(path_row.get(field)) == 0,
                f"five-role fail-closed path grants {field}: {lot_id}",
                errors,
            )

    attempts = evidence.get("attempts")
    _require(
        isinstance(attempts, list) and bool(attempts),
        f"five-role fail-closed path evidence attempts are missing: {lot_id}",
        errors,
    )
    if not isinstance(attempts, list):
        return set()
    _require(
        evidence.get("attempt_set_sha256") == _canonical_json_sha256(attempts),
        f"five-role fail-closed path attempt-set digest is invalid: {lot_id}",
        errors,
    )
    _require(
        bool(invalid_surfaces),
        f"five-role fail-closed path has no unavailable evidence surface: {lot_id}",
        errors,
    )

    evaluated_at = _aware_datetime(graph.get("evaluated_at"))
    source_role_counts = Counter(
        str(binding.get("role") or "")
        for binding in graph.get("source_bindings", [])
        if isinstance(binding, dict) and str(binding.get("role") or "")
    )
    native_scope_by_role = {
        str(binding.get("binding_role") or ""): (
            str(binding.get("tenant_session_id") or ""),
            str(binding.get("account_id") or ""),
        )
        for binding in graph.get("native_mcp_account_bindings", [])
        if isinstance(binding, dict) and str(binding.get("binding_role") or "")
    }
    observed_surfaces: set[str] = set()
    attempt_ids: set[str] = set()
    attempt_order: list[tuple[float, str]] = []
    expected_attempt_fields = {
        "attempt_id",
        "attempted_at",
        "evidence_surfaces",
        "method",
        "outcome",
        "reason_code",
        "tenant_session_id",
        "account_id",
        "orderbook_id",
        "sale_lot_id",
        "sale_transaction_id",
        "source_binding_roles",
        "completion_eligible",
        "attempt_record_sha256",
    }
    for index, attempt in enumerate(attempts):
        label = f"{lot_id}/{index}"
        _require(
            isinstance(attempt, dict) and set(attempt) == expected_attempt_fields,
            f"five-role fail-closed path attempt shape is invalid: {label}",
            errors,
        )
        if not isinstance(attempt, dict):
            continue
        attempt_id = str(attempt.get("attempt_id") or "")
        attempted_at = _aware_datetime(attempt.get("attempted_at"))
        surfaces = attempt.get("evidence_surfaces")
        bound_roles = attempt.get("source_binding_roles")
        attempt_preimage = dict(attempt)
        attempt_digest = attempt_preimage.pop("attempt_record_sha256", None)
        _require(
            bool(attempt_id) and attempt_id not in attempt_ids,
            f"five-role fail-closed path attempt identity is missing or duplicated: {label}",
            errors,
        )
        attempt_ids.add(attempt_id)
        _require(
            attempted_at is not None
            and evaluated_at is not None
            and attempted_at <= evaluated_at,
            f"five-role fail-closed path attempt time is invalid: {label}",
            errors,
        )
        if attempted_at is not None:
            attempt_order.append((attempted_at.timestamp(), attempt_id))
        surfaces_valid = (
            isinstance(surfaces, list)
            and bool(surfaces)
            and surfaces == sorted(set(map(str, surfaces)))
            and set(map(str, surfaces)) <= FIVE_ROLE_PATH_EVIDENCE_SURFACES
        )
        _require(
            surfaces_valid,
            f"five-role fail-closed path attempt surfaces are invalid: {label}",
            errors,
        )
        if surfaces_valid:
            observed_surfaces.update(map(str, surfaces))
        _require(
            bool(str(attempt.get("method") or "").strip())
            and attempt.get("outcome") in FIVE_ROLE_FAIL_CLOSED_ATTEMPT_OUTCOMES
            and _five_role_path_attempt_reason_code(attempt.get("reason_code")),
            f"five-role fail-closed path attempt outcome is invalid: {label}",
            errors,
        )
        _require(
            attempt.get("tenant_session_id") == tenant
            and str(attempt.get("account_id") or "") == account_id
            and str(attempt.get("orderbook_id") or "") == orderbook_id
            and str(attempt.get("sale_lot_id") or "") == lot_id
            and str(attempt.get("sale_transaction_id") or "")
            == sale_transaction_id,
            f"five-role fail-closed path attempt scope is invalid: {label}",
            errors,
        )
        bound_role_names = (
            list(map(str, bound_roles)) if isinstance(bound_roles, list) else []
        )
        matching_native_roles = {
            role
            for role in bound_role_names
            if native_scope_by_role.get(role) == (tenant, account_id)
        }
        foreign_native_roles = {
            role
            for role in bound_role_names
            if role in native_scope_by_role
            and native_scope_by_role[role] != (tenant, account_id)
        }
        _require(
            bool(bound_role_names)
            and bound_role_names == sorted(set(bound_role_names))
            and all(source_role_counts.get(role) == 1 for role in bound_role_names)
            and bool(matching_native_roles)
            and not foreign_native_roles,
            f"five-role fail-closed path attempt source binding is invalid: {label}",
            errors,
        )
        _require(
            attempt.get("completion_eligible") is False,
            f"five-role fail-closed path attempt claims completion eligibility: {label}",
            errors,
        )
        _require(
            _is_sha256(attempt_digest)
            and attempt_digest == _canonical_json_sha256(attempt_preimage),
            f"five-role fail-closed path attempt digest is invalid: {label}",
            errors,
        )
    _require(
        observed_surfaces == invalid_surfaces,
        f"five-role fail-closed path attempt coverage differs from unavailable surfaces: {lot_id}",
        errors,
    )
    _require(
        len(attempt_order) == len(attempts)
        and attempt_order == sorted(attempt_order),
        f"five-role fail-closed path attempt order is not canonical: {lot_id}",
        errors,
    )
    return attempt_ids


def _validate_schema_two_path_lineage(
    graph: dict[str, Any], path_payload: dict[str, Any]
) -> list[str]:
    errors: list[str] = []
    _require(
        path_payload.get("artifact") == "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE"
        and path_payload.get("schema_version") == 2,
        "five-role path must use schema 2",
        errors,
    )
    preimage = graph.get("normalized_graph_preimage")
    if not isinstance(preimage, dict):
        return errors + ["five-role normalized graph preimage is missing"]
    canonical_lots = {
        str(row.get("sale_lot_id") or ""): row
        for row in preimage.get("immutable_sale_lots", [])
        if isinstance(row, dict)
    }
    lineages = {
        str(row.get("effective_lineage_id") or ""): row
        for row in preimage.get("effective_lineages", [])
        if isinstance(row, dict)
    }
    path_value = path_payload.get("lots")
    _require(isinstance(path_value, list), "five-role schema-2 path lots are missing", errors)
    path_lots = [row for row in path_value if isinstance(row, dict)] if isinstance(path_value, list) else []
    if isinstance(path_value, list):
        _require(
            len(path_lots) == len(path_value),
            "five-role schema-2 path contains a non-object lot",
            errors,
        )
    path_by_id = {str(row.get("sale_lot_id") or ""): row for row in path_lots}
    _require(
        all(path_by_id) and len(path_by_id) == len(path_lots),
        "five-role schema-2 path lot identity is missing or duplicated",
        errors,
    )

    accounting_open_ids = sorted(
        lot_id
        for lot_id, lot in canonical_lots.items()
        if (_exact_nonnegative(lot.get("remaining_open_quantity_exact")) or Decimal("0")) > 0
    )
    economic_open_ids = sorted(
        lot_id
        for lot_id, lot in canonical_lots.items()
        if (_exact_nonnegative(lot.get("economic_unrestored_quantity_exact")) or Decimal("0")) > 0
    )
    required_path_ids = set(accounting_open_ids) | set(economic_open_ids)
    _require(
        set(path_by_id) == required_path_ids,
        "five-role schema-2 path does not equal the current open canonical lot set",
        errors,
    )
    if "current_accounting_open_lot_ids" in path_payload:
        _require(
            sorted(map(str, path_payload.get("current_accounting_open_lot_ids", [])))
            == accounting_open_ids,
            "five-role schema-2 accounting-open lot set mismatch",
            errors,
        )
    if "current_economically_unrestored_lot_ids" in path_payload:
        _require(
            sorted(
                map(str, path_payload.get("current_economically_unrestored_lot_ids", []))
            )
            == economic_open_ids,
            "five-role schema-2 economically-unrestored lot set mismatch",
            errors,
        )

    required_global_blockers: set[str] = set()
    global_attempt_ids: set[str] = set()
    for lot_id in required_path_ids:
        path_row = path_by_id.get(lot_id)
        canonical = canonical_lots[lot_id]
        if not isinstance(path_row, dict):
            continue
        lineage_id = str(canonical.get("effective_lineage_id") or "")
        lineage = lineages.get(lineage_id)
        _require(
            path_row.get("effective_lineage_id") == lineage_id
            and lineage is not None
            and lot_id in [str(value) for value in lineage.get("sale_lot_ids", [])],
            f"five-role schema-2 path lineage mismatch: {lot_id}",
            errors,
        )
        for field in (
            "tenant_session_id",
            "account_id",
            "orderbook_id",
            "recovery_cycle_id",
            "sale_transaction_id",
            "sale_timestamp",
            "normalized_sold_quantity_exact",
            "qualifying_filled_quantity_exact",
            "economic_unrestored_quantity_exact",
        ):
            _require(
                str(path_row.get(field)) == str(canonical.get(field)),
                f"five-role schema-2 path {field} mismatch: {lot_id}",
                errors,
            )
        _require(
            _exact_nonnegative(path_row.get("active_unfilled_reservation_quantity_exact"))
            == _exact_nonnegative(canonical.get("active_recovery_quantity_exact")),
            f"five-role schema-2 path active quantity mismatch: {lot_id}",
            errors,
        )
        _require(
            _exact_nonnegative(path_row.get("terminal_current_credit_quantity_exact"))
            == _exact_nonnegative(canonical.get("terminal_closure_quantity_exact")),
            f"five-role schema-2 path terminal quantity mismatch: {lot_id}",
            errors,
        )

        tenant = str(canonical.get("tenant_session_id") or "")
        account_id = str(canonical.get("account_id") or "")
        orderbook_id = str(canonical.get("orderbook_id") or "")
        sale_transaction_id = str(canonical.get("sale_transaction_id") or "")
        strict_status = str(path_row.get("strict_schema2_status") or "")
        blockers = path_row.get("blocker_codes")
        path_state = str(path_row.get("path_governance_state") or strict_status)
        date_only = canonical.get("sale_timestamp_precision") == "BROKER_DATE_ONLY"
        if date_only:
            _require(
                strict_status == path_state == "PATH_EVIDENCE_INCOMPLETE"
                and path_row.get("sale_timestamp_precision") == "BROKER_DATE_ONLY"
                and path_row.get("date_only_evidence") == canonical.get("date_only_evidence")
                and path_row.get("exclusive_post_sale_start") in (None, "")
                and (not isinstance(path_row.get("path_boundary"), dict)
                     or path_row["path_boundary"].get("start_exclusive") in (None, "")),
                f"date-only sale path must preserve precision and remain incomplete: {lot_id}", errors,
            )
        fail_closed = path_state in FIVE_ROLE_FAIL_CLOSED_PATH_STATES
        _require(
            bool(strict_status) and isinstance(blockers, list),
            f"five-role schema-2 path status is missing: {lot_id}",
            errors,
        )
        if fail_closed:
            _require(
                strict_status == path_state
                and isinstance(blockers, list)
                and blockers == sorted(set(map(str, blockers)))
                and all(isinstance(code, str) and code for code in blockers)
                and path_state in blockers
                and "PATH_EVIDENCE_INCOMPLETE" in blockers,
                f"five-role fail-closed path state/blockers are inconsistent: {lot_id}",
                errors,
            )
        invalid_surfaces: set[str] = set()
        chronology = path_row.get("raw_transaction_chronology")
        chronology_complete = (
            isinstance(chronology, dict)
            and chronology.get("tool") == "avanza_instrument_transactions"
            and chronology.get("exact_account_scope") is True
            and chronology.get("tenant_session_id") == tenant
            and str(chronology.get("account_id") or "") == account_id
            and str(chronology.get("orderbook_id") or "") == orderbook_id
            and chronology.get("sale_transaction_ids") == [sale_transaction_id]
            and chronology.get("complete") is True
            and chronology.get("truncation_risk") is False
            and _is_sha256(chronology.get("raw_payload_sha256"))
        )
        if not chronology_complete:
            invalid_surfaces.add("RAW_TRANSACTION_CHRONOLOGY")
        if not fail_closed:
            _require(
                chronology_complete,
                f"five-role schema-2 raw chronology is incomplete: {lot_id}",
                errors,
            )

        order_stop = path_row.get("active_order_stop_evidence")
        order_stop_complete = (
            isinstance(order_stop, dict)
            and order_stop.get("order_tool") == "avanza_instrument_open_orders"
            and order_stop.get("stop_tool") == "avanza_instrument_stoplosses"
            and order_stop.get("tenant_session_id") == tenant
            and str(order_stop.get("account_id") or "") == account_id
            and str(order_stop.get("orderbook_id") or "") == orderbook_id
            and isinstance(order_stop.get("active_order_source_ids"), list)
            and isinstance(order_stop.get("active_stop_source_ids"), list)
            and len(order_stop.get("active_order_source_ids", []))
            == len(set(map(str, order_stop.get("active_order_source_ids", []))))
            and len(order_stop.get("active_stop_source_ids", []))
            == len(set(map(str, order_stop.get("active_stop_source_ids", []))))
            and order_stop.get("complete") is True
            and _is_sha256(order_stop.get("order_payload_sha256"))
            and _is_sha256(order_stop.get("stop_payload_sha256"))
        )
        if not order_stop_complete:
            invalid_surfaces.add("ACTIVE_ORDER_STOP_EVIDENCE")
        if not fail_closed:
            _require(
                order_stop_complete,
                f"five-role schema-2 active order/stop evidence is incomplete: {lot_id}",
                errors,
            )

        chart = path_row.get("native_chart_evidence")
        chart_complete = (
            isinstance(chart, dict)
            and chart.get("tool") == "avanza_instrument_chart"
            and chart.get("tenant_session_id") == tenant
            and str(chart.get("account_id") or "") == account_id
            and str(chart.get("orderbook_id") or "") == orderbook_id
            and chart.get("resolution") == "DAY"
            and isinstance(chart.get("point_count"), int)
            and chart.get("point_count") > 0
            and chart.get("truncation_risk") is False
            and _is_sha256(chart.get("chart_payload_sha256"))
            and _is_sha256(chart.get("chart_point_set_sha256"))
        )
        if not chart_complete:
            invalid_surfaces.add("NATIVE_CHART_EVIDENCE")
        if not fail_closed:
            _require(
                chart_complete,
                f"five-role schema-2 native chart evidence is incomplete: {lot_id}",
                errors,
            )

        calendar = path_row.get("exchange_calendar")
        expected_sessions = path_row.get("expected_session_dates")
        observed_sessions = path_row.get("observed_session_dates")
        calendar_complete = (
            isinstance(calendar, dict)
            and bool(str(calendar.get("calendar_id") or ""))
            and bool(str(calendar.get("timezone") or ""))
            and calendar.get("expected_session_dates") == expected_sessions
            and calendar.get("observed_session_dates") == observed_sessions
            and calendar.get("missing_session_dates") == []
            and calendar.get("unexpected_session_dates") == []
            and isinstance(calendar.get("early_close_dates"), list)
            and isinstance(calendar.get("halt_dates"), list)
            and _is_sha256(calendar.get("calendar_payload_sha256"))
        )
        if not calendar_complete:
            invalid_surfaces.add("EXCHANGE_CALENDAR")
        if not fail_closed:
            _require(
                calendar_complete,
                f"five-role schema-2 exchange calendar is incomplete: {lot_id}",
                errors,
            )

        adjustment = path_row.get("adjustment_corporate_action_basis")
        adjustment_complete = (
            isinstance(adjustment, dict)
            and adjustment.get("status")
            in {"NO_ADJUSTMENT_REQUIRED", "ADJUSTED_WITH_EXACT_BASIS"}
            and adjustment.get("corporate_action_status")
            in {"NONE", "APPLIED_WITH_EXACT_EVENT_IDS"}
            and (_exact_decimal(adjustment.get("quantity_normalization_factor")) or Decimal("0"))
            > 0
            and (_exact_decimal(adjustment.get("price_adjustment_factor")) or Decimal("0"))
            > 0
            and isinstance(adjustment.get("corporate_action_event_ids"), list)
            and _is_sha256(adjustment.get("basis_payload_sha256"))
        )
        if not adjustment_complete:
            invalid_surfaces.add("ADJUSTMENT_CORPORATE_ACTION_BASIS")
        if not fail_closed:
            _require(
                adjustment_complete,
                f"five-role schema-2 adjustment/corporate-action basis is incomplete: {lot_id}",
                errors,
            )

        boundary = path_row.get("path_boundary")
        boundary_complete = (
            not date_only
            and isinstance(boundary, dict)
            and boundary.get("start_exclusive") == canonical.get("sale_timestamp")
            and boundary.get("exclusive") is True
            and boundary.get("sale_session_observations_included") is False
            and bool(str(boundary.get("end_inclusive") or ""))
            and _is_sha256(boundary.get("boundary_payload_sha256"))
        )
        if not boundary_complete:
            invalid_surfaces.add("PATH_BOUNDARY")
        if not fail_closed:
            _require(
                boundary_complete,
                f"five-role schema-2 exclusive path boundary is invalid: {lot_id}",
                errors,
            )

        session_coverage = path_row.get("session_coverage")
        session_coverage_complete = (
            isinstance(session_coverage, dict)
            and session_coverage.get("expected_session_dates") == expected_sessions
            and session_coverage.get("observed_session_dates") == observed_sessions
            and session_coverage.get("missing_session_dates") == []
            and session_coverage.get("unexpected_session_dates") == []
            and session_coverage.get("gap_explanations") == []
            and session_coverage.get("truncation_risk") is False
            and session_coverage.get("complete") is True
        )
        if not session_coverage_complete:
            invalid_surfaces.add("SESSION_COVERAGE")
        if not fail_closed:
            _require(
                session_coverage_complete,
                f"five-role schema-2 session/gap/truncation coverage is incomplete: {lot_id}",
                errors,
            )

        price_path = path_row.get("price_path")
        sale_marker = (
            _exact_decimal(price_path.get("sale_marker"))
            if isinstance(price_path, dict)
            else None
        )
        path_low = (
            _exact_decimal(price_path.get("post_sale_low"))
            if isinstance(price_path, dict)
            else None
        )
        max_drop = (
            _exact_decimal(price_path.get("maximum_drop_below_sale_percent"))
            if isinstance(price_path, dict)
            else None
        )
        completed_close = (
            _exact_decimal(price_path.get("completed_close"))
            if isinstance(price_path, dict)
            else None
        )
        current_price = (
            _exact_decimal(price_path.get("current_price"))
            if isinstance(price_path, dict)
            else None
        )
        expected_drop = (
            ((sale_marker - path_low) / sale_marker * Decimal("100"))
            if sale_marker is not None
            and path_low is not None
            and sale_marker > 0
            else None
        )
        price_path_complete = (
            isinstance(price_path, dict)
            and sale_marker is not None
            and path_low is not None
            and max_drop is not None
            and completed_close is not None
            and current_price is not None
            and sale_marker > 0
            and path_low >= 0
            and completed_close >= 0
            and current_price >= 0
            and expected_drop is not None
            and abs(max_drop - expected_drop) <= Decimal("0.0001")
            and bool(str(price_path.get("post_sale_low_at") or ""))
            and bool(str(price_path.get("completed_close_at") or ""))
            and bool(str(price_path.get("current_price_as_of") or ""))
            and price_path.get("values_are_separate_observations") is True
        )
        if not price_path_complete:
            invalid_surfaces.add("PRICE_PATH")
        if not fail_closed:
            _require(
                price_path_complete,
                f"five-role schema-2 low/drop/close/current evidence is invalid: {lot_id}",
                errors,
            )

        alarm = path_row.get("first_8pct_review_alarm")
        crossed_alarm = max_drop is not None and max_drop >= Decimal("8")
        alarm_complete = (
            price_path_complete
            and isinstance(alarm, dict)
            and _exact_decimal(alarm.get("threshold_drop_percent")) == Decimal("8")
            and alarm.get("crossed") is crossed_alarm
            and alarm.get("review_alarm_only") is True
            and alarm.get("creates_order_stage") is False
            and (
                not crossed_alarm
                or bool(alarm.get("first_crossing_at"))
            )
        )
        if not alarm_complete:
            invalid_surfaces.add("FIRST_8PCT_REVIEW_ALARM")
        if not fail_closed:
            _require(
                alarm_complete,
                f"five-role schema-2 first 8 percent alarm is invalid: {lot_id}",
                errors,
            )
        stages = path_row.get("recorded_stages")
        stages_complete = (
            isinstance(stages, list)
            and all(isinstance(stage, dict) for stage in stages)
        )
        if not stages_complete:
            invalid_surfaces.add("RECORDED_STAGE_SERVICE")
        if not fail_closed:
            _require(
                stages_complete,
                f"five-role schema-2 recorded stages are missing: {lot_id}",
                errors,
            )
        missed_stage = False
        stage_ids: set[str] = set()
        if isinstance(stages, list):
            for stage in stages:
                if not isinstance(stage, dict):
                    continue
                stage_id = str(stage.get("stage_id") or "")
                crossed = stage.get("crossed")
                service = stage.get("service_at_crossing")
                service_status = (
                    str(service.get("status") or "")
                    if isinstance(service, dict)
                    else ""
                )
                stage_complete = (
                    bool(stage_id)
                    and stage_id not in stage_ids
                    and (_exact_decimal(stage.get("threshold_drop_percent")) or Decimal("0"))
                    > 0
                    and (_exact_nonnegative(stage.get("quantity_exact")) or Decimal("0"))
                    > 0
                    and isinstance(crossed, bool)
                    and isinstance(service, dict)
                    and (
                        (not crossed and service_status == "NOT_CROSSED")
                        or (
                            crossed
                            and bool(stage.get("first_crossing_at"))
                            and service_status
                            in {
                                "FILLED_AT_OR_BEFORE_CROSSING",
                                "VALID_ACTIVE_SAME_SALE_ROW_AT_CROSSING",
                                "MISSED_UNSERVED_CROSSING",
                            }
                        )
                    )
                )
                if not stage_complete:
                    invalid_surfaces.add("RECORDED_STAGE_SERVICE")
                if not fail_closed:
                    _require(
                        stage_complete,
                        f"five-role schema-2 stage crossing/service evidence is invalid: {lot_id}/{stage_id}",
                        errors,
                    )
                stage_ids.add(stage_id)
                if (
                    stage_complete
                    and crossed
                    and service_status == "MISSED_UNSERVED_CROSSING"
                ):
                    missed_stage = True
        if missed_stage:
            _require(
                path_state == "REPAIR_REQUIRED_MISSED_PATH"
                and isinstance(blockers, list)
                and "REPAIR_REQUIRED_MISSED_PATH" in blockers,
                f"five-role schema-2 missed stage is not fail-closed: {lot_id}",
                errors,
            )
        if fail_closed:
            required_global_blockers.update(map(str, blockers or []))
            _require(
                bool(blockers)
                and _exact_decimal(
                    path_row.get("unfilled_reservation_economic_credit_quantity_exact")
                )
                == 0,
                f"five-role fail-closed path state grants credit: {lot_id}",
                errors,
            )
            if path_state == "REPAIR_REQUIRED_MISSED_PATH":
                _require(
                    missed_stage,
                    f"five-role repair-required path has no exact missed stage: {lot_id}",
                    errors,
                )
            row_attempt_ids = _validate_five_role_fail_closed_path_evidence(
                graph,
                path_row,
                lot_id=lot_id,
                tenant=tenant,
                account_id=account_id,
                orderbook_id=orderbook_id,
                sale_transaction_id=sale_transaction_id,
                path_state=path_state,
                invalid_surfaces=invalid_surfaces,
                errors=errors,
            )
            _require(
                not global_attempt_ids.intersection(row_attempt_ids),
                f"five-role fail-closed path attempt identity is duplicated across lots: {lot_id}",
                errors,
            )
            global_attempt_ids.update(row_attempt_ids)
            continue
        _require(
            "fail_closed_evidence" not in path_row,
            f"five-role complete path contains fail-closed evidence: {lot_id}",
            errors,
        )
        _require(
            strict_status == "COMPLETE" and blockers == [],
            f"five-role schema-2 path has an unrecognized completion state: {lot_id}",
            errors,
        )
        _require(
            isinstance(expected_sessions, list)
            and isinstance(observed_sessions, list)
            and expected_sessions == observed_sessions,
            f"five-role schema-2 path session continuity mismatch: {lot_id}",
            errors,
        )
    graph_blockers = set(map(str, graph.get("completion_blocker_codes", [])))
    path_blocker_value = path_payload.get("completion_blocker_codes")
    path_blockers = (
        set(map(str, path_blocker_value))
        if isinstance(path_blocker_value, list)
        else set()
    )
    _require(
        isinstance(path_blocker_value, list)
        and path_blocker_value == sorted(path_blockers)
        and path_blockers == required_global_blockers,
        "five-role path completion blockers differ from the exact row-level union",
        errors,
    )
    _require(
        required_global_blockers <= graph_blockers,
        "five-role fail-closed path state is missing from global completion blockers",
        errors,
    )
    return errors


def validate_five_role_governance_publication(
    pinned: dict[str, Any],
    *,
    expected_release_id: str | None = None,
) -> list[str]:
    """Validate one immutable schema-two release returned by the pinned reader."""

    errors, roles, graph = _validate_five_role_envelope(
        pinned,
        expected_release_id=expected_release_id,
    )
    if graph is None or set(roles) != set(FIVE_ROLE_SPECS):
        return errors
    receipt = pinned.get("receipt")
    if not isinstance(receipt, dict):
        return errors
    errors.extend(
        _validate_normalized_graph_source_parity(
            graph,
            roles["canonical"],
            receipt,
        )
    )
    errors.extend(_validate_five_role_native_generation(graph, receipt))
    errors.extend(_validate_five_role_native_account_bundles(graph, receipt))
    errors.extend(_validate_five_role_current_source_transitions(graph, receipt))
    errors.extend(_validate_absent_source_retirements(graph))
    errors.extend(_validate_five_role_semantic_projections(graph, roles, receipt))
    errors.extend(_validate_five_role_semantic_rows(graph, roles, receipt))
    validate_pinned_sell_assessment(roles["dynamic"], errors)
    errors.extend(_validate_schema_two_path_lineage(graph, roles["path"]))
    return errors


def validate_five_role_cas_readback(
    publication_result: dict[str, Any],
    pinned: dict[str, Any],
) -> list[str]:
    """Require a committed CAS result to match a fresh pinned-reader readback."""

    errors: list[str] = []
    if isinstance(publication_result.get("publication"), dict):
        publication_result = publication_result["publication"]
    release_id = str(publication_result.get("release_id") or "")
    expected = publication_result.get("expected_current_release_id")
    previous = publication_result.get("previous_release_id")
    _require(
        publication_result.get("readback_status") == "COMMITTED",
        "five-role CAS publication did not finish with committed readback",
        errors,
    )
    _require(
        _is_sha256(release_id) and pinned.get("release_id") == release_id,
        "five-role CAS result and pinned readback release differ",
        errors,
    )
    expected_previous = None if expected == "ABSENT" else expected
    _require(
        previous == expected_previous,
        "five-role CAS previous release does not match its expected compare value",
        errors,
    )
    _require(
        _is_sha256(publication_result.get("receipt_raw_sha256"))
        and publication_result.get("receipt_raw_sha256")
        == pinned.get("receipt_raw_sha256"),
        "five-role CAS receipt hash differs from pinned readback",
        errors,
    )
    receipt = pinned.get("receipt")
    role_metadata = receipt.get("roles") if isinstance(receipt, dict) else None
    published_hashes = publication_result.get("file_sha256")
    if isinstance(role_metadata, dict) and isinstance(published_hashes, dict):
        expected_hashes = {
            str(metadata.get("filename") or ""): str(metadata.get("raw_sha256") or "")
            for metadata in role_metadata.values()
            if isinstance(metadata, dict)
        }
        _require(
            published_hashes == expected_hashes,
            "five-role CAS result file hashes differ from pinned receipt",
            errors,
        )
    else:
        errors.append("five-role CAS result or receipt file hashes are missing")
    errors.extend(
        validate_five_role_governance_publication(
            pinned,
            expected_release_id=release_id if _is_sha256(release_id) else None,
        )
    )
    return errors


def validate_full_history_canonical(
    payload: dict[str, Any],
    raw_boundary_payload: dict[str, Any] | None = None,
) -> list[str]:
    """Validate every source, lineage, lot, and recovery source independently."""

    errors: list[str] = []
    _require(
        payload.get("artifact") == "PORTFOLIO_FULL_HISTORY_CANONICAL",
        "full-history canonical artifact id missing",
        errors,
    )
    _require(
        payload.get("schema_version") == 2,
        "full-history canonical schema version must be 2",
        errors,
    )
    authority = payload.get("authority", {})
    _require(authority.get("trade_authority") is False, "full-history trade authority must be false", errors)
    _require(authority.get("broker_mutation") is False, "full-history broker mutation must be false", errors)
    _require(authority.get("paper_mutation") is False, "full-history paper mutation must be false", errors)
    _require(_artifact_time(payload.get("generated_at")) is not None, "full-history generated_at is invalid", errors)

    array_names = (
        "source_identity_to_lineage_map",
        "effective_lineages",
        "immutable_sale_lots",
        "buy_sources",
        "qualifying_fill_allocations",
        "active_recovery_sources",
        "active_recovery_allocations",
        "terminal_closures",
        "dynamic_mirror_projection",
    )
    arrays: dict[str, list[dict[str, Any]]] = {}
    for name in array_names:
        value = payload.get(name)
        _require(isinstance(value, list), f"full-history {name} must be a list", errors)
        arrays[name] = [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []
        if isinstance(value, list):
            _require(
                len(arrays[name]) == len(value),
                f"full-history {name} contains a non-object row",
                errors,
            )

    mappings = arrays["source_identity_to_lineage_map"]
    lineages = arrays["effective_lineages"]
    lots = arrays["immutable_sale_lots"]
    buy_sources = arrays["buy_sources"]
    fill_allocations = arrays["qualifying_fill_allocations"]
    active_sources = arrays["active_recovery_sources"]
    active_allocations = arrays["active_recovery_allocations"]
    terminal_closures = arrays["terminal_closures"]

    source_ids = [str(row.get("source_identity_id") or "") for row in mappings]
    lineage_ids = [str(row.get("effective_lineage_id") or "") for row in lineages]
    lot_ids = [str(row.get("sale_lot_id") or "") for row in lots]
    sale_transaction_ids = [str(row.get("sale_transaction_id") or "") for row in lots]
    _require(all(source_ids), "full-history source identity id is missing", errors)
    _require(len(source_ids) == len(set(source_ids)), "full-history source identity id is duplicated", errors)
    _require(all(lineage_ids), "full-history lineage id is missing", errors)
    _require(len(lineage_ids) == len(set(lineage_ids)), "full-history lineage id is duplicated", errors)
    _require(all(lot_ids), "full-history sale lot id is missing", errors)
    _require(len(lot_ids) == len(set(lot_ids)), "full-history sale lot id is duplicated", errors)
    _require(all(sale_transaction_ids), "full-history sale transaction id is missing", errors)
    _require(
        len(sale_transaction_ids) == len(set(sale_transaction_ids)),
        "full-history sale transaction id is duplicated",
        errors,
    )

    mapping_by_source = {str(row.get("source_identity_id") or ""): row for row in mappings}
    lineage_by_id = {str(row.get("effective_lineage_id") or ""): row for row in lineages}
    lot_by_id = {str(row.get("sale_lot_id") or ""): row for row in lots}
    for source_id, mapping in mapping_by_source.items():
        target = str(mapping.get("effective_lineage_id") or "")
        _require(target in lineage_by_id, f"full-history source {source_id} maps to an unknown lineage", errors)

    for lineage_id, lineage in lineage_by_id.items():
        expected_sources = [
            str(row.get("source_identity_id") or "")
            for row in mappings
            if str(row.get("effective_lineage_id") or "") == lineage_id
        ]
        expected_lots = [
            str(row.get("sale_lot_id") or "")
            for row in lots
            if str(row.get("effective_lineage_id") or "") == lineage_id
        ]
        _require(
            lineage.get("source_identity_ids") == expected_sources,
            f"full-history lineage source order or membership mismatch for {lineage_id}",
            errors,
        )
        _require(
            lineage.get("sale_lot_ids") == expected_lots,
            f"full-history lineage lot order or membership mismatch for {lineage_id}",
            errors,
        )

    fill_by_lot: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    fill_by_source: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    fill_ids: list[str] = []
    for allocation in fill_allocations:
        allocation_id = str(allocation.get("allocation_id") or "")
        source_id = str(allocation.get("buy_transaction_id") or "")
        lot_id = str(allocation.get("sale_lot_id") or "")
        quantity = _exact_decimal(allocation.get("quantity_exact"))
        fill_ids.append(allocation_id)
        _require(bool(allocation_id), "full-history fill allocation id is missing", errors)
        _require(quantity is not None and quantity > 0, f"full-history fill allocation quantity is invalid for {allocation_id}", errors)
        _require(lot_id in lot_by_id, f"full-history fill allocation lot is unknown for {allocation_id}", errors)
        if quantity is not None:
            fill_by_lot[lot_id] += quantity
            fill_by_source[source_id] += quantity
        if lot_id in lot_by_id:
            _require(
                allocation.get("effective_lineage_id") == lot_by_id[lot_id].get("effective_lineage_id"),
                f"full-history fill allocation lineage mismatch for {allocation_id}",
                errors,
            )
    _require(len(fill_ids) == len(set(fill_ids)), "full-history fill allocation id is duplicated", errors)

    buy_source_ids = [str(row.get("buy_transaction_id") or "") for row in buy_sources]
    _require(all(buy_source_ids), "full-history buy source id is missing", errors)
    _require(len(buy_source_ids) == len(set(buy_source_ids)), "full-history buy source id is duplicated", errors)
    buy_source_by_id = {str(row.get("buy_transaction_id") or ""): row for row in buy_sources}
    for source_id, source in buy_source_by_id.items():
        source_quantity = _exact_decimal(source.get("source_quantity_exact"))
        allocated = _exact_decimal(source.get("allocated_recovery_quantity_exact"))
        non_recovery = _exact_decimal(source.get("non_recovery_quantity_exact"))
        unattributed = _exact_decimal(source.get("unattributed_quantity_exact"))
        _require(
            None not in (source_quantity, allocated, non_recovery, unattributed)
            and source_quantity == allocated + non_recovery + unattributed,
            f"full-history buy source quantity parity failed for {source_id}",
            errors,
        )
        _require(
            None not in (allocated, non_recovery, unattributed)
            and not (
                unattributed > 0
                and (allocated > 0 or non_recovery > 0)
            ),
            f"full-history buy source is both exactly classified and unattributed for {source_id}",
            errors,
        )
        _require(
            allocated == fill_by_source[source_id],
            f"full-history buy source allocation parity failed for {source_id}",
            errors,
        )
        _require(
            str(source.get("effective_lineage_id") or "") in lineage_by_id,
            f"full-history buy source lineage is unknown for {source_id}",
            errors,
        )
    for source_id in fill_by_source:
        _require(source_id in buy_source_by_id, f"full-history fill source is missing for {source_id}", errors)

    active_by_lot: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    active_by_source: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    active_allocation_ids: list[str] = []
    for allocation in active_allocations:
        allocation_id = str(allocation.get("allocation_id") or "")
        source_id = str(allocation.get("active_recovery_source_id") or "")
        lot_id = str(allocation.get("sale_lot_id") or "")
        quantity = _exact_decimal(allocation.get("quantity_exact"))
        active_allocation_ids.append(allocation_id)
        _require(bool(allocation_id), "full-history active allocation id is missing", errors)
        _require(quantity is not None and quantity > 0, f"full-history active allocation quantity is invalid for {allocation_id}", errors)
        _require(lot_id in lot_by_id, f"full-history active allocation lot is unknown for {allocation_id}", errors)
        if quantity is not None:
            active_by_lot[lot_id] += quantity
            active_by_source[source_id] += quantity
        if lot_id in lot_by_id:
            _require(
                allocation.get("effective_lineage_id") == lot_by_id[lot_id].get("effective_lineage_id"),
                f"full-history active allocation lineage mismatch for {allocation_id}",
                errors,
            )
    _require(
        len(active_allocation_ids) == len(set(active_allocation_ids)),
        "full-history active allocation id is duplicated",
        errors,
    )
    active_source_ids = [str(row.get("active_recovery_source_id") or "") for row in active_sources]
    _require(all(active_source_ids), "full-history active source id is missing", errors)
    _require(len(active_source_ids) == len(set(active_source_ids)), "full-history active source id is duplicated", errors)
    _require(
        not set(active_source_ids).intersection(buy_source_ids),
        "full-history one source is classified as both filled and active",
        errors,
    )
    active_source_by_id = {
        str(row.get("active_recovery_source_id") or ""): row for row in active_sources
    }
    for source_id, source in active_source_by_id.items():
        source_quantity = _exact_decimal(source.get("source_quantity_exact"))
        allocated = _exact_decimal(source.get("allocated_recovery_quantity_exact"))
        unattributed = _exact_decimal(source.get("unattributed_quantity_exact"))
        _require(
            None not in (source_quantity, allocated, unattributed)
            and source_quantity == allocated + unattributed,
            f"full-history active source quantity parity failed for {source_id}",
            errors,
        )
        _require(
            allocated == active_by_source[source_id],
            f"full-history active source allocation parity failed for {source_id}",
            errors,
        )
        _require(
            str(source.get("effective_lineage_id") or "") in lineage_by_id,
            f"full-history active source lineage is unknown for {source_id}",
            errors,
        )
    for source_id in active_by_source:
        _require(source_id in active_source_by_id, f"full-history active source is missing for {source_id}", errors)

    closure_by_lot: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    closure_ids: list[str] = []
    generated_at = _artifact_time(payload.get("generated_at"))
    for closure in terminal_closures:
        closure_id = str(closure.get("closure_id") or "")
        lot_id = str(closure.get("sale_lot_id") or "")
        quantity = _exact_decimal(
            closure.get(
                "canonical_terminal_closure_antal_exact",
                closure.get(
                    "post_split_equivalent_terminal_closure_antal_exact",
                    closure.get("terminal_closure_antal_exact"),
                ),
            )
        )
        closure_ids.append(closure_id)
        _require(bool(closure_id), "full-history terminal closure id is missing", errors)
        _require(lot_id in lot_by_id, f"full-history terminal closure lot is unknown for {closure_id}", errors)
        _require(quantity is not None and quantity > 0, f"full-history terminal closure quantity is invalid for {closure_id}", errors)
        if quantity is not None:
            closure_by_lot[lot_id] += quantity
        if lot_id in lot_by_id:
            _require(
                closure.get("sale_transaction_id") == lot_by_id[lot_id].get("sale_transaction_id"),
                f"full-history terminal closure transaction mismatch for {closure_id}",
                errors,
            )
        if closure.get("selected_outcome") == "NON_STOP_ELIGIBLE":
            classification_time = _artifact_time(closure.get("classification_time"))
            _require(
                closure.get("verified_non_stop_eligible") is True
                and classification_time is not None
                and bool(str(closure.get("non_stop_basis") or "").strip())
                and isinstance(closure.get("availability_evidence"), dict),
                f"full-history non-stop closure evidence is invalid for {closure_id}",
                errors,
            )
            if generated_at is not None and classification_time is not None:
                try:
                    current = (
                        generated_at >= classification_time
                        and generated_at - classification_time
                        <= NO_REENTRY_MAX_VALIDITY
                    )
                except TypeError:
                    current = False
                _require(
                    current,
                    f"full-history non-stop closure evidence is stale for {closure_id}",
                    errors,
                )
        else:
            decision_time = _artifact_time(closure.get("decision_time"))
            expires_at = _artifact_time(closure.get("expires_at"))
            _require(
                decision_time is not None
                and expires_at is not None
                and expires_at > decision_time
                and expires_at - decision_time <= NO_REENTRY_MAX_VALIDITY,
                f"full-history terminal closure validity is invalid for {closure_id}",
                errors,
            )
            if generated_at is not None and expires_at is not None:
                try:
                    current = expires_at > generated_at
                except TypeError:
                    current = False
                _require(
                    current,
                    f"full-history terminal closure is expired for {closure_id}",
                    errors,
                )
        _require(
            closure.get("contradiction_status") == "NONE",
            f"full-history terminal closure is contradicted for {closure_id}",
            errors,
        )
    _require(len(closure_ids) == len(set(closure_ids)), "full-history terminal closure id is duplicated", errors)

    for lot_id, lot in lot_by_id.items():
        raw = _exact_decimal(lot.get("raw_sold_quantity_exact"))
        factor = _exact_decimal(lot.get("quantity_normalization_factor_exact"))
        normalized = _exact_decimal(lot.get("normalized_sold_quantity_exact"))
        filled = _exact_decimal(lot.get("qualifying_filled_quantity_exact"))
        active = _exact_decimal(lot.get("active_recovery_quantity_exact"))
        terminal = _exact_decimal(lot.get("terminal_closure_quantity_exact"))
        remaining = _exact_decimal(lot.get("remaining_open_quantity_exact"))
        _require(_artifact_time(lot.get("sale_timestamp")) is not None, f"full-history sale timestamp is invalid for {lot_id}", errors)
        errors.extend(_validate_date_only_sale_lot(lot))
        _require(
            None not in (raw, factor, normalized, filled, active, terminal, remaining)
            and raw > 0
            and factor > 0
            and normalized == raw * factor,
            f"full-history lot normalization parity failed for {lot_id}",
            errors,
        )
        _require(
            None not in (normalized, filled, active, terminal, remaining)
            and normalized == filled + active + terminal + remaining,
            f"full-history lot quantity parity failed for {lot_id}",
            errors,
        )
        _require(filled == fill_by_lot[lot_id], f"full-history lot fill allocation mismatch for {lot_id}", errors)
        _require(active == active_by_lot[lot_id], f"full-history lot active allocation mismatch for {lot_id}", errors)
        _require(terminal == closure_by_lot[lot_id], f"full-history lot terminal closure mismatch for {lot_id}", errors)
        _require(
            lot.get("terminal_closure_ids")
            == [
                str(row.get("closure_id") or "")
                for row in terminal_closures
                if str(row.get("sale_lot_id") or "") == lot_id
            ],
            f"full-history lot terminal closure membership mismatch for {lot_id}",
            errors,
        )
        source = mapping_by_source.get(str(lot.get("source_identity_id") or ""))
        _require(source is not None, f"full-history lot source identity is unknown for {lot_id}", errors)
        if source is not None:
            _require(
                lot.get("effective_lineage_id") == source.get("effective_lineage_id"),
                f"full-history lot lineage conflicts with source mapping for {lot_id}",
                errors,
            )
        _require(_exact_decimal(lot.get("parity_delta_exact")) == 0, f"full-history lot parity delta is nonzero for {lot_id}", errors)

    boundary = payload.get("raw_boundary", {})
    observed_counts = {
        "source_identity_count": len(source_ids),
        "effective_lineage_count": len(lineage_ids),
        "immutable_sale_lot_count": len(lot_ids),
        "unique_sale_transaction_id_count": len(set(sale_transaction_ids)),
        "duplicate_sale_transaction_id_count": len(sale_transaction_ids) - len(set(sale_transaction_ids)),
        "missing_sale_transaction_id_count": sum(not value for value in sale_transaction_ids),
    }
    for field, expected in observed_counts.items():
        _require(boundary.get(field) == expected, f"full-history raw boundary {field} mismatch", errors)
    _require(boundary.get("truncation_risk") is False, "full-history raw boundary has truncation risk", errors)
    digest_values = {
        "source_identity_set_sha256": sorted(source_ids),
        "source_identity_to_lineage_map_sha256": mappings,
        "effective_lineage_set_sha256": sorted(lineage_ids),
        "effective_lineage_content_sha256": lineages,
        "sale_transaction_id_set_sha256": sorted(sale_transaction_ids),
        "sale_lot_id_set_sha256": sorted(lot_ids),
        "immutable_sale_lot_content_sha256": lots,
        "allocation_content_sha256": fill_allocations,
        "active_recovery_source_content_sha256": active_sources,
        "active_recovery_allocation_content_sha256": active_allocations,
        "terminal_closure_content_sha256": terminal_closures,
    }
    for field, value in digest_values.items():
        _require(
            boundary.get(field) == _canonical_json_sha256(value),
            f"full-history raw boundary {field} mismatch",
            errors,
        )
    _require(
        boundary.get("live_raw_vs_canonical_sale_transaction_id_set_parity") is True,
        "full-history live raw transaction parity is not true",
        errors,
    )

    if raw_boundary_payload is not None:
        _require(
            raw_boundary_payload.get("artifact")
            == "PORTFOLIO_R386_FULL_RAW_BOUNDARY_AFTER_ETH_SETTLEMENT",
            "current raw-boundary artifact id is invalid",
            errors,
        )
        current = raw_boundary_payload.get("current_boundary", {})
        expected_current = {
            "source_identity_count": current.get("source_identity_count"),
            "effective_lineage_count": current.get(
                "effective_lineage_count_from_unchanged_corporate_action_map"
            ),
            "immutable_sale_lot_count": current.get("immutable_sale_lot_count"),
            "unique_sale_transaction_id_count": current.get("unique_sale_transaction_id_count"),
            "duplicate_sale_transaction_id_count": current.get("duplicate_sale_transaction_id_count"),
            "missing_sale_transaction_id_count": current.get("missing_sale_transaction_id_count"),
        }
        _require(observed_counts == expected_current, "full-history canonical does not match current raw boundary", errors)
        _require(current.get("truncation_risk") is False, "current raw boundary has truncation risk", errors)
        new_transactions = raw_boundary_payload.get("parity", {}).get("new_sale_transaction_ids", [])
        for transaction_id in new_transactions if isinstance(new_transactions, list) else []:
            _require(
                sale_transaction_ids.count(str(transaction_id)) == 1,
                f"current raw-boundary transaction is not inserted exactly once: {transaction_id}",
                errors,
            )
        _require(
            raw_boundary_payload.get("parity", {}).get("prior_sale_transaction_id_omissions") == [],
            "current raw boundary reports prior transaction omissions",
            errors,
        )
    return errors


def validate_full_dynamic_governance_mirror(
    mirror: dict[str, Any],
    canonical: dict[str, Any],
    official_close: dict[str, Any],
) -> list[str]:
    """Validate complete dynamic identity parity and close-path preservation."""

    errors: list[str] = []
    _require(
        mirror.get("artifact") == "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR",
        "full dynamic mirror artifact id missing",
        errors,
    )
    _require(mirror.get("schema_version") == 2, "full dynamic mirror schema version must be 2", errors)
    authority = mirror.get("authority", {})
    _require(authority.get("authoritative_dynamic_ledger") is True, "full dynamic mirror is not authoritative", errors)
    _require(authority.get("trade_authority") is False, "full dynamic mirror trade authority must be false", errors)
    _require(authority.get("broker_mutation") is False, "full dynamic mirror broker mutation must be false", errors)
    _require(mirror.get("objective_complete") is False, "full dynamic mirror cannot claim objective completion", errors)

    canonical_errors = validate_full_history_canonical(canonical)
    errors.extend(f"canonical link: {error}" for error in canonical_errors)
    canonical_contract = mirror.get("canonical_contract", {})
    _require(
        canonical_contract.get("payload_sha256") == _canonical_json_sha256(canonical),
        "full dynamic mirror canonical payload hash mismatch",
        errors,
    )
    official_contract = mirror.get("official_close_contract", {})
    _require(
        official_contract.get("payload_sha256") == _canonical_json_sha256(official_close),
        "full dynamic mirror official-close payload hash mismatch",
        errors,
    )
    _require(
        official_contract.get("later_rebound_erases_crossing") is False,
        "full dynamic mirror permits a rebound to erase a crossing",
        errors,
    )

    rows_value = mirror.get("rows")
    _require(isinstance(rows_value, list), "full dynamic mirror rows must be a list", errors)
    rows = [row for row in rows_value if isinstance(row, dict)] if isinstance(rows_value, list) else []
    if isinstance(rows_value, list):
        _require(len(rows) == len(rows_value), "full dynamic mirror contains a non-object row", errors)
    row_keys = [
        (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
            str(row.get("orderbook_id") or ""),
        )
        for row in rows
    ]
    row_ids = [str(row.get("r390_dynamic_row_id") or "") for row in rows]
    _require(all(row_ids), "full dynamic mirror row id is missing", errors)
    _require(
        len(row_ids) == len(set(row_ids)),
        "full dynamic mirror row id is duplicated",
        errors,
    )

    lineage_by_id = {
        str(row.get("effective_lineage_id") or ""): row
        for row in canonical.get("effective_lineages", [])
        if isinstance(row, dict)
    }
    lot_by_id = {
        str(row.get("sale_lot_id") or ""): row
        for row in canonical.get("immutable_sale_lots", [])
        if isinstance(row, dict)
    }
    canonical_lineage_ids = list(lineage_by_id)
    canonical_source_ids = [
        str(row.get("source_identity_id") or "")
        for row in canonical.get("source_identity_to_lineage_map", [])
        if isinstance(row, dict)
    ]
    canonical_lot_ids = list(lot_by_id)
    active_source_by_lineage: dict[str, list[str]] = defaultdict(list)
    for source in canonical.get("active_recovery_sources", []):
        if isinstance(source, dict):
            active_source_by_lineage[
                str(source.get("effective_lineage_id") or "")
            ].append(str(source.get("active_recovery_source_id") or ""))
    terminal_closures_by_lot: dict[str, list[str]] = defaultdict(list)
    for closure in canonical.get("terminal_closures", []):
        if isinstance(closure, dict):
            terminal_closures_by_lot[str(closure.get("sale_lot_id") or "")].append(
                str(closure.get("closure_id") or "")
            )
    mirrored_lineages: list[str] = []
    mirrored_sources: list[str] = []
    mirrored_lots: list[str] = []
    mirrored_active_sources: list[str] = []
    mirrored_terminal_closures: list[str] = []
    attached_official: list[dict[str, Any]] = []
    for key, row in zip(row_keys, rows):
        lineage_link = [
            str(value)
            for value in row.get("r137_canonical_lineage_ids", [])
            if str(value)
        ]
        expected_row_id = (
            "lineage::" + "|".join(lineage_link)
            if lineage_link
            else "current::" + "/".join((key[0], key[1], f"orderbook-{row.get('orderbook_id')}"))
        )
        _require(
            row.get("r390_dynamic_row_id") == expected_row_id,
            f"full dynamic row id does not match its lineage or current identity for {key}",
            errors,
        )
        history = row.get("r390_full_history")
        _require(isinstance(history, dict), f"full dynamic history link missing for {key}", errors)
        if not isinstance(history, dict):
            continue
        lineage_ids = history.get("effective_lineage_ids")
        lineage_ids = lineage_ids if isinstance(lineage_ids, list) else []
        expected_sources: list[str] = []
        expected_lots: list[str] = []
        for lineage_id in lineage_ids:
            lineage = lineage_by_id.get(str(lineage_id))
            _require(lineage is not None, f"full dynamic row references unknown lineage for {key}", errors)
            if lineage is not None:
                expected_sources.extend(str(value) for value in lineage.get("source_identity_ids", []))
                expected_lots.extend(str(value) for value in lineage.get("sale_lot_ids", []))
        expected_open_lots = [
            lot_id
            for lot_id in expected_lots
            if _exact_decimal(lot_by_id[lot_id].get("remaining_open_quantity_exact")) > 0
        ]
        _require(history.get("source_identity_ids") == expected_sources, f"full dynamic source identity mismatch for {key}", errors)
        _require(history.get("sale_lot_ids") == expected_lots, f"full dynamic sale-lot order or membership mismatch for {key}", errors)
        _require(history.get("open_sale_lot_ids") == expected_open_lots, f"full dynamic open-lot membership mismatch for {key}", errors)
        expected_active_sources = sorted(
            source_id
            for lineage_id in lineage_ids
            for source_id in active_source_by_lineage.get(str(lineage_id), [])
        )
        expected_terminal_closures = [
            closure_id
            for lot_id in expected_lots
            for closure_id in terminal_closures_by_lot.get(lot_id, [])
        ]
        _require(
            history.get("active_recovery_source_ids") == expected_active_sources,
            f"full dynamic active-source membership mismatch for {key}",
            errors,
        )
        _require(
            history.get("terminal_closure_ids") == expected_terminal_closures,
            f"full dynamic terminal-closure membership mismatch for {key}",
            errors,
        )
        totals = {
            field: sum(
                (_exact_decimal(lot_by_id[lot_id].get(field)) or Decimal("0") for lot_id in expected_lots),
                Decimal("0"),
            )
            for field in (
                "normalized_sold_quantity_exact",
                "qualifying_filled_quantity_exact",
                "active_recovery_quantity_exact",
                "terminal_closure_quantity_exact",
                "remaining_open_quantity_exact",
            )
        }
        for field, total in totals.items():
            _require(
                _exact_decimal(history.get(field)) == total,
                f"full dynamic {field} mismatch for {key}",
                errors,
            )
        mirrored_lineages.extend(str(value) for value in lineage_ids)
        mirrored_sources.extend(expected_sources)
        mirrored_lots.extend(expected_lots)
        mirrored_active_sources.extend(expected_active_sources)
        mirrored_terminal_closures.extend(expected_terminal_closures)

        close_row = row.get("r390_official_close_reachability")
        if close_row is not None:
            _require(isinstance(close_row, dict), f"full dynamic official-close row is invalid for {key}", errors)
            if isinstance(close_row, dict):
                attached_official.append(close_row)
                if close_row.get("state") in {
                    "CURRENT_STAGE_REACHED_UNSERVED_REPAIR",
                    "HISTORICAL_STAGE_REACHED_REBOUNDED_REPAIR",
                }:
                    _require(
                        row.get("buyback_coverage_state") == "REPAIR_REQUIRED"
                        and row.get("r390_missed_crossing_preserved") is True,
                        f"full dynamic missed crossing was cleared for {key}",
                        errors,
                    )

        components = row.get("r390_recovery_components")
        _require(
            "r390_unquantified_repair_components" not in row,
            f"full dynamic unvalidated recovery component field is present for {key}",
            errors,
        )
        if components is not None:
            _require(isinstance(components, list) and bool(components), f"full dynamic recovery components are invalid for {key}", errors)
            if isinstance(components, list):
                component_lots: list[str] = []
                component_target = 0
                component_ids: list[str] = []
                for component in components:
                    if not isinstance(component, dict):
                        errors.append(f"full dynamic recovery component is not an object for {key}")
                        continue
                    component_ids.append(str(component.get("component_id") or ""))
                    target = component.get("target_rebuild_quantity")
                    stages = component.get("stages_percent_below_sold_marker")
                    quantities = component.get("stage_quantities")
                    lots_for_component = component.get("exact_open_sale_lot_ids")
                    valid_target = isinstance(target, int) and not isinstance(target, bool) and target > 0
                    quantified_dormant = (
                        component.get("state") == "LADDER_DORMANT"
                        and valid_target
                        and isinstance(stages, list)
                        and 1 <= len(stages) <= 3
                        and all(_is_positive_number(value) for value in stages)
                        and all(float(left) < float(right) for left, right in zip(stages, stages[1:]))
                        and isinstance(quantities, list)
                        and len(quantities) == len(stages)
                        and all(_is_positive_integer(value) for value in quantities)
                        and sum(quantities) == target
                    )
                    fail_closed_repair = (
                        component.get("state") == "REPAIR_REQUIRED"
                        and valid_target
                        and stages == "PERCENTAGE_NOT_SET"
                        and quantities is None
                        and row.get("buyback_coverage_state") == "REPAIR_REQUIRED"
                        and row.get("stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET"
                        and row.get("stage_quantities") is None
                        and component.get("execution_state") == "NOT_PLACED"
                        and _exact_decimal(component.get("unfilled_recovery_credit_exact")) == 0
                        and _exact_decimal(component.get("economic_restoration_credit_sek_exact")) == 0
                        and isinstance(component.get("sale_date"), str)
                        and isinstance(component.get("promotion_evidence"), str)
                        and bool(component["promotion_evidence"].strip())
                    )
                    _require(
                        quantified_dormant or fail_closed_repair,
                        f"full dynamic recovery component is neither quantified nor fail-closed for {key}",
                        errors,
                    )
                    if fail_closed_repair:
                        _require(
                            isinstance(lots_for_component, list)
                            and bool(lots_for_component)
                            and all(str(lot_id) in lot_by_id for lot_id in lots_for_component)
                            and all(
                                str(lot_by_id[str(lot_id)].get("sale_timestamp") or "")[:10]
                                == component["sale_date"]
                                for lot_id in lots_for_component
                                if str(lot_id) in lot_by_id
                            )
                            and _exact_decimal(target)
                            == sum(
                                (
                                    _exact_decimal(lot_by_id[str(lot_id)].get("remaining_open_quantity_exact"))
                                    or Decimal("0")
                                    for lot_id in lots_for_component
                                    if str(lot_id) in lot_by_id
                                ),
                                Decimal("0"),
                            ),
                            f"full dynamic dated repair component lot or quantity mismatch for {key}",
                            errors,
                        )
                    if isinstance(target, int) and not isinstance(target, bool):
                        component_target += target
                    if isinstance(lots_for_component, list):
                        component_lots.extend(str(value) for value in lots_for_component)
                _require(all(component_ids) and len(component_ids) == len(set(component_ids)), f"full dynamic recovery component id is missing or duplicated for {key}", errors)
                _require(
                    component_lots == expected_open_lots
                    and len(component_lots) == len(set(component_lots)),
                    f"full dynamic recovery component lot parity failed for {key}",
                    errors,
                )
                _require(
                    Decimal(component_target) == totals["remaining_open_quantity_exact"],
                    f"full dynamic recovery component target parity failed for {key}",
                    errors,
                )

    _require(Counter(mirrored_lineages) == Counter(canonical_lineage_ids), "full dynamic lineage parity mismatch", errors)
    _require(Counter(mirrored_sources) == Counter(canonical_source_ids), "full dynamic source identity parity mismatch", errors)
    _require(Counter(mirrored_lots) == Counter(canonical_lot_ids), "full dynamic sale-lot parity mismatch", errors)
    _require(
        Counter(mirrored_active_sources)
        == Counter(
            str(row.get("active_recovery_source_id") or "")
            for row in canonical.get("active_recovery_sources", [])
            if isinstance(row, dict)
        ),
        "full dynamic active-source parity mismatch",
        errors,
    )
    _require(
        Counter(mirrored_terminal_closures)
        == Counter(
            str(row.get("closure_id") or "")
            for row in canonical.get("terminal_closures", [])
            if isinstance(row, dict)
        ),
        "full dynamic terminal-closure parity mismatch",
        errors,
    )

    official_rows = [row for row in official_close.get("rows", []) if isinstance(row, dict)]
    _require(
        Counter(_canonical_json_sha256(row) for row in attached_official)
        == Counter(_canonical_json_sha256(row) for row in official_rows),
        "full dynamic official-close row parity mismatch",
        errors,
    )
    official_identities = sorted(
        [
            [
                str(row.get("tenant_session_id") or ""),
                str(row.get("account_id") or ""),
                str(row.get("orderbook_id") or ""),
            ]
            for row in official_rows
        ]
    )
    _require(
        official_contract.get("row_identity_set_sha256")
        == _canonical_json_sha256(official_identities),
        "full dynamic official-close identity digest mismatch",
        errors,
    )
    summary = mirror.get("summary", {})
    for field, expected in (
        ("dynamic_row_count", len(rows)),
        ("mirrored_effective_lineage_count", len(mirrored_lineages)),
        ("mirrored_source_identity_count", len(mirrored_sources)),
        ("mirrored_immutable_sale_lot_count", len(mirrored_lots)),
        ("official_close_row_count", len(attached_official)),
    ):
        _require(summary.get(field) == expected, f"full dynamic summary {field} mismatch", errors)
    return errors


def _artifact_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _artifact_aware_time(value: Any) -> datetime | None:
    """Parse only explicit string timestamps carrying a UTC offset."""

    if not isinstance(value, str) or not value.strip():
        return None
    parsed = _artifact_time(value.strip().replace("Z", "+00:00"))
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _artifact_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _latest_time(*values: Any) -> datetime | None:
    parsed = [_artifact_time(value) for value in values]
    timestamps = [value for value in parsed if value is not None]
    if not timestamps:
        return None
    try:
        return max(timestamps)
    except TypeError:
        return None


def _is_positive_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _independent_dormant_ladder_decision_gaps(
    decision: Any,
    *,
    tenant_session_id: Any,
    account_id: Any,
    orderbook_id: Any,
    recovery_cycle_id: Any,
    exact_open_sale_lot_ids: Any,
    target_rebuild_quantity: Any,
    stages_percent_below_sold_marker: Any,
    stage_quantities: Any,
    allow_legacy: bool = False,
) -> list[str]:
    """Validate future rebuild intent without clearing a historical path repair."""

    if not isinstance(decision, dict):
        return ["independent dormant ladder decision is not an object"]
    gaps: list[str] = []
    strict_fields = (
        "authority",
        "broker_mutation",
        "trade_authority",
        "exact_open_sale_lot_ids",
    )
    legacy = allow_legacy and all(field not in decision for field in strict_fields)
    if not legacy:
        if (
            decision.get("authority") != "LOCAL_REVIEW_ONLY"
            or decision.get("broker_mutation") is not False
            or decision.get("trade_authority") is not False
        ):
            gaps.append("independent dormant ladder authority is invalid")
    if decision.get("state") != "LADDER_DORMANT" or decision.get("economic_state") != "BUILD_REVIEW":
        gaps.append("independent dormant ladder state is invalid")
    for field, expected in (
        ("tenant_session_id", tenant_session_id),
        ("account_id", account_id),
        ("orderbook_id", orderbook_id),
        ("recovery_cycle_id", recovery_cycle_id),
    ):
        if str(decision.get(field) or "") != str(expected or ""):
            gaps.append(f"independent dormant ladder {field} mismatch")
    if decision.get("target_rebuild_quantity") != target_rebuild_quantity:
        gaps.append("independent dormant ladder target mismatch")
    if decision.get("stages_percent_below_sold_marker") != stages_percent_below_sold_marker:
        gaps.append("independent dormant ladder percentages mismatch")
    if decision.get("stage_quantities") != stage_quantities:
        gaps.append("independent dormant ladder quantities mismatch")
    if not legacy:
        lot_ids = decision.get("exact_open_sale_lot_ids")
        if (
            not isinstance(lot_ids, list)
            or not lot_ids
            or len(lot_ids) != len(set(str(value) for value in lot_ids))
            or any(not str(value or "") for value in lot_ids)
            or lot_ids != exact_open_sale_lot_ids
        ):
            gaps.append("independent dormant ladder exact sale-lot set mismatch")
    for field in (
        "decision_id",
        "calibration_evidence",
        "promotion_evidence",
        "rejection_evidence",
        "next_review",
        "expires_at",
    ):
        if not str(decision.get(field) or "").strip():
            gaps.append(f"independent dormant ladder {field} is missing")
    expires_at = _artifact_time(decision.get("expires_at"))
    if expires_at is None or expires_at.tzinfo is None:
        gaps.append("independent dormant ladder expiry is invalid")
    return gaps


def _independent_dormant_ladder_semantic_gaps(row: dict[str, Any]) -> list[str]:
    """Reject stale gap wording beside a valid independent rebuild decision."""

    decision = row.get("dormant_ladder_decision")
    if not isinstance(decision, dict):
        return ["independent dormant ladder decision is not an object"]
    instrument = str(row.get("instrument") or decision.get("instrument") or "").strip()
    calibration = str(decision.get("calibration_evidence") or "").strip()
    next_review = str(decision.get("next_review") or "").strip()
    expected_reason = f"{instrument}: {calibration}" if instrument and calibration else ""
    path_context = row.get(PATH_CONTEXT_FIELD)
    current_reason = str(row.get("coverage_reason") or "").strip()
    current_gate = str(row.get("exact_next_gate") or "").strip()
    if isinstance(path_context, dict):
        current_reason = str(path_context.get("coverage_reason") or "").strip()
        current_gate = str(path_context.get("exact_next_gate") or "").strip()

    gaps: list[str] = []
    if not expected_reason or current_reason != expected_reason:
        gaps.append("independent dormant ladder coverage reason is stale or contradictory")
    if not next_review or current_gate != next_review:
        gaps.append("independent dormant ladder next gate is stale or contradictory")
    resolution = row.get("economic_resolution")
    if not isinstance(resolution, dict):
        gaps.append("independent dormant ladder economic resolution is missing")
    else:
        if str(resolution.get("reason") or "").strip() != expected_reason:
            gaps.append("independent dormant ladder economic rationale mismatch")
        if str(resolution.get("next_review") or "").strip() != next_review:
            gaps.append("independent dormant ladder economic next review mismatch")
    return gaps


def _is_nonnegative_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_positive_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _conservative_weekday_deadline(reviewed_at: datetime) -> date:
    cursor = reviewed_at.astimezone(STOCKHOLM).date()
    sessions = 0
    while sessions < SMALL_HOLD_MAX_REGULAR_SESSIONS:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            sessions += 1
    return cursor


def _validate_instrument_specific_path_context(
    row: dict[str, Any],
    evidence: dict[str, Any],
    key: tuple[str, str, str],
    errors: list[str],
) -> None:
    context = row.get(PATH_CONTEXT_FIELD)
    _require(isinstance(context, dict), f"dynamic instrument-specific path context missing for {key}", errors)
    if not isinstance(context, dict):
        return

    instrument = str(row.get("instrument") or "").strip()
    reason = str(context.get("coverage_reason") or "").strip()
    next_gate = str(context.get("exact_next_gate") or "").strip()
    _require(context.get("instrument") == instrument, f"dynamic path-context instrument mismatch for {key}", errors)
    _require(
        bool(reason) and instrument.casefold() in reason.casefold(),
        f"dynamic complete-path reason is not instrument-specific for {key}",
        errors,
    )
    _require(bool(next_gate), f"dynamic instrument-specific path next gate missing for {key}", errors)
    for field in (
        "remaining_open_quantity",
        "remaining_open_lot_count",
        "maximum_open_lot_drop_percent",
        "current_drop_below_weighted_marker_percent",
    ):
        _require(
            context.get(field) == evidence.get(field),
            f"dynamic instrument-specific path context {field} mismatch for {key}",
            errors,
        )

    top_reason = str(row.get("coverage_reason") or "")
    expected_reason = _expected_path_reconciled_reason(
        context,
        named=evidence.get("named_exception") is True,
    )
    _require(
        top_reason == expected_reason
        and top_reason.count(PATH_RECONCILIATION_MARKER) == 1,
        f"dynamic path reconciliation reason is not canonical for {key}",
        errors,
    )
    _require(
        row.get("exact_next_gate") == next_gate,
        f"dynamic path reconciliation erased its stock-specific next gate for {key}",
        errors,
    )
    resolution = row.get("economic_resolution")
    if isinstance(resolution, dict):
        _require(
            resolution.get(PATH_CONTEXT_FIELD) == context,
            f"dynamic economic resolution lost its stock-specific path context for {key}",
            errors,
        )


def _no_reentry_decision_gaps(
    identity_row: dict[str, Any],
    decision: Any,
    reference_time: datetime | None,
    *,
    require_fully_closed: bool = True,
) -> list[str]:
    """Validate a time-bounded exact-sale decision that closes recovery."""

    if not isinstance(decision, dict):
        return ["structured no-reentry decision is missing"]

    gaps: list[str] = []
    required_text = (
        "decision_id",
        "decision_basis",
        "thesis_evidence",
        "event_evidence",
        "technical_evidence",
        "path_evidence",
    )
    for field in required_text:
        if not str(decision.get(field) or "").strip():
            gaps.append(f"{field} is missing")

    for field in ("tenant_session_id", "account_id", "orderbook_id", "sale_date"):
        expected = str(identity_row.get(field) or "")
        actual = str(decision.get(field) or "")
        if not expected or actual != expected:
            gaps.append(f"{field} does not match the exact sold slice")

    for field in ("sale_lot_id", "sale_transaction_id", "sale_timestamp"):
        expected = str(identity_row.get(field) or "")
        actual = str(decision.get(field) or "")
        if expected and actual != expected:
            gaps.append(f"{field} does not match the exact sale lot")

    sold_quantity = identity_row.get("sold_quantity")
    decision_sold_quantity = decision.get("sold_quantity")
    closed_quantity = decision.get("closed_quantity")
    if not _is_positive_integer(sold_quantity):
        gaps.append("sold quantity is not a positive exact integer")
    if decision_sold_quantity != sold_quantity:
        gaps.append("decision sold quantity does not match the exact sold slice")
    if closed_quantity != sold_quantity:
        gaps.append("closed quantity does not equal the exact sold quantity")
    if require_fully_closed and identity_row.get("remaining_open_quantity") != 0:
        gaps.append("remaining open quantity is not zero")

    original_sold_quantity = identity_row.get("original_sold_quantity")
    recovered_before_decision = identity_row.get("recovered_before_decision_quantity")
    if original_sold_quantity is not None:
        if decision.get("original_sold_quantity") != original_sold_quantity:
            gaps.append("original sold quantity does not match the immutable sale lot")
        if decision.get("recovered_before_decision_quantity") != recovered_before_decision:
            gaps.append("recovered-before-decision quantity does not match prior allocations")
        if (
            _is_positive_integer(original_sold_quantity)
            and _is_nonnegative_integer(recovered_before_decision)
            and _is_positive_integer(sold_quantity)
        ):
            residual_after = original_sold_quantity - recovered_before_decision - sold_quantity
            if require_fully_closed and residual_after != 0:
                gaps.append("terminal decision slice does not reconcile to the original sale lot")
            elif not require_fully_closed:
                if residual_after < 0:
                    gaps.append("terminal decision overcloses the original sale lot")
                if decision.get("remaining_after_decision_quantity") != residual_after:
                    gaps.append("terminal decision remaining quantity does not reconcile")
                if identity_row.get("remaining_open_quantity") != residual_after:
                    gaps.append("terminal decision residual differs from the current sale lot")

    sale_date = _artifact_date(identity_row.get("sale_date"))
    if sale_date is None:
        gaps.append("sale date is invalid")

    decision_at = _artifact_time(decision.get("decision_at"))
    revalidated_at = _artifact_time(decision.get("last_revalidated_at"))
    expires_at = _artifact_time(decision.get("expires_at"))
    if decision_at is None:
        gaps.append("decision_at is invalid")
    if revalidated_at is None:
        gaps.append("last_revalidated_at is invalid")
    if expires_at is None:
        gaps.append("expires_at is invalid")
    if reference_time is None:
        gaps.append("artifact reference time is invalid")

    timestamps = [
        value
        for value in (decision_at, revalidated_at, expires_at, reference_time)
        if value is not None
    ]
    timezone_shapes = {
        value.utcoffset() is not None
        for value in timestamps
    }
    if len(timezone_shapes) > 1:
        gaps.append("decision timestamps and artifact reference time use incompatible timezone forms")
    elif decision_at is not None and revalidated_at is not None and expires_at is not None:
        if sale_date is not None and decision_at.date() < sale_date:
            gaps.append("decision predates the exact sale")
        if revalidated_at < decision_at:
            gaps.append("last revalidation predates the decision")
        if expires_at <= revalidated_at:
            gaps.append("expiry does not follow the last revalidation")
        elif expires_at - revalidated_at > NO_REENTRY_MAX_VALIDITY:
            gaps.append("expiry exceeds the 14-day no-reentry validity ceiling")
        if reference_time is not None:
            if revalidated_at > reference_time:
                gaps.append("last revalidation is later than the artifact review")
            if expires_at <= reference_time:
                gaps.append("no-reentry decision is expired")

    if decision.get("newer_evidence_reviewed") is not True:
        gaps.append("newer evidence was not explicitly reviewed")
    if decision.get("contradiction_status") != "NONE":
        gaps.append("newer evidence contradicts or has not cleared the no-reentry decision")
    return list(dict.fromkeys(gaps))


def _is_terminal_no_reentry_dynamic_row(row: dict[str, Any]) -> bool:
    reason = str(row.get("coverage_reason") or "").lower()
    return (
        isinstance(row.get("no_reentry_decision"), dict)
        or "no-reentry" in reason
        or "no re-entry" in reason
        or (
            row.get("low_exposure_decision") == "EXIT_OR_NO_REENTRY_REVIEW"
            and row.get("buyback_coverage_state") == "LEDGER_ONLY"
            and row.get("stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET"
        )
    )


def _remediation_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(row.get("tenant_session_id") or ""),
        str(row.get("account_id") or ""),
        str(row.get("orderbook_id") or ""),
    )


def _path_evidence_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return _remediation_key(row)


def _expected_path_state(*, crossed: bool, named: bool) -> str:
    if crossed and named:
        return "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"
    if crossed:
        return "MISSED_PATH_REPAIR_REQUIRED"
    return "LADDER_GAP_PERCENTAGE_NOT_SET"


def _validate_embedded_path_evidence(
    evidence: Any,
    *,
    key: tuple[str, str, str],
    expected_quantity: Any,
) -> list[str]:
    """Validate the percentage-only path link embedded in a governed row."""

    errors: list[str] = []
    if not isinstance(evidence, dict):
        return [f"complete-path evidence is missing for {key}"]
    required = {
        "source",
        "source_generated_at",
        "chart_from",
        "chart_to",
        "chart_point_count",
        "remaining_open_quantity",
        "remaining_open_lot_count",
        "open_sale_transaction_ids",
        "active_buy_quantity",
        "sale_attributed_active_buy_quantity",
        "maximum_open_lot_drop_percent",
        "current_drop_below_weighted_marker_percent",
        "open_lots_crossing_8pct_alarm",
        "crossed_8pct_review_alarm",
        "technical",
        "rsi",
        "atr20_percent_of_current_close",
        "named_exception",
        "path_state",
    }
    _require(required.issubset(evidence), f"complete-path evidence fields are missing for {key}", errors)
    _require(
        "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_" in str(evidence.get("source") or ""),
        f"complete-path source is invalid for {key}",
        errors,
    )
    _require(
        _artifact_time(evidence.get("source_generated_at")) is not None,
        f"complete-path source timestamp is invalid for {key}",
        errors,
    )
    _require(
        evidence.get("remaining_open_quantity") == expected_quantity
        and _is_positive_integer(evidence.get("remaining_open_quantity")),
        f"complete-path quantity does not match the governed open quantity for {key}",
        errors,
    )
    lot_count = evidence.get("remaining_open_lot_count")
    transaction_ids = evidence.get("open_sale_transaction_ids")
    _require(_is_positive_integer(lot_count), f"complete-path open-lot count is invalid for {key}", errors)
    _require(
        isinstance(transaction_ids, list)
        and len(transaction_ids) == lot_count
        and all(bool(str(value or "")) for value in transaction_ids)
        and len(transaction_ids) == len(set(transaction_ids)),
        f"complete-path sale transaction ids are invalid for {key}",
        errors,
    )
    active_buy = evidence.get("active_buy_quantity")
    attributed_buy = evidence.get("sale_attributed_active_buy_quantity")
    _require(_is_nonnegative_integer(active_buy), f"complete-path active BUY quantity is invalid for {key}", errors)
    _require(
        _is_nonnegative_integer(attributed_buy)
        and (not _is_nonnegative_integer(active_buy) or attributed_buy <= active_buy),
        f"complete-path sale-attributed BUY quantity is invalid for {key}",
        errors,
    )
    _require(
        _is_positive_integer(evidence.get("chart_point_count")),
        f"complete-path chart point count is invalid for {key}",
        errors,
    )
    maximum = evidence.get("maximum_open_lot_drop_percent")
    current = evidence.get("current_drop_below_weighted_marker_percent")
    _require(
        isinstance(maximum, (int, float)) and not isinstance(maximum, bool),
        f"complete-path maximum drop is invalid for {key}",
        errors,
    )
    _require(
        isinstance(current, (int, float)) and not isinstance(current, bool),
        f"complete-path current marker drop is invalid for {key}",
        errors,
    )
    crossing_count = evidence.get("open_lots_crossing_8pct_alarm")
    _require(
        _is_nonnegative_integer(crossing_count) and (not _is_positive_integer(lot_count) or crossing_count <= lot_count),
        f"complete-path crossing count is invalid for {key}",
        errors,
    )
    crossed = evidence.get("crossed_8pct_review_alarm")
    named = evidence.get("named_exception")
    _require(isinstance(crossed, bool), f"complete-path crossing flag is invalid for {key}", errors)
    _require(isinstance(named, bool), f"complete-path named flag is invalid for {key}", errors)
    if isinstance(crossed, bool) and _is_nonnegative_integer(crossing_count):
        _require(
            crossed == (crossing_count > 0),
            f"complete-path crossing flag does not match its lot count for {key}",
            errors,
        )
    if isinstance(crossed, bool) and isinstance(maximum, (int, float)) and not isinstance(maximum, bool):
        _require(
            crossed == (float(maximum) >= 8.0),
            f"complete-path 8 percent alarm does not match maximum drawdown for {key}",
            errors,
        )
    if isinstance(crossed, bool) and isinstance(named, bool):
        _require(
            evidence.get("path_state") == _expected_path_state(crossed=crossed, named=named),
            f"complete-path state is inconsistent for {key}",
            errors,
        )
    return errors


def validate_r17_open_path_evidence(payload: dict[str, Any]) -> list[str]:
    """Validate the authenticated open-lot price-path source itself."""

    errors: list[str] = []
    rows = payload.get("rows", [])
    summary = payload.get("summary", {})
    _require(
        payload.get("artifact") == "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE",
        "R17 open-sale path artifact id missing",
        errors,
    )
    _require(payload.get("schema_version") == 1, "R17 open-sale path schema version must be 1", errors)
    _require(payload.get("authority") == "ANALYSIS_ONLY", "R17 open-sale path must remain analysis-only", errors)
    _require(payload.get("broker_mutation") is False, "R17 open-sale path broker mutation must be false", errors)
    _require(_artifact_time(payload.get("generated_at")) is not None, "R17 open-sale path generated_at invalid", errors)
    _require(isinstance(rows, list) and bool(rows), "R17 open-sale path rows must be non-empty", errors)
    if not isinstance(rows, list):
        return errors

    keys: list[tuple[str, str, str]] = []
    total_lots = 0
    total_quantity = 0
    crossed_rows = 0
    crossed_lots = 0
    named_crossed_rows = 0
    for row in rows:
        if not isinstance(row, dict):
            errors.append("R17 open-sale path contains a non-object row")
            continue
        key = _path_evidence_key(row)
        keys.append(key)
        _require(key[:2] in EXPECTED_DYNAMIC_SCOPES and bool(key[2]), f"R17 open-sale path scope invalid for {key}", errors)
        remaining = row.get("remaining_open_quantity")
        lot_count = row.get("remaining_open_lot_count")
        lots = row.get("exact_lots")
        _require(_is_positive_integer(remaining), f"R17 open-sale path quantity invalid for {key}", errors)
        _require(_is_positive_integer(lot_count), f"R17 open-sale path lot count invalid for {key}", errors)
        _require(isinstance(lots, list) and len(lots) == lot_count, f"R17 open-sale path lots mismatch for {key}", errors)
        if not isinstance(lots, list):
            continue
        lot_quantity = 0
        lot_crossings = 0
        transaction_ids: list[str] = []
        maximums: list[float] = []
        for lot in lots:
            if not isinstance(lot, dict):
                errors.append(f"R17 open-sale path contains a non-object lot for {key}")
                continue
            quantity = lot.get("remaining_open_quantity")
            maximum = lot.get("maximum_drop_below_marker_percent")
            transaction_ids.append(str(lot.get("sale_transaction_id") or ""))
            if _is_positive_integer(quantity):
                lot_quantity += quantity
            else:
                errors.append(f"R17 open-sale path lot quantity invalid for {key}")
            if isinstance(maximum, (int, float)) and not isinstance(maximum, bool):
                maximums.append(float(maximum))
            else:
                errors.append(f"R17 open-sale path lot maximum drop invalid for {key}")
            lot_crossings += lot.get("crossed_8pct_review_alarm") is True
        _require(
            bool(transaction_ids)
            and all(transaction_ids)
            and len(transaction_ids) == len(set(transaction_ids)),
            f"R17 open-sale path transaction ids invalid for {key}",
            errors,
        )
        _require(lot_quantity == remaining, f"R17 open-sale path lot quantity mismatch for {key}", errors)
        _require(
            row.get("open_lots_crossing_8pct_alarm") == lot_crossings,
            f"R17 open-sale path crossing count mismatch for {key}",
            errors,
        )
        active_buy = row.get("active_buy_quantity")
        attributed_buy = row.get("sale_attributed_active_buy_quantity")
        _require(_is_nonnegative_integer(active_buy), f"R17 open-sale path active BUY invalid for {key}", errors)
        _require(
            _is_nonnegative_integer(attributed_buy)
            and (not _is_nonnegative_integer(active_buy) or attributed_buy <= active_buy),
            f"R17 open-sale path sale-attributed BUY invalid for {key}",
            errors,
        )
        crossed = row.get("crossed_8pct_review_alarm") is True
        named = row.get("named_exception") is True
        _require(crossed == (lot_crossings > 0), f"R17 open-sale path crossing state mismatch for {key}", errors)
        maximum = row.get("maximum_open_lot_drop_percent")
        if maximums and isinstance(maximum, (int, float)) and not isinstance(maximum, bool):
            _require(abs(float(maximum) - max(maximums)) <= 0.0001, f"R17 open-sale path maximum mismatch for {key}", errors)
            _require(crossed == (float(maximum) >= 8.0), f"R17 open-sale path alarm mismatch for {key}", errors)
        else:
            errors.append(f"R17 open-sale path row maximum drop invalid for {key}")
        _require(
            row.get("path_state") == _expected_path_state(crossed=crossed, named=named),
            f"R17 open-sale path state mismatch for {key}",
            errors,
        )
        total_lots += int(lot_count or 0)
        total_quantity += int(remaining or 0)
        crossed_rows += crossed
        crossed_lots += lot_crossings
        named_crossed_rows += crossed and named

    _require(len(keys) == len(set(keys)), "R17 open-sale path contains duplicate exact rows", errors)
    expected_summary = {
        "exact_account_rows": len(rows),
        "unique_orderbooks": len({key[2] for key in keys}),
        "exact_open_sale_lots": total_lots,
        "remaining_open_quantity": total_quantity,
        "rows_crossing_8pct_review_alarm": crossed_rows,
        "lots_crossing_8pct_review_alarm": crossed_lots,
        "named_exception_rows_with_crossing": named_crossed_rows,
        "path_or_marker_errors": 0,
    }
    for field, expected in expected_summary.items():
        _require(summary.get(field) == expected, f"R17 open-sale path summary {field} mismatch", errors)
    return errors


def _allocation_source_totals(
    allocations: Any,
    *,
    lot_ids: set[str],
    source_id_field: str,
    label: str,
    key: tuple[str, str, str],
    errors: list[str],
    require_normalization: bool = False,
) -> dict[str, int]:
    """Validate exact source-to-lot allocations and return per-lot totals."""

    if not isinstance(allocations, list):
        errors.append(f"{label} must be a list for {key}")
        return {}

    allocation_ids: set[str] = set()
    source_quantities: dict[str, int] = {}
    allocated_by_source: dict[str, int] = defaultdict(int)
    allocated_by_lot: dict[str, int] = defaultdict(int)
    source_lot_pairs: set[tuple[str, str]] = set()
    for allocation in allocations:
        if not isinstance(allocation, dict):
            errors.append(f"{label} contains a non-object row for {key}")
            continue
        allocation_id = str(allocation.get("allocation_id") or "")
        source_id = str(allocation.get(source_id_field) or "")
        lot_id = str(allocation.get("sale_lot_id") or "")
        quantity = allocation.get("quantity")
        source_quantity = allocation.get("source_quantity")
        _require(bool(allocation_id), f"{label} allocation id missing for {key}", errors)
        _require(bool(source_id), f"{label} source id missing for {key}", errors)
        _require(lot_id in lot_ids, f"{label} references an unknown sale lot for {key}", errors)
        _require(_is_positive_integer(quantity), f"{label} quantity must be a positive integer for {key}", errors)
        _require(
            _is_positive_integer(source_quantity),
            f"{label} source quantity must be a positive integer for {key}",
            errors,
        )
        if require_normalization:
            raw_source_quantity = allocation.get("raw_source_quantity")
            normalization_factor = allocation.get("quantity_normalization_factor")
            _require(
                _is_positive_integer(raw_source_quantity),
                f"{label} raw source quantity must be a positive integer for {key}",
                errors,
            )
            _require(
                _is_positive_number(normalization_factor),
                f"{label} normalization factor must be positive for {key}",
                errors,
            )
            if _is_positive_integer(raw_source_quantity) and _is_positive_number(normalization_factor):
                _require(
                    raw_source_quantity * normalization_factor == source_quantity,
                    f"{label} normalized source quantity is inconsistent for {key}",
                    errors,
                )
        _require(allocation_id not in allocation_ids, f"{label} allocation id is duplicated for {key}", errors)
        pair = (source_id, lot_id)
        _require(pair not in source_lot_pairs, f"{label} source-to-lot allocation is duplicated for {key}", errors)
        allocation_ids.add(allocation_id)
        source_lot_pairs.add(pair)
        if source_id in source_quantities:
            _require(
                source_quantities[source_id] == source_quantity,
                f"{label} source quantity changes between allocations for {key}",
                errors,
            )
        elif _is_positive_integer(source_quantity):
            source_quantities[source_id] = source_quantity
        if _is_positive_integer(quantity):
            allocated_by_source[source_id] += quantity
            allocated_by_lot[lot_id] += quantity

    for source_id, quantity in allocated_by_source.items():
        _require(
            quantity <= source_quantities.get(source_id, 0),
            f"{label} source {source_id} is overallocated for {key}",
            errors,
        )
    return dict(allocated_by_lot)


def _inventory_totals(
    inventory: Any,
    *,
    source_id_field: str,
    label: str,
    key: tuple[str, str, str],
    errors: list[str],
) -> tuple[int, set[str]]:
    """Validate explicitly unattributed inventory without treating it as recovery."""

    if not isinstance(inventory, list):
        errors.append(f"{label} must be a list for {key}")
        return 0, set()
    total = 0
    source_ids: set[str] = set()
    for item in inventory:
        if not isinstance(item, dict):
            errors.append(f"{label} contains a non-object row for {key}")
            continue
        source_id = str(item.get(source_id_field) or "")
        quantity = item.get("quantity")
        _require(bool(source_id), f"{label} source id missing for {key}", errors)
        _require(_is_positive_integer(quantity), f"{label} quantity must be a positive integer for {key}", errors)
        _require(source_id not in source_ids, f"{label} source id is duplicated for {key}", errors)
        source_ids.add(source_id)
        if _is_positive_integer(quantity):
            total += quantity
    return total, source_ids


def _validate_recovery_cycle(
    row: dict[str, Any],
    reference_time: datetime | None,
    schema_version: int = 2,
) -> list[str]:
    """Validate a complete multi-sale recovery cycle for one account/instrument."""

    errors: list[str] = []
    key = _remediation_key(row)
    cycle_id = str(row.get("recovery_cycle_id") or "")
    boundary = row.get("cycle_boundary_evidence")
    state = str(row.get("state") or "")
    unproven_envelope = False
    _require(bool(cycle_id), f"recovery cycle id missing for {key}", errors)
    _require(isinstance(boundary, dict), f"cycle boundary evidence missing for {key}", errors)
    if isinstance(boundary, dict):
        boundary_status = str(boundary.get("boundary_status") or "")
        unproven_envelope = boundary_status == "UNPROVEN_CONSERVATIVE_ENVELOPE"
        _require(boundary.get("exact_account_scope") is True, f"cycle account scope is not exact for {key}", errors)
        if unproven_envelope:
            _require(
                state.startswith("REPAIR_REQUIRED"),
                f"an unproven recovery envelope must remain REPAIR_REQUIRED for {key}",
                errors,
            )
            _require(
                boundary.get("truncation_risk") is True,
                f"an unproven recovery envelope must preserve truncation risk for {key}",
                errors,
            )
            _require(
                boundary.get("all_sale_transactions_in_cycle_included") is False,
                f"an unproven recovery envelope must not claim a complete cycle for {key}",
                errors,
            )
            _require(
                boundary.get("all_selected_sale_transactions_in_envelope_included") is True,
                f"an unproven recovery envelope does not include every selected sale for {key}",
                errors,
            )
        else:
            _require(boundary.get("truncation_risk") is False, f"cycle transaction history is truncated for {key}", errors)
            _require(
                boundary.get("all_sale_transactions_in_cycle_included") is True,
                f"cycle does not prove that every sale transaction is included for {key}",
                errors,
            )
        for field in ("source", "cycle_start", "cycle_end", "boundary_basis"):
            _require(bool(str(boundary.get(field) or "").strip()), f"cycle boundary {field} missing for {key}", errors)

    lots = row.get("sale_lots")
    _require(isinstance(lots, list) and bool(lots), f"sale lots must be a non-empty list for {key}", errors)
    if not isinstance(lots, list) or not lots:
        return errors

    lot_ids: set[str] = set()
    transaction_ids: set[str] = set()
    lot_by_id: dict[str, dict[str, Any]] = {}
    raw_sold_total = 0
    for lot in lots:
        if not isinstance(lot, dict):
            errors.append(f"sale lots contain a non-object row for {key}")
            continue
        lot_id = str(lot.get("sale_lot_id") or "")
        transaction_id = str(lot.get("sale_transaction_id") or "")
        timestamp = str(lot.get("sale_timestamp") or "")
        _require(bool(lot_id), f"sale lot id missing for {key}", errors)
        _require(bool(transaction_id), f"sale transaction id missing for {key}", errors)
        _require(_artifact_time(timestamp) is not None, f"sale timestamp invalid for {key}", errors)
        _require(_is_positive_integer(lot.get("sold_quantity")), f"sale lot quantity invalid for {key}", errors)
        if schema_version >= 3:
            raw_sold_quantity = lot.get("raw_sold_quantity")
            normalization_factor = lot.get("quantity_normalization_factor")
            _require(
                _is_positive_integer(raw_sold_quantity),
                f"sale lot raw quantity invalid for {key}",
                errors,
            )
            _require(
                _is_positive_number(normalization_factor),
                f"sale lot normalization factor invalid for {key}",
                errors,
            )
            if _is_positive_integer(raw_sold_quantity) and _is_positive_number(normalization_factor):
                _require(
                    raw_sold_quantity * normalization_factor == lot.get("sold_quantity"),
                    f"sale lot normalized quantity is inconsistent for {key}",
                    errors,
                )
                raw_sold_total += raw_sold_quantity
        _require(lot_id not in lot_ids, f"sale lot id is duplicated for {key}", errors)
        _require(transaction_id not in transaction_ids, f"sale transaction id is duplicated for {key}", errors)
        lot_ids.add(lot_id)
        transaction_ids.add(transaction_id)
        lot_by_id[lot_id] = lot

    fill_allocations = row.get("qualifying_fill_allocations")
    active_allocations = row.get("active_recovery_allocations")
    fill_by_lot = _allocation_source_totals(
        fill_allocations,
        lot_ids=lot_ids,
        source_id_field="buy_transaction_id",
        label="qualifying fill allocations",
        key=key,
        errors=errors,
        require_normalization=schema_version >= 3,
    )
    active_by_lot = _allocation_source_totals(
        active_allocations,
        lot_ids=lot_ids,
        source_id_field="stop_loss_id",
        label="active recovery allocations",
        key=key,
        errors=errors,
    )
    pre_sale_total, pre_sale_ids = _inventory_totals(
        row.get("pre_sale_active_buy_inventory"),
        source_id_field="stop_loss_id",
        label="pre-sale active BUY inventory",
        key=key,
        errors=errors,
    )
    unattributed_active_total, unattributed_active_ids = _inventory_totals(
        row.get("unattributed_active_buy_inventory"),
        source_id_field="stop_loss_id",
        label="unattributed active BUY inventory",
        key=key,
        errors=errors,
    )
    unattributed_fill_total, unattributed_fill_ids = _inventory_totals(
        row.get("unattributed_later_buy_inventory"),
        source_id_field="buy_transaction_id",
        label="unattributed later BUY inventory",
        key=key,
        errors=errors,
    )
    non_recovery_buy_total = 0
    if schema_version >= 3:
        non_recovery_buy_total, _ = _inventory_totals(
            row.get("non_recovery_buy_inventory"),
            source_id_field="buy_transaction_id",
            label="non-recovery BUY inventory",
            key=key,
            errors=errors,
        )
    allocated_stop_ids = {
        str(item.get("stop_loss_id") or "")
        for item in active_allocations or []
        if isinstance(item, dict)
    }
    allocated_buy_ids = {
        str(item.get("buy_transaction_id") or "")
        for item in fill_allocations or []
        if isinstance(item, dict)
    }
    _require(
        not (allocated_stop_ids & (pre_sale_ids | unattributed_active_ids)),
        f"active BUY source is both sale-attributed and unattributed for {key}",
        errors,
    )
    _require(
        not (pre_sale_ids & unattributed_active_ids),
        f"active BUY source is classified in two non-recovery inventories for {key}",
        errors,
    )
    _require(
        not (allocated_buy_ids & unattributed_fill_ids),
        f"BUY fill is both sale-attributed and unattributed for {key}",
        errors,
    )
    active_source_quantities: dict[str, int] = {}
    active_allocated_quantities: dict[str, int] = defaultdict(int)
    for allocation in active_allocations or []:
        if not isinstance(allocation, dict):
            continue
        stop_loss_id = str(allocation.get("stop_loss_id") or "")
        source_quantity = allocation.get("source_quantity")
        if stop_loss_id and _is_positive_integer(source_quantity):
            if stop_loss_id in active_source_quantities:
                _require(
                    active_source_quantities[stop_loss_id] == source_quantity,
                    f"active recovery source quantity changes between allocations for {key}",
                    errors,
                )
            else:
                active_source_quantities[stop_loss_id] = source_quantity
            active_allocated_quantities[stop_loss_id] += int(allocation.get("quantity", 0) or 0)
        if allocation.get("allocation_method") == "REVIEWED_EXACT_STOP_TO_LOT_R19":
            _require(
                bool(str(allocation.get("strategy_intent") or "").strip())
                and bool(str(allocation.get("strategy_reason") or "").strip()),
                f"R19 active recovery allocation lacks strategy intent or reason for {key}",
                errors,
            )
    for stop_loss_id, source_quantity in active_source_quantities.items():
        _require(
            active_allocated_quantities.get(stop_loss_id) == source_quantity,
            f"active recovery stop source is not fully attributed for {key}/{stop_loss_id}",
            errors,
        )

    mixed_resolution = row.get("mixed_lot_resolution")
    if mixed_resolution is not None:
        _require(isinstance(mixed_resolution, dict), f"R19 mixed-lot resolution is not an object for {key}", errors)
        mixed_schema = (
            int(mixed_resolution.get("schema_version", 0) or 0)
            if isinstance(mixed_resolution, dict)
            else 0
        )
        events = row.get("qualifying_fill_reallocation_events", [])
        _require(isinstance(events, list), f"R19 fill reallocation events must be a list for {key}", errors)
        event_ids: set[str] = set()
        for event in events if isinstance(events, list) else []:
            if not isinstance(event, dict):
                errors.append(f"R19 fill reallocation event is not an object for {key}")
                continue
            event_id = str(event.get("reallocation_id") or "")
            source_lot_id = str(event.get("source_sale_lot_id") or "")
            target_lot_id = str(event.get("target_sale_lot_id") or "")
            _require(
                bool(event_id) and event_id not in event_ids,
                f"R19 fill reallocation id is missing or duplicated for {key}",
                errors,
            )
            _require(
                source_lot_id in lot_ids and target_lot_id in lot_ids and source_lot_id != target_lot_id,
                f"R19 fill reallocation references invalid lots for {key}",
                errors,
            )
            _require(
                _is_positive_integer(event.get("quantity")),
                f"R19 fill reallocation quantity is invalid for {key}",
                errors,
            )
            if event.get("target_allocation_id"):
                before = event.get("target_quantity_before")
                after = event.get("target_quantity_after")
                target_allocation_id = str(event.get("target_allocation_id") or "")
                _require(
                    bool(target_allocation_id)
                    and _is_positive_integer(before)
                    and _is_positive_integer(after)
                    and int(after) - int(before) == int(event.get("quantity", 0) or 0),
                    f"R31 fill reallocation target delta is invalid for {key}",
                    errors,
                )
                matching_targets = [
                    allocation
                    for allocation in fill_allocations or []
                    if isinstance(allocation, dict)
                    and allocation.get("allocation_id") == target_allocation_id
                    and allocation.get("buy_transaction_id") == event.get("buy_transaction_id")
                    and allocation.get("sale_lot_id") == target_lot_id
                    and allocation.get("quantity") == after
                    and event_id in (allocation.get("reviewed_reallocation_ids") or [])
                ]
            else:
                matching_targets = [
                    allocation
                    for allocation in fill_allocations or []
                    if isinstance(allocation, dict)
                    and allocation.get("allocation_id") == event_id
                    and allocation.get("buy_transaction_id") == event.get("buy_transaction_id")
                    and allocation.get("sale_lot_id") == target_lot_id
                    and allocation.get("quantity") == event.get("quantity")
                    and allocation.get("allocation_method") == "REVIEWED_EXACT_LOT_REALLOCATION_R19"
                ]
            _require(
                len(matching_targets) == 1,
                f"R19 fill reallocation does not match one exact target allocation for {key}",
                errors,
            )
            event_ids.add(event_id)
        if isinstance(mixed_resolution, dict):
            _require(
                mixed_resolution.get("schema_version") in {2, 3}
                and mixed_resolution.get("broker_mutation") is False,
                f"R19 mixed-lot resolution authority is invalid for {key}",
                errors,
            )
            decision_events = [
                event
                for event in events
                if isinstance(event, dict)
                and event.get("decision_id") == mixed_resolution.get("decision_id")
            ]
            if mixed_schema == 2 and not decision_events:
                decision_events = events if isinstance(events, list) else []
            _require(
                mixed_resolution.get("fill_reallocation_count") == len(decision_events),
                f"R19 fill reallocation count mismatch for {key}",
                errors,
            )
            _require(
                mixed_resolution.get("active_allocation_count")
                == sum(
                    allocation.get("decision_id") == mixed_resolution.get("decision_id")
                    for allocation in active_allocations or []
                    if isinstance(allocation, dict)
                ),
                f"R19 active allocation count mismatch for {key}",
                errors,
            )

    sold_total = 0
    fill_total = 0
    active_total = 0
    closed_total = 0
    remaining_total = 0
    closure_ids: set[str] = set()
    for lot_id, lot in lot_by_id.items():
        sold = lot.get("sold_quantity")
        filled = fill_by_lot.get(lot_id, 0)
        active = active_by_lot.get(lot_id, 0)
        decision = lot.get("no_reentry_decision")
        closure_decisions = lot.get("terminal_closure_decisions", [])
        if not isinstance(closure_decisions, list):
            errors.append(f"sale-lot terminal closure decisions must be a list for {key}/{lot_id}")
            closure_decisions = []
        _require(
            not (isinstance(decision, dict) and closure_decisions),
            f"sale lot mixes legacy and R19 terminal decisions for {key}/{lot_id}",
            errors,
        )
        closed = (
            decision.get("closed_quantity", 0)
            if isinstance(decision, dict)
            else sum(
                int(item.get("closed_quantity", 0) or 0)
                for item in closure_decisions
                if isinstance(item, dict)
            )
        )
        remaining = lot.get("remaining_open_quantity")
        for field in (
            "qualifying_filled_quantity",
            "active_recovery_quantity",
            "closed_no_reentry_quantity",
            "remaining_open_quantity",
        ):
            _require(_is_nonnegative_integer(lot.get(field)), f"sale lot {field} is invalid for {key}", errors)
        _require(lot.get("qualifying_filled_quantity") == filled, f"sale lot fill allocation mismatch for {key}", errors)
        _require(lot.get("active_recovery_quantity") == active, f"sale lot active allocation mismatch for {key}", errors)
        _require(lot.get("closed_no_reentry_quantity") == closed, f"sale lot no-reentry quantity mismatch for {key}", errors)
        if all(_is_nonnegative_integer(value) for value in (filled, active, closed, remaining)) and _is_positive_integer(sold):
            _require(sold == filled + active + closed + remaining, f"sale lot quantity parity failed for {key}", errors)
        if isinstance(decision, dict):
            recovered_before_decision = filled + active
            identity = {
                "tenant_session_id": key[0],
                "account_id": key[1],
                "orderbook_id": key[2],
                "sale_lot_id": lot_id,
                "sale_transaction_id": lot.get("sale_transaction_id"),
                "sale_timestamp": lot.get("sale_timestamp"),
                "sale_date": str(lot.get("sale_timestamp") or "")[:10],
                "sold_quantity": closed,
                "remaining_open_quantity": remaining,
                "original_sold_quantity": sold,
                "recovered_before_decision_quantity": recovered_before_decision,
            }
            for gap in _no_reentry_decision_gaps(identity, decision, reference_time):
                errors.append(f"sale-lot no-reentry decision is invalid for {key}/{lot_id}: {gap}")
        if closure_decisions:
            prior_terminal_closed = 0
            prior_decision_at: datetime | None = None
            for closure_decision in closure_decisions:
                if not isinstance(closure_decision, dict):
                    errors.append(f"sale-lot terminal closure is not an object for {key}/{lot_id}")
                    continue
                closure_id = str(closure_decision.get("decision_id") or "")
                _require(
                    bool(closure_id) and closure_id not in closure_ids,
                    f"R19 terminal closure id is missing or duplicated for {key}/{lot_id}",
                    errors,
                )
                closure_ids.add(closure_id)
                closure_quantity = closure_decision.get("closed_quantity")
                recovered_before = filled + active + prior_terminal_closed
                remaining_after = (
                    sold - recovered_before - closure_quantity
                    if _is_positive_integer(sold)
                    and _is_nonnegative_integer(recovered_before)
                    and _is_positive_integer(closure_quantity)
                    else None
                )
                identity = {
                    "tenant_session_id": key[0],
                    "account_id": key[1],
                    "orderbook_id": key[2],
                    "sale_lot_id": lot_id,
                    "sale_transaction_id": lot.get("sale_transaction_id"),
                    "sale_timestamp": lot.get("sale_timestamp"),
                    "sale_date": str(lot.get("sale_timestamp") or "")[:10],
                    "sold_quantity": closure_quantity,
                    "remaining_open_quantity": remaining_after,
                    "original_sold_quantity": sold,
                    "recovered_before_decision_quantity": recovered_before,
                }
                for gap in _no_reentry_decision_gaps(
                    identity,
                    closure_decision,
                    reference_time,
                    require_fully_closed=False,
                ):
                    errors.append(f"R19 sale-lot terminal closure is invalid for {key}/{lot_id}: {gap}")
                decision_at = _artifact_time(closure_decision.get("decision_at"))
                if (
                    prior_decision_at is not None
                    and decision_at is not None
                    and decision_at < prior_decision_at
                ):
                    errors.append(
                        f"R19 sale-lot terminal closures are not chronological for {key}/{lot_id}"
                    )
                if decision_at is not None:
                    prior_decision_at = decision_at
                if _is_positive_integer(closure_quantity):
                    prior_terminal_closed += int(closure_quantity)
            _require(
                prior_terminal_closed == closed,
                f"R19 cumulative terminal closure quantity mismatch for {key}/{lot_id}",
                errors,
            )
            if (
                _is_positive_integer(sold)
                and _is_nonnegative_integer(filled)
                and _is_nonnegative_integer(active)
                and _is_nonnegative_integer(remaining)
            ):
                _require(
                    sold - filled - active - prior_terminal_closed == remaining,
                    f"R19 cumulative terminal closure residual mismatch for {key}/{lot_id}",
                    errors,
                )
        sold_total += int(sold or 0)
        fill_total += filled
        active_total += active
        closed_total += int(closed or 0)
        remaining_total += int(remaining or 0)

    aggregate_fields = {
        "sold_quantity": sold_total,
        "later_filled_quantity": fill_total,
        "sale_attributed_active_buy_quantity": active_total,
        "closed_no_reentry_quantity": closed_total,
        "remaining_open_quantity": remaining_total,
        "pre_sale_active_buy_quantity": pre_sale_total,
        "unattributed_active_buy_quantity": unattributed_active_total,
        "unattributed_later_buy_quantity": unattributed_fill_total,
    }
    if schema_version >= 3:
        aggregate_fields["non_recovery_buy_quantity"] = non_recovery_buy_total
    for field, expected in aggregate_fields.items():
        _require(row.get(field) == expected, f"recovery cycle aggregate {field} mismatch for {key}", errors)
    if isinstance(mixed_resolution, dict):
        r19_closure_count = sum(
            len(lot.get("terminal_closure_decisions", []))
            for lot in lots
            if isinstance(lot, dict) and isinstance(lot.get("terminal_closure_decisions", []), list)
        )
        _require(
            mixed_resolution.get("terminal_closure_count") == r19_closure_count,
            f"R19 terminal closure count mismatch for {key}",
            errors,
        )
        _require(
            mixed_resolution.get("remaining_open_quantity") == remaining_total,
            f"R19 residual quantity mismatch for {key}",
            errors,
        )
    if unproven_envelope:
        _require(
            fill_total == 0 and active_total == 0 and closed_total == 0,
            f"an unproven recovery envelope cannot receive recovery or terminal credit for {key}",
            errors,
        )
        _require(
            remaining_total == sold_total,
            f"an unproven recovery envelope must preserve every selected sold share as open for {key}",
            errors,
        )
    _require(row.get("raw_sale_transaction_count") == len(lot_by_id), f"raw sale transaction count mismatch for {key}", errors)
    if schema_version >= 3:
        _require(
            row.get("raw_sale_quantity_total") == raw_sold_total,
            f"raw sale quantity total mismatch for {key}",
            errors,
        )
        _require(
            row.get("normalized_sale_quantity_total") == sold_total,
            f"normalized sale quantity total mismatch for {key}",
            errors,
        )
    else:
        _require(row.get("raw_sale_quantity_total") == sold_total, f"raw sale quantity total mismatch for {key}", errors)
    latest_timestamp = max((str(lot.get("sale_timestamp")) for lot in lot_by_id.values()), default="")
    _require(row.get("sale_date") == latest_timestamp[:10], f"latest sale date does not match the cycle for {key}", errors)
    return errors


def validate_sold_marker_remediation(payload: dict[str, Any]) -> list[str]:
    """Validate complete-path evidence without treating it as trade authority."""

    errors: list[str] = []
    rows = payload.get("rows", [])
    summary = payload.get("summary", {})
    authority = payload.get("authority", {})
    controls = payload.get("controls", [])
    verification = payload.get("verification", {})

    _require(
        payload.get("artifact") == "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
        "sold-marker remediation artifact id missing",
        errors,
    )
    schema_version = payload.get("schema_version")
    _require(schema_version in {2, 3, 4, 5}, "sold-marker remediation schema version must be 2, 3, 4 or 5", errors)
    _require(bool(str(payload.get("generated_at") or "").strip()), "sold-marker remediation generated_at missing", errors)
    remediation_reference_time = _latest_time(
        payload.get("generated_at"),
        payload.get("verified_at"),
        payload.get("path_snapshot_at"),
    )
    _require(remediation_reference_time is not None, "sold-marker remediation reference time is invalid", errors)
    _require(bool(str(payload.get("path_snapshot_at") or "").strip()), "sold-marker remediation path snapshot missing", errors)
    _require(authority.get("broker_mutation") is False, "sold-marker remediation broker mutation must be false", errors)
    _require(authority.get("paper_mutation") is False, "sold-marker remediation paper mutation must be false", errors)
    _require(authority.get("trade_authority") is False, "sold-marker remediation trade authority must be false", errors)
    _require(isinstance(rows, list), "sold-marker remediation rows must be a list", errors)
    if not isinstance(rows, list):
        return errors

    keys = [_remediation_key(row) for row in rows if isinstance(row, dict)]
    _require(len(keys) == len(rows), "sold-marker remediation contains a non-object row", errors)
    _require(len(keys) == len(set(keys)), "sold-marker remediation contains duplicate account/orderbook rows", errors)
    _require(
        all(key[:2] in EXPECTED_DYNAMIC_SCOPES and key[2] for key in keys),
        "sold-marker remediation account scope is invalid",
        errors,
    )
    _require(
        any(
            "PORTFOLIO_RAW_TRANSACTION_RECOVERY_" in str(source)
            or "PORTFOLIO_SOLD_MARKER_FULL_PATH_AUDIT_" in str(source)
            for source in payload.get("sources", [])
        ),
        "sold-marker remediation must cite authenticated transaction chronology",
        errors,
    )

    cycle_ids: list[str] = []
    total_sale_lots = 0
    multi_sale_cycles = 0
    raw_transaction_ids: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        errors.extend(_validate_recovery_cycle(row, remediation_reference_time, int(schema_version or 2)))
        if int(schema_version or 2) >= 4 and _is_positive_integer(row.get("remaining_open_quantity")):
            errors.extend(
                _validate_embedded_path_evidence(
                    row.get("full_path_evidence"),
                    key=_remediation_key(row),
                    expected_quantity=row.get("remaining_open_quantity"),
                )
            )
        cycle_ids.append(str(row.get("recovery_cycle_id") or ""))
        lots = row.get("sale_lots") if isinstance(row.get("sale_lots"), list) else []
        total_sale_lots += len(lots)
        multi_sale_cycles += len(lots) > 1
        raw_transaction_ids.extend(
            str(lot.get("sale_transaction_id") or "")
            for lot in lots
            if isinstance(lot, dict)
        )
    _require(len(cycle_ids) == len(set(cycle_ids)), "sold-marker remediation contains duplicate recovery cycle ids", errors)
    _require(
        len(raw_transaction_ids) == len(set(raw_transaction_ids)),
        "sold-marker remediation reuses a raw sale transaction across recovery cycles",
        errors,
    )

    repair_rows = [row for row in rows if str(row.get("state") or "").startswith("REPAIR_REQUIRED")]
    percentage_gap_rows = [row for row in rows if row.get("state") == "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET"]
    partial_rows = [
        row for row in rows
        if str(row.get("state") or "").startswith("PARTIAL_SOLD_SLICE_RECOVERY")
    ]
    no_reentry_rows = [row for row in rows if row.get("state") == "EXPLICIT_NO_REENTRY_CURRENT_THESIS"]
    named_path_rows = [row for row in rows if row.get("state") == "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"]
    dormant_ladder_rows = [
        row
        for row in rows
        if row.get("state") == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
    ]
    open_rows = [row for row in rows if int(row.get("remaining_open_quantity", 0) or 0) > 0]
    open_percentage_not_set_rows = [
        row
        for row in open_rows
        if row.get("recorded_stage_percentages_below_marker") is None
        or row.get("recorded_stage_percentages_below_marker") == "PERCENTAGE_NOT_SET"
    ]
    remaining_quantity = sum(int(row.get("remaining_open_quantity", 0) or 0) for row in rows)

    _require(
        summary.get("repair_required_missed_path_rows") == len(repair_rows),
        "sold-marker remediation repair count mismatch",
        errors,
    )
    expected_percentage_not_set_rows = (
        len(open_percentage_not_set_rows)
        if int(schema_version or 2) >= 4
        else len(percentage_gap_rows)
    )
    _require(
        summary.get("percentage_not_set_open_rows") == expected_percentage_not_set_rows,
        "sold-marker remediation PERCENTAGE_NOT_SET count mismatch",
        errors,
    )
    _require(
        summary.get("partial_sale_attributed_active_rows") == len(partial_rows),
        "sold-marker remediation partial-attribution count mismatch",
        errors,
    )
    _require(
        summary.get("explicit_no_reentry_rows") == len(no_reentry_rows),
        "sold-marker remediation no-reentry count mismatch",
        errors,
    )
    if int(schema_version or 2) >= 4:
        crossed_path_rows = [
            row
            for row in open_rows
            if isinstance(row.get("full_path_evidence"), dict)
            and row["full_path_evidence"].get("crossed_8pct_review_alarm") is True
        ]
        _require(
            summary.get("full_path_evidence_rows") == len(open_rows),
            "sold-marker remediation full-path evidence count mismatch",
            errors,
        )
        _require(
            summary.get("rows_crossing_8pct_review_alarm") == len(crossed_path_rows),
            "sold-marker remediation crossed-path count mismatch",
            errors,
        )
        _require(
            summary.get("sold_cycle_repair_required_rows") == len(repair_rows),
            "sold-marker remediation sold-cycle repair count mismatch",
            errors,
        )
        _require(
            summary.get("named_exception_path_review_rows") == len(named_path_rows),
            "sold-marker remediation named path-review count mismatch",
            errors,
        )
        _require(
            summary.get("material_path_open_rows") == len(percentage_gap_rows),
            "sold-marker remediation material open-path count mismatch",
            errors,
        )
        _require(
            int(summary.get("dormant_stock_specific_review_ladder_rows", 0) or 0)
            == len(dormant_ladder_rows),
            "sold-marker remediation dormant-ladder count mismatch",
            errors,
        )
        _require(
            summary.get("path_evidence_missing_rows") == 0,
            "sold-marker remediation retains missing path evidence",
            errors,
        )
        for row in open_rows:
            evidence = row.get("full_path_evidence")
            if not isinstance(evidence, dict):
                continue
            key = _remediation_key(row)
            dormant_decision = row.get("dormant_ladder_decision")
            if dormant_decision is not None:
                open_lot_ids = [
                    str(lot.get("sale_lot_id") or "")
                    for lot in row.get("sale_lots", [])
                    if isinstance(lot, dict)
                    and int(lot.get("remaining_open_quantity", 0) or 0) > 0
                ]
                for gap in _independent_dormant_ladder_decision_gaps(
                    dormant_decision,
                    tenant_session_id=row.get("tenant_session_id"),
                    account_id=row.get("account_id"),
                    orderbook_id=row.get("orderbook_id"),
                    recovery_cycle_id=row.get("recovery_cycle_id"),
                    exact_open_sale_lot_ids=open_lot_ids,
                    target_rebuild_quantity=row.get("remaining_open_quantity"),
                    stages_percent_below_sold_marker=row.get(
                        "recorded_stage_percentages_below_marker"
                    ),
                    stage_quantities=row.get("recorded_stage_quantities"),
                    allow_legacy=(
                        row.get("state")
                        == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
                    ),
                ):
                    errors.append(
                        f"sold-marker remediation independent dormant ladder is invalid for {key}: {gap}"
                    )
            crossed = evidence.get("crossed_8pct_review_alarm") is True
            named = evidence.get("named_exception") is True
            expected_state = (
                "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"
                if crossed and named
                else "REPAIR_REQUIRED_MISSED_PATH"
                if crossed
                else "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
                if row.get("state") == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
                else "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET"
            )
            _require(
                row.get("state") == expected_state,
                f"sold-marker remediation path state is inconsistent for {key}",
                errors,
            )
            if row.get("state") == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED":
                stages = row.get("recorded_stage_percentages_below_marker")
                quantities = row.get("recorded_stage_quantities")
                remaining = int(row.get("remaining_open_quantity", 0) or 0)
                _require(
                    isinstance(stages, list)
                    and 1 <= len(stages) <= 3
                    and all(isinstance(value, (int, float)) and float(value) > 0 for value in stages)
                    and all(float(left) < float(right) for left, right in zip(stages, stages[1:])),
                    f"sold-marker remediation dormant ladder percentages are invalid for {key}",
                    errors,
                )
                _require(
                    isinstance(quantities, list)
                    and isinstance(stages, list)
                    and len(quantities) == len(stages)
                    and all(isinstance(value, int) and value > 0 for value in quantities)
                    and sum(quantities) == remaining,
                    f"sold-marker remediation dormant ladder quantities are invalid for {key}",
                    errors,
                )
                if isinstance(dormant_decision, dict):
                    expected_next_gate = str(dormant_decision.get("next_review") or "").strip()
                    actual_next_gate = str(row.get("next_gate") or "").strip()
                    _require(
                        actual_next_gate == expected_next_gate,
                        f"sold-marker remediation dormant ladder next gate is stale for {key}",
                        errors,
                    )
                    _require(
                        "percentage_not_set" not in actual_next_gate.casefold(),
                        f"sold-marker remediation dormant ladder next gate contradicts quantified coverage for {key}",
                        errors,
                    )
    _require(summary.get("open_material_rows") == len(open_rows), "sold-marker remediation open-row count mismatch", errors)
    _require(
        summary.get("remaining_open_quantity_across_material_rows") == remaining_quantity,
        "sold-marker remediation remaining quantity mismatch",
        errors,
    )
    if int(schema_version or 2) >= 4:
        conclusion = str(payload.get("conclusion") or "")
        expected_conclusion_facts = (
            (
                int(summary.get("exact_account_rows_with_prior_same_account_sales", 0) or 0),
                "governed prior-sale identities",
            ),
            (int(summary.get("modeled_sale_lots", 0) or 0), "raw sale lots"),
            (int(summary.get("qualifying_filled_quantity_total", 0) or 0), "filled recovery shares"),
            (remaining_quantity, "still-open shares"),
        )
        _require(bool(conclusion), "sold-marker remediation conclusion is missing", errors)
        for value, label in expected_conclusion_facts:
            _require(
                f"{value:,} {label}" in conclusion,
                f"sold-marker remediation conclusion contradicts {label}",
                errors,
            )
    _require(
        isinstance(summary.get("exact_account_rows_with_prior_same_account_sales"), int)
        and summary.get("exact_account_rows_with_prior_same_account_sales", 0) >= len(rows),
        "sold-marker remediation full-universe count is invalid",
        errors,
    )
    unmodeled = summary.get("unmodeled_prior_sale_identity_count")
    _require(_is_nonnegative_integer(unmodeled), "unmodeled prior-sale identity count is invalid", errors)
    if _is_nonnegative_integer(unmodeled):
        _require(
            summary.get("exact_account_rows_with_prior_same_account_sales") == len(rows) + unmodeled,
            "modeled and unmodeled prior-sale identities do not reconcile",
            errors,
        )
        _require(
            summary.get("multi_sale_governance_complete") == (unmodeled == 0),
            "multi-sale governance completeness flag is inconsistent",
            errors,
        )
    _require(summary.get("modeled_recovery_cycle_rows") == len(rows), "modeled recovery-cycle count mismatch", errors)
    _require(summary.get("modeled_sale_lots") == total_sale_lots, "modeled sale-lot count mismatch", errors)
    _require(summary.get("multi_sale_recovery_cycle_rows") == multi_sale_cycles, "multi-sale cycle count mismatch", errors)
    _require(
        summary.get("all_path_active_buy_attribution_gaps_after_registry_correction") == 0,
        "sold-marker remediation retains active-BUY attribution gaps",
        errors,
    )
    _require(
        summary.get("silent_active_buy_attribution_gaps_in_material_rows") == 0,
        "sold-marker remediation retains silent material attribution gaps",
        errors,
    )
    _require(summary.get("broker_mutations") == 0, "sold-marker remediation must record zero broker mutations", errors)

    for row in no_reentry_rows:
        key = _remediation_key(row)
        for gap in _no_reentry_decision_gaps(
            {
                **row,
                "sold_quantity": row.get("closed_no_reentry_quantity"),
            },
            row.get("no_reentry_decision"),
            remediation_reference_time,
        ):
            errors.append(f"sold-marker no-reentry decision is invalid for {key}: {gap}")

    control_text = " ".join(str(control).lower() for control in controls if isinstance(control, str))
    required_control_phrases = {
        "complete authenticated price path": "complete-path control missing",
        "rebound never erases": "rebound-persistence control missing",
        "durable metadata identifies the exact account": "exact-attribution control missing",
        "percentage_not_set is fail-closed": "PERCENTAGE_NOT_SET fail-closed control missing",
        "8 percent sold-marker drawdown is a mandatory review alarm": "8 percent review-alarm control missing",
        "do not chase a rebound": "no-rebound-chasing control missing",
        "no-reentry decisions expire": "no-reentry expiry control missing",
        "every unresolved sale lot": "multi-sale lot persistence control missing",
        "pre-sale and unattributed buy inventory": "unattributed inventory separation control missing",
        "duplicate or overallocated": "allocation uniqueness control missing",
    }
    for phrase, message in required_control_phrases.items():
        _require(phrase in control_text, message, errors)

    repair_ids_by_tenant = {
        tenant: sorted(
            str(row.get("orderbook_id"))
            for row in repair_rows
            if row.get("tenant_session_id") == tenant
        )
        for tenant in (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__SECONDARY_TENANT__"))
    }
    for tenant, account in ((render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")), (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__"))):
        proof = verification.get(tenant, {})
        _require(proof.get("tenant_session_id") == tenant, f"sold-marker {tenant} tenant proof missing", errors)
        _require(proof.get("account_id") == account, f"sold-marker {tenant} account proof missing", errors)
        _require(proof.get("session_authenticated") is True, f"sold-marker {tenant} session not authenticated", errors)
        _require(proof.get("live_authorization_off") is True, f"sold-marker {tenant} authorization must be off", errors)
        _require(
            proof.get("recovery_reachability_unresolved") == 0,
            f"sold-marker {tenant} recovery reachability is unresolved",
            errors,
        )
        sold_cycle_repair_ids = set(
            str(value) for value in proof.get("sold_cycle_repair_orderbook_ids", [])
        )
        position_repair_ids = set(
            str(value) for value in proof.get("position_repair_required_orderbook_ids", [])
        )
        _require(
            sold_cycle_repair_ids == set(repair_ids_by_tenant[tenant]),
            f"sold-marker {tenant} sold-cycle repair identities are incomplete",
            errors,
        )
        if int(schema_version or 2) >= 4:
            named_path_ids = {
                str(value) for value in proof.get("named_path_review_orderbook_ids", [])
            }
            expected_named_path_ids = {
                str(row.get("orderbook_id"))
                for row in named_path_rows
                if row.get("tenant_session_id") == tenant
            }
            _require(
                named_path_ids == expected_named_path_ids,
                f"sold-marker {tenant} named path-review identities are incomplete",
                errors,
            )
        _require(
            len(position_repair_ids) == len(proof.get("position_repair_required_orderbook_ids", [])),
            f"sold-marker {tenant} position repair identities contain duplicates",
            errors,
        )
    return errors


def validate_sold_marker_universe_against_full_path(
    remediation_payload: dict[str, Any],
    full_path_payload: dict[str, Any],
) -> list[str]:
    """Prove that modeled extras do not replace full-path source identities."""

    errors: list[str] = []
    remediation_rows = remediation_payload.get("rows", [])
    full_path_rows = full_path_payload.get("rows", [])
    remediation_summary = remediation_payload.get("summary", {})
    full_path_summary = full_path_payload.get("summary", {})
    _require(isinstance(remediation_rows, list), "sold-marker remediation rows must be a list", errors)
    _require(isinstance(full_path_rows, list), "sold-marker full-path rows must be a list", errors)
    if not isinstance(remediation_rows, list) or not isinstance(full_path_rows, list):
        return errors

    remediation_keys = {
        _remediation_key(row)
        for row in remediation_rows
        if isinstance(row, dict)
    }
    full_path_keys = {
        _remediation_key(row)
        for row in full_path_rows
        if isinstance(row, dict)
    }
    _require(
        len(full_path_keys) == len(full_path_rows),
        "sold-marker full-path source contains duplicate or invalid identities",
        errors,
    )
    _require(
        full_path_summary.get("exact_account_rows") == len(full_path_keys),
        "sold-marker full-path source summary count mismatch",
        errors,
    )

    combined_keys = full_path_keys | remediation_keys
    modeled_outside_full_path = remediation_keys - full_path_keys
    unmodeled_full_path = full_path_keys - remediation_keys
    source_universe = remediation_payload.get("source_universe", {})
    _require(
        remediation_summary.get("exact_account_rows_with_prior_same_account_sales") == len(combined_keys),
        "sold-marker remediation omits full-path or modeled-outside-source identities from its universe count",
        errors,
    )
    _require(
        remediation_summary.get("unmodeled_prior_sale_identity_count") == len(unmodeled_full_path),
        "sold-marker remediation unmodeled count does not match the full-path identity set",
        errors,
    )
    _require(
        source_universe.get("full_path_identity_count") == len(full_path_keys),
        "sold-marker source-universe full-path count mismatch",
        errors,
    )
    _require(
        source_universe.get("modeled_outside_full_path_identity_count") == len(modeled_outside_full_path),
        "sold-marker source-universe modeled-outside-full-path count mismatch",
        errors,
    )
    _require(
        source_universe.get("combined_prior_sale_identity_count") == len(combined_keys),
        "sold-marker source-universe combined count mismatch",
        errors,
    )
    return errors


def validate_sold_marker_remediation_against_worklist(
    remediation_payload: dict[str, Any],
    worklist_payload: dict[str, Any],
) -> list[str]:
    """Require exact raw sale and later-BUY parity with the rebuilt R17 universe."""

    errors: list[str] = []
    remediation_rows = remediation_payload.get("rows", [])
    worklist_rows = worklist_payload.get("rows", [])
    worklist_summary = worklist_payload.get("summary", {})
    worklist_schema = int(worklist_payload.get("schema_version", 2) or 2)
    _require(
        worklist_payload.get("artifact") == "PORTFOLIO_R17_MULTI_SALE_MIGRATION_WORKLIST",
        "R17 migration worklist artifact id missing",
        errors,
    )
    _require(isinstance(remediation_rows, list), "sold-marker remediation rows must be a list", errors)
    _require(isinstance(worklist_rows, list), "R17 migration worklist rows must be a list", errors)
    if not isinstance(remediation_rows, list) or not isinstance(worklist_rows, list):
        return errors

    remediation_by_key = {
        _remediation_key(row): row
        for row in remediation_rows
        if isinstance(row, dict)
    }
    worklist_by_key = {
        _remediation_key(row): row
        for row in worklist_rows
        if isinstance(row, dict)
    }
    _require(
        len(worklist_by_key) == len(worklist_rows),
        "R17 migration worklist contains duplicate or invalid identities",
        errors,
    )
    _require(
        set(remediation_by_key) == set(worklist_by_key),
        "sold-marker remediation identity set differs from the rebuilt R17 worklist",
        errors,
    )

    selected_sale_ids: list[str] = []
    selected_buy_ids: list[str] = []
    for key, worklist_row in worklist_by_key.items():
        remediation = remediation_by_key.get(key)
        if remediation is None:
            continue
        worklist_lots = worklist_row.get("sale_lots", [])
        remediation_lots = remediation.get("sale_lots", [])
        sale_fields = (
            "sale_transaction_id",
            "sale_timestamp",
            "raw_sold_quantity",
            "sold_quantity",
            "quantity_normalization_factor",
        ) if worklist_schema >= 3 else (
            "sale_transaction_id",
            "sale_timestamp",
            "sold_quantity",
        )
        expected_sales = [
            tuple(
                str(lot.get(field) or "")
                if field in {"sale_transaction_id", "sale_timestamp"}
                else lot.get(field)
                for field in sale_fields
            )
            for lot in worklist_lots
            if isinstance(lot, dict)
        ]
        actual_sales = [
            tuple(
                str(lot.get(field) or "")
                if field in {"sale_transaction_id", "sale_timestamp"}
                else lot.get(field)
                for field in sale_fields
            )
            for lot in remediation_lots
            if isinstance(lot, dict)
        ]
        _require(
            actual_sales == expected_sales,
            f"sold-marker remediation changes or reorders raw sale lots for {key}",
            errors,
        )
        selected_sale_ids.extend(item[0] for item in expected_sales)

        candidate_buys = worklist_row.get(
            "buy_sources" if worklist_schema >= 3 else "candidate_later_buy_sources",
            [],
        )
        expected_buy_quantities = {
            str(item.get("buy_transaction_id") or ""): item
            for item in candidate_buys
            if isinstance(item, dict)
        }
        allocated_quantities: dict[str, int] = defaultdict(int)
        allocation_source_quantities: dict[str, int] = {}
        for allocation in remediation.get("qualifying_fill_allocations", []):
            if not isinstance(allocation, dict):
                continue
            source_id = str(allocation.get("buy_transaction_id") or "")
            allocated_quantities[source_id] += int(allocation.get("quantity", 0) or 0)
            allocation_source_quantities[source_id] = int(allocation.get("source_quantity", 0) or 0)
        unattributed_quantities = {
            str(item.get("buy_transaction_id") or ""): item.get("quantity")
            for item in remediation.get("unattributed_later_buy_inventory", [])
            if isinstance(item, dict)
        }
        non_recovery_quantities = {
            str(item.get("buy_transaction_id") or ""): int(item.get("quantity", 0) or 0)
            for item in remediation.get("non_recovery_buy_inventory", [])
            if isinstance(item, dict)
        }
        represented_ids = set(allocated_quantities) | set(unattributed_quantities) | set(non_recovery_quantities)
        _require(
            represented_ids == set(expected_buy_quantities),
            f"sold-marker remediation drops or invents later-BUY sources for {key}",
            errors,
        )
        for source_id, source in expected_buy_quantities.items():
            source_quantity = source.get("bought_quantity")
            if worklist_schema >= 3:
                _require(
                    allocated_quantities.get(source_id, 0)
                    == int(source.get("recovery_allocated_quantity", 0) or 0),
                    f"sold-marker remediation changes FIFO recovery allocation for {key}/{source_id}",
                    errors,
                )
                _require(
                    non_recovery_quantities.get(source_id, 0)
                    == int(source.get("non_recovery_quantity", 0) or 0),
                    f"sold-marker remediation changes non-recovery BUY quantity for {key}/{source_id}",
                    errors,
                )
                if allocated_quantities.get(source_id, 0):
                    _require(
                        allocation_source_quantities.get(source_id) == source_quantity,
                        f"sold-marker remediation changes normalized BUY source quantity for {key}/{source_id}",
                        errors,
                    )
                _require(
                    int(source.get("recovery_allocated_quantity", 0) or 0)
                    + int(source.get("non_recovery_quantity", 0) or 0)
                    == int(source_quantity or 0),
                    f"R17 worklist BUY source parity fails for {key}/{source_id}",
                    errors,
                )
            elif source_id in allocated_quantities:
                _require(
                    allocation_source_quantities.get(source_id) == source_quantity
                    and allocated_quantities[source_id] <= int(source_quantity or 0),
                    f"sold-marker remediation changes allocated BUY quantity for {key}/{source_id}",
                    errors,
                )
            else:
                _require(
                    unattributed_quantities.get(source_id) == source_quantity,
                    f"sold-marker remediation changes unattributed BUY quantity for {key}/{source_id}",
                    errors,
                )
        selected_buy_ids.extend(expected_buy_quantities)

    _require(
        len(selected_sale_ids) == len(set(selected_sale_ids)),
        "R17 migration worklist repeats a raw sale transaction",
        errors,
    )
    _require(
        len(selected_buy_ids) == len(set(selected_buy_ids)),
        "R17 migration worklist repeats a later-BUY transaction",
        errors,
    )
    _require(
        worklist_summary.get("combined_prior_sale_identity_count") == len(worklist_rows),
        "R17 migration worklist identity count mismatch",
        errors,
    )
    _require(
        worklist_summary.get("selected_sale_lot_count") == len(selected_sale_ids),
        "R17 migration worklist sale-lot count mismatch",
        errors,
    )
    _require(
        worklist_summary.get("candidate_later_buy_source_count") == len(selected_buy_ids),
        "R17 migration worklist later-BUY count mismatch",
        errors,
    )
    if worklist_schema >= 3:
        _require(
            worklist_summary.get("replay_exact_identity_count") == len(worklist_rows),
            "R17 full-history replay exact-identity count mismatch",
            errors,
        )
        _require(
            worklist_summary.get("unmodeled_boundary_or_allocation_identity_count") == 0,
            "R17 full-history worklist retains boundary or allocation gaps",
            errors,
        )
    return errors


def sold_marker_dynamic_reconciliation_rows(
    dynamic_payload: dict[str, Any],
    remediation_payload: dict[str, Any],
) -> list[dict[str, Any]]:
    """Build exact rows retained in the goal audit for independent verification."""

    dynamic_rows = {
        _remediation_key(row): row
        for row in dynamic_payload.get("rows", [])
        if isinstance(row, dict)
    }
    result: list[dict[str, Any]] = []
    for recovery in remediation_payload.get("rows", []):
        if not isinstance(recovery, dict):
            continue
        key = _remediation_key(recovery)
        dynamic = dynamic_rows.get(key, {})
        sale_lot_ids = [
            str(lot.get("sale_lot_id") or "")
            for lot in recovery.get("sale_lots", [])
            if isinstance(lot, dict)
        ]
        open_sale_lot_ids = [
            str(lot.get("sale_lot_id") or "")
            for lot in recovery.get("sale_lots", [])
            if isinstance(lot, dict)
            and int(lot.get("remaining_open_quantity", 0) or 0) > 0
        ]
        result.append({
            "tenant_session_id": key[0],
            "account_id": key[1],
            "orderbook_id": key[2],
            "instrument": recovery.get("instrument"),
            "sale_date": recovery.get("sale_date"),
            "sold_quantity": recovery.get("sold_quantity"),
            "closed_no_reentry_quantity": recovery.get("closed_no_reentry_quantity"),
            "remaining_open_quantity": recovery.get("remaining_open_quantity"),
            "sale_attributed_active_buy_quantity": recovery.get("sale_attributed_active_buy_quantity"),
            "pre_sale_active_buy_quantity": recovery.get("pre_sale_active_buy_quantity"),
            "unattributed_active_buy_quantity": recovery.get("unattributed_active_buy_quantity"),
            "unattributed_later_buy_quantity": recovery.get("unattributed_later_buy_quantity"),
            "recovery_cycle_id": recovery.get("recovery_cycle_id"),
            "sale_lot_ids": sale_lot_ids,
            "open_sale_lot_ids": open_sale_lot_ids,
            "recovery_state": recovery.get("state"),
            "recovery_artifact_generated_at": remediation_payload.get("generated_at"),
            "recovery_artifact_verified_at": remediation_payload.get("verified_at"),
            "recovery_schema_version": remediation_payload.get("schema_version"),
            "recovery_no_reentry_decision": recovery.get("no_reentry_decision"),
            "recovery_mixed_lot_resolution": recovery.get("mixed_lot_resolution"),
            "recovery_partial_terminal_decisions": recovery.get(
                "partial_terminal_decisions", []
            ),
            "recovery_dormant_ladder_decision": recovery.get("dormant_ladder_decision"),
            "recovery_recorded_stage_percentages_below_marker": recovery.get(
                "recorded_stage_percentages_below_marker"
            ),
            "recovery_recorded_stage_quantities": recovery.get("recorded_stage_quantities"),
            "dynamic_row_found": bool(dynamic),
            "dynamic_buyback_coverage_state": dynamic.get("buyback_coverage_state"),
            "dynamic_low_exposure_decision": dynamic.get("low_exposure_decision"),
            "dynamic_protection_classification": dynamic.get("current_protection_classification"),
            "dynamic_active_buy_volume": dynamic.get("sale_attributed_active_buy_quantity"),
            "dynamic_broker_active_buy_volume": dynamic.get("active_buy_volume"),
            "dynamic_sale_attributed_active_buy_quantity": dynamic.get(
                "sale_attributed_active_buy_quantity"
            ),
            "dynamic_pre_sale_active_buy_quantity": dynamic.get("pre_sale_active_buy_quantity"),
            "dynamic_unattributed_active_buy_quantity": dynamic.get(
                "unattributed_active_buy_quantity"
            ),
            "dynamic_unattributed_later_buy_quantity": dynamic.get(
                "unattributed_later_buy_quantity"
            ),
            "dynamic_recovery_cycle_id": dynamic.get("recovery_cycle_id"),
            "dynamic_sale_lot_ids": dynamic.get("sale_lot_ids"),
            "dynamic_open_sale_lot_ids": dynamic.get("open_sale_lot_ids"),
            "dynamic_target_rebuild_quantity": dynamic.get("target_rebuild_quantity"),
            "dynamic_latest_recent_sale_date": dynamic.get("latest_recent_sale_date"),
            "dynamic_stages_percent_below_sold_marker": dynamic.get("stages_percent_below_sold_marker"),
            "dynamic_stage_quantities": dynamic.get("stage_quantities"),
            "dynamic_coverage_reason": dynamic.get("coverage_reason"),
            "dynamic_artifact_generated_at": dynamic_payload.get("generated_at"),
            "dynamic_schema_version": dynamic_payload.get("schema_version"),
            "dynamic_no_reentry_decision": dynamic.get("no_reentry_decision"),
            "dynamic_mixed_lot_resolution": dynamic.get("mixed_lot_resolution"),
            "dynamic_partial_terminal_decisions": dynamic.get(
                "partial_terminal_decisions", []
            ),
            "dynamic_dormant_ladder_decision": dynamic.get("dormant_ladder_decision"),
        })
    return result


def _dormant_ladder_governance_gaps(row: dict[str, Any]) -> list[str]:
    """Return fail-closed defects for an open, fully governed dormant ladder."""

    gaps: list[str] = []
    remaining = int(row.get("remaining_open_quantity", 0) or 0)
    target = row.get("dynamic_target_rebuild_quantity")
    stages = row.get("dynamic_stages_percent_below_sold_marker")
    quantities = row.get("dynamic_stage_quantities")
    recorded_stages = row.get("recovery_recorded_stage_percentages_below_marker")
    recorded_quantities = row.get("recovery_recorded_stage_quantities")

    if row.get("dynamic_buyback_coverage_state") != "LADDER_DORMANT":
        gaps.append("dynamic state is not LADDER_DORMANT")
    if row.get("dynamic_low_exposure_decision") != "BUILD_REVIEW":
        gaps.append("low-exposure decision is not BUILD_REVIEW")
    if row.get("dynamic_protection_classification") == "REPAIR_REQUIRED":
        gaps.append("protection classification remains REPAIR_REQUIRED")
    if not isinstance(target, (int, float)) or float(target) != remaining:
        gaps.append("target rebuild quantity does not equal the remaining sold slice")
    if not isinstance(stages, list) or not 1 <= len(stages) <= 3:
        gaps.append("stage percentages are not a one-to-three-stage list")
    elif (
        any(not isinstance(value, (int, float)) or float(value) <= 0 for value in stages)
        or any(float(left) >= float(right) for left, right in zip(stages, stages[1:]))
    ):
        gaps.append("stage percentages are not positive and strictly increasing")
    if not isinstance(quantities, list) or not isinstance(stages, list) or len(quantities) != len(stages):
        gaps.append("stage quantities do not align with stage percentages")
    elif (
        any(not isinstance(value, (int, float)) or int(value) <= 0 or float(value) != int(value) for value in quantities)
        or sum(int(value) for value in quantities) != remaining
    ):
        gaps.append("stage quantities do not exactly cover the remaining sold slice")
    if recorded_stages != stages:
        gaps.append("dynamic percentages do not match the authenticated recovery record")
    if recorded_quantities != quantities:
        gaps.append("dynamic quantities do not match the authenticated recovery record")
    return gaps


def governed_dormant_ladder_count(
    dynamic_payload: dict[str, Any],
    remediation_payload: dict[str, Any],
) -> int:
    """Count fully governed dormant review ladders, never broker orders."""

    return sum(
        row.get("recovery_state") == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
        and not _dormant_ladder_governance_gaps(row)
        for row in sold_marker_dynamic_reconciliation_rows(dynamic_payload, remediation_payload)
    )


def sold_marker_governance_gap_rows(
    reconciliation_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return only unresolved governance rows, not every unfilled dormant ladder."""

    result: list[dict[str, Any]] = []
    for row in reconciliation_rows:
        if not isinstance(row, dict):
            result.append({"governance_gap_reasons": ["reconciliation row is not an object"]})
            continue
        state = str(row.get("recovery_state") or "")
        remaining = int(row.get("remaining_open_quantity", 0) or 0)
        dynamic_attributed = row.get(
            "dynamic_sale_attributed_active_buy_quantity",
            row.get("dynamic_active_buy_volume"),
        )
        reasons: list[str] = []
        if row.get("dynamic_row_found") is not True:
            reasons.append("dynamic buyback row is missing")
        if (
            dynamic_attributed != row.get("sale_attributed_active_buy_quantity")
        ):
            reasons.append("sale-attributed active BUY quantity does not match the recovery cycle")
        if (
            row.get("dynamic_broker_active_buy_volume", row.get("dynamic_active_buy_volume"))
            != sum(
                int(row.get(field, 0) or 0)
                for field in (
                    "dynamic_sale_attributed_active_buy_quantity",
                    "dynamic_pre_sale_active_buy_quantity",
                    "dynamic_unattributed_active_buy_quantity",
                )
            )
        ):
            reasons.append("broker active BUY total is not separated into governed inventory classes")
        if row.get("dynamic_recovery_cycle_id") != row.get("recovery_cycle_id"):
            reasons.append("dynamic recovery cycle id does not match the remediation source")
        if row.get("dynamic_sale_lot_ids") != row.get("sale_lot_ids"):
            reasons.append("dynamic coverage drops or reorders sale lots from the recovery cycle")
        if row.get("dynamic_mixed_lot_resolution") != row.get("recovery_mixed_lot_resolution"):
            reasons.append("dynamic mixed-lot resolution does not match the recovery cycle")
        if row.get("dynamic_partial_terminal_decisions") != row.get("recovery_partial_terminal_decisions"):
            reasons.append("dynamic partial terminal decisions do not match the recovery cycle")
        if row.get("dynamic_dormant_ladder_decision") != row.get(
            "recovery_dormant_ladder_decision"
        ):
            reasons.append("dynamic dormant ladder decision does not match the recovery cycle")
        if (
            row.get("dynamic_low_exposure_decision") == "EXIT_OR_NO_REENTRY_REVIEW"
            and _is_positive_number(dynamic_attributed)
        ):
            reasons.append("exit/no-reentry classification is contradicted by active recovery inventory")

        if state.startswith("REPAIR_REQUIRED"):
            if row.get("recovery_dormant_ladder_decision") is not None:
                reasons.extend(
                    _independent_dormant_ladder_decision_gaps(
                        row.get("recovery_dormant_ladder_decision"),
                        tenant_session_id=row.get("tenant_session_id"),
                        account_id=row.get("account_id"),
                        orderbook_id=row.get("orderbook_id"),
                        recovery_cycle_id=row.get("recovery_cycle_id"),
                        exact_open_sale_lot_ids=row.get("open_sale_lot_ids"),
                        target_rebuild_quantity=row.get("remaining_open_quantity"),
                        stages_percent_below_sold_marker=row.get(
                            "recovery_recorded_stage_percentages_below_marker"
                        ),
                        stage_quantities=row.get("recovery_recorded_stage_quantities"),
                    )
                )
                if row.get("dynamic_low_exposure_decision") != "BUILD_REVIEW":
                    reasons.append("independent dormant ladder is not retained as BUILD_REVIEW")
            reasons.append("sold-marker path remains REPAIR_REQUIRED")
        elif state == "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET":
            reasons.append("material sold-marker path remains PERCENTAGE_NOT_SET")
        elif state == "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED":
            reasons.append("named sold-marker path remains blocked for fresh named review")
        elif state.startswith("PARTIAL_SOLD_SLICE_RECOVERY") and remaining > 0:
            reasons.append("partial recovery retains an uncovered sold-slice remainder")
        elif state == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED":
            reasons.extend(_dormant_ladder_governance_gaps(row))
        elif state == "EXPLICIT_NO_REENTRY_CURRENT_THESIS":
            reason = str(row.get("dynamic_coverage_reason") or "").lower()
            reference_time = _latest_time(
                row.get("recovery_artifact_generated_at"),
                row.get("recovery_artifact_verified_at"),
                row.get("dynamic_artifact_generated_at"),
            )
            reasons.extend(
                _no_reentry_decision_gaps(
                    {
                        **row,
                        "sold_quantity": row.get("closed_no_reentry_quantity"),
                    },
                    row.get("recovery_no_reentry_decision"),
                    reference_time,
                )
            )
            if row.get("dynamic_no_reentry_decision") != row.get("recovery_no_reentry_decision"):
                reasons.append("dynamic no-reentry decision does not exactly match the remediation source")
            if (
                remaining != 0
                or row.get("dynamic_buyback_coverage_state") != "LEDGER_ONLY"
                or dynamic_attributed != 0
                or row.get("dynamic_stages_percent_below_sold_marker") != "PERCENTAGE_NOT_SET"
                or row.get("dynamic_target_rebuild_quantity") is not None
                or row.get("dynamic_latest_recent_sale_date") != row.get("sale_date")
                or ("no-reentry" not in reason and "no re-entry" not in reason)
            ):
                reasons.append("explicit no-reentry state is incomplete or contradicted")
        elif remaining > 0:
            reasons.append("open sold-slice state has no recognized governed resolution")

        if reasons:
            item = dict(row)
            item["governance_gap_reasons"] = list(dict.fromkeys(reasons))
            result.append(item)
    return result


def validate_dynamic_against_sold_marker_recovery(
    dynamic_payload: dict[str, Any],
    remediation_payload: dict[str, Any],
) -> list[str]:
    """Prevent a latest quote or rebound from hiding an earlier unserved path."""

    errors = validate_sold_marker_remediation(remediation_payload)
    dynamic_errors = validate_dynamic_live_coverage(dynamic_payload)
    errors.extend(dynamic_errors)
    try:
        dynamic_schema = int(dynamic_payload.get("schema_version", 1) or 1)
    except (TypeError, ValueError):
        dynamic_schema = 1
    dynamic_generated = _artifact_time(dynamic_payload.get("generated_at"))
    remediation_generated = _artifact_time(remediation_payload.get("generated_at"))
    _require(dynamic_generated is not None, "dynamic buyback generated_at is invalid", errors)
    _require(remediation_generated is not None, "sold-marker remediation generated_at is invalid", errors)
    if dynamic_generated is not None and remediation_generated is not None:
        _require(
            dynamic_generated >= remediation_generated,
            "dynamic buyback coverage predates the authoritative sold-marker remediation",
            errors,
        )

    rows = sold_marker_dynamic_reconciliation_rows(dynamic_payload, remediation_payload)
    for row in rows:
        key = (row["tenant_session_id"], row["account_id"], row["orderbook_id"])
        state = str(row.get("recovery_state") or "")
        _require(row.get("dynamic_row_found") is True, f"dynamic buyback row missing for sold-marker recovery {key}", errors)
        if not row.get("dynamic_row_found"):
            continue
        _require(
            row.get("dynamic_sale_attributed_active_buy_quantity")
            == row.get("sale_attributed_active_buy_quantity"),
            f"dynamic sale-attributed active BUY mismatch for sold-marker recovery {key}",
            errors,
        )
        _require(
            row.get("dynamic_pre_sale_active_buy_quantity") == row.get("pre_sale_active_buy_quantity")
            and row.get("dynamic_unattributed_active_buy_quantity")
            == row.get("unattributed_active_buy_quantity")
            and row.get("dynamic_unattributed_later_buy_quantity")
            == row.get("unattributed_later_buy_quantity"),
            f"dynamic unattributed BUY inventories mismatch for sold-marker recovery {key}",
            errors,
        )
        _require(
            row.get("dynamic_broker_active_buy_volume", row.get("dynamic_active_buy_volume"))
            == sum(
                int(row.get(field, 0) or 0)
                for field in (
                    "dynamic_sale_attributed_active_buy_quantity",
                    "dynamic_pre_sale_active_buy_quantity",
                    "dynamic_unattributed_active_buy_quantity",
                )
            ),
            f"dynamic broker active BUY total is not fully classified for sold-marker recovery {key}",
            errors,
        )
        _require(
            row.get("dynamic_recovery_cycle_id") == row.get("recovery_cycle_id"),
            f"dynamic recovery cycle id mismatch for sold-marker recovery {key}",
            errors,
        )
        _require(
            row.get("dynamic_sale_lot_ids") == row.get("sale_lot_ids"),
            f"dynamic sale-lot set mismatch for sold-marker recovery {key}",
            errors,
        )
        if int(row.get("dynamic_schema_version", 0) or 0) >= 9:
            _require(
                row.get("dynamic_open_sale_lot_ids") == row.get("open_sale_lot_ids"),
                f"dynamic open-sale-lot set mismatch for sold-marker recovery {key}",
                errors,
            )
        _require(
            row.get("dynamic_mixed_lot_resolution") == row.get("recovery_mixed_lot_resolution")
            and row.get("dynamic_partial_terminal_decisions")
            == row.get("recovery_partial_terminal_decisions"),
            f"dynamic R19 mixed-lot decision mismatch for sold-marker recovery {key}",
            errors,
        )
        _require(
            row.get("dynamic_dormant_ladder_decision")
            == row.get("recovery_dormant_ladder_decision"),
            f"dynamic dormant ladder decision mismatch for sold-marker recovery {key}",
            errors,
        )
        if row.get("dynamic_low_exposure_decision") == "EXIT_OR_NO_REENTRY_REVIEW":
            _require(
                int(row.get("remaining_open_quantity", 0) or 0) == 0,
                f"dynamic EXIT/no-reentry state retains an open sold-slice residual for {key}",
                errors,
            )
        reason = str(row.get("dynamic_coverage_reason") or "").lower()
        if state.startswith("REPAIR_REQUIRED"):
            _require(
                row.get("dynamic_buyback_coverage_state") == "REPAIR_REQUIRED"
                and (
                    dynamic_schema >= 5
                    or row.get("dynamic_protection_classification") == "REPAIR_REQUIRED"
                ),
                f"missed sold-marker path is not REPAIR_REQUIRED in dynamic coverage for {key}",
                errors,
            )
            _require(
                row.get("dynamic_target_rebuild_quantity") == row.get("remaining_open_quantity"),
                f"repair target does not preserve exact open sold quantity for {key}",
                errors,
            )
            if row.get("recovery_dormant_ladder_decision") is not None:
                for gap in _independent_dormant_ladder_decision_gaps(
                    row.get("recovery_dormant_ladder_decision"),
                    tenant_session_id=row.get("tenant_session_id"),
                    account_id=row.get("account_id"),
                    orderbook_id=row.get("orderbook_id"),
                    recovery_cycle_id=row.get("recovery_cycle_id"),
                    exact_open_sale_lot_ids=row.get("open_sale_lot_ids"),
                    target_rebuild_quantity=row.get("remaining_open_quantity"),
                    stages_percent_below_sold_marker=row.get(
                        "recovery_recorded_stage_percentages_below_marker"
                    ),
                    stage_quantities=row.get("recovery_recorded_stage_quantities"),
                ):
                    errors.append(
                        f"repair row independent dormant ladder is invalid for {key}: {gap}"
                    )
                _require(
                    row.get("dynamic_low_exposure_decision") == "BUILD_REVIEW"
                    and row.get("dynamic_stages_percent_below_sold_marker")
                    == row.get("recovery_recorded_stage_percentages_below_marker")
                    and row.get("dynamic_stage_quantities")
                    == row.get("recovery_recorded_stage_quantities"),
                    f"repair row does not preserve its independent quantified build decision for {key}",
                    errors,
                )
        elif state == "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET":
            _require(
                row.get("dynamic_buyback_coverage_state") == "LADDER_GAP",
                f"unsupported material sold-marker path is not LADDER_GAP for {key}",
                errors,
            )
            _require(
                row.get("dynamic_stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET",
                f"unsupported material sold-marker path invented percentages for {key}",
                errors,
            )
            _require(
                row.get("dynamic_target_rebuild_quantity") == row.get("remaining_open_quantity"),
                f"material gap target does not preserve exact open sold quantity for {key}",
                errors,
            )
        elif state == "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED":
            _require(
                row.get("dynamic_buyback_coverage_state") == "LADDER_GAP"
                and row.get("dynamic_low_exposure_decision") == "NAMED_EXCEPTION"
                and row.get("dynamic_protection_classification") == "NAMED_EXCEPTION"
                and row.get("dynamic_stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET",
                f"named sold-marker path is not separately review-blocked for {key}",
                errors,
            )
            _require(
                row.get("dynamic_target_rebuild_quantity") == row.get("remaining_open_quantity"),
                f"named path target does not preserve exact open sold quantity for {key}",
                errors,
            )
        elif state.startswith("PARTIAL_SOLD_SLICE_RECOVERY"):
            _require(
                row.get("dynamic_buyback_coverage_state") in {"LEDGER_ONLY", "LADDER_GAP", "REPAIR_REQUIRED"}
                and row.get("dynamic_stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET",
                f"partial sold-slice row must remain explicit fail-closed coverage for {key}",
                errors,
            )
            _require(
                row.get("dynamic_target_rebuild_quantity") == row.get("remaining_open_quantity"),
                f"partial sold-slice target does not preserve exact residual quantity for {key}",
                errors,
            )
            _require(
                "sale-attributed" in reason
                and bool(row.get("dynamic_recovery_cycle_id"))
                and bool(row.get("dynamic_sale_lot_ids")),
                f"partial sold-slice provenance is missing from dynamic coverage for {key}",
                errors,
            )
        elif state == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED":
            for gap in _dormant_ladder_governance_gaps(row):
                errors.append(f"dormant sold-marker ladder is not fully governed for {key}: {gap}")
        elif state == "EXPLICIT_NO_REENTRY_CURRENT_THESIS":
            _require(
                row.get("dynamic_buyback_coverage_state") == "LEDGER_ONLY"
                and row.get("dynamic_sale_attributed_active_buy_quantity") == 0
                and row.get("dynamic_target_rebuild_quantity") is None
                and row.get("dynamic_stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET",
                f"explicit no-reentry row is contradicted by dynamic coverage for {key}",
                errors,
            )
            _require(
                row.get("dynamic_latest_recent_sale_date") == row.get("sale_date"),
                f"explicit no-reentry sale date is missing or mismatched in dynamic coverage for {key}",
                errors,
            )
            _require(
                row.get("dynamic_no_reentry_decision") == row.get("recovery_no_reentry_decision"),
                f"explicit no-reentry decision differs between remediation and dynamic coverage for {key}",
                errors,
            )
            _require(
                "no-reentry" in reason or "no re-entry" in reason,
                f"explicit no-reentry reason is missing from dynamic coverage for {key}",
                errors,
            )
    return errors


def validate_r17_path_links(
    dynamic_payload: dict[str, Any],
    remediation_payload: dict[str, Any],
    path_payload: dict[str, Any],
) -> list[str]:
    """Prove both current ledgers link the exact latest open-lot path source."""

    errors = validate_r17_open_path_evidence(path_payload)
    try:
        dynamic_schema = int(dynamic_payload.get("schema_version", 1) or 1)
        remediation_schema = int(remediation_payload.get("schema_version", 1) or 1)
    except (TypeError, ValueError):
        dynamic_schema = remediation_schema = 1
    _require(dynamic_schema >= 5, "dynamic buyback schema does not require complete-path evidence", errors)
    _require(remediation_schema >= 4, "sold-marker remediation schema does not require complete-path evidence", errors)

    path_rows = {
        _path_evidence_key(row): row
        for row in path_payload.get("rows", [])
        if isinstance(row, dict)
    }
    dynamic_rows = {
        _remediation_key(row): row
        for row in dynamic_payload.get("rows", [])
        if isinstance(row, dict) and _is_positive_number(row.get("target_rebuild_quantity"))
    }
    remediation_rows = {
        _remediation_key(row): row
        for row in remediation_payload.get("rows", [])
        if isinstance(row, dict) and _is_positive_integer(row.get("remaining_open_quantity"))
    }
    _require(set(dynamic_rows) == set(path_rows), "dynamic open-row set does not match R17 path evidence", errors)
    _require(set(remediation_rows) == set(path_rows), "remediation open-row set does not match R17 path evidence", errors)

    path_generated = _artifact_time(path_payload.get("generated_at"))
    dynamic_generated = _artifact_time(dynamic_payload.get("generated_at"))
    remediation_generated = _artifact_time(remediation_payload.get("generated_at"))
    if path_generated is not None and dynamic_generated is not None:
        _require(dynamic_generated >= path_generated, "dynamic coverage predates R17 path evidence", errors)
    if path_generated is not None and remediation_generated is not None:
        _require(remediation_generated >= path_generated, "remediation coverage predates R17 path evidence", errors)

    for key, source in path_rows.items():
        dynamic = dynamic_rows.get(key)
        remediation = remediation_rows.get(key)
        if dynamic is None or remediation is None:
            continue
        dynamic_evidence = dynamic.get("full_path_evidence")
        remediation_evidence = remediation.get("full_path_evidence")
        _require(
            dynamic_evidence == remediation_evidence,
            f"dynamic and remediation path evidence differ for {key}",
            errors,
        )
        if not isinstance(dynamic_evidence, dict):
            continue
        exact_lots = source.get("exact_lots") if isinstance(source.get("exact_lots"), list) else []
        source_generated_at = (
            source.get("source_generated_at")
            or path_payload.get("generated_at")
        )
        expected_fields = {
            "source_generated_at": source_generated_at,
            "chart_from": source.get("chart_from"),
            "chart_to": source.get("chart_to"),
            "chart_point_count": source.get("chart_point_count"),
            "remaining_open_quantity": source.get("remaining_open_quantity"),
            "remaining_open_lot_count": source.get("remaining_open_lot_count"),
            "open_sale_transaction_ids": [
                str(lot.get("sale_transaction_id") or "")
                for lot in exact_lots
                if isinstance(lot, dict)
            ],
            "active_buy_quantity": source.get("active_buy_quantity"),
            "sale_attributed_active_buy_quantity": source.get(
                "sale_attributed_active_buy_quantity"
            ),
            "maximum_open_lot_drop_percent": source.get("maximum_open_lot_drop_percent"),
            "current_drop_below_weighted_marker_percent": source.get(
                "current_drop_below_weighted_marker_percent"
            ),
            "open_lots_crossing_8pct_alarm": source.get("open_lots_crossing_8pct_alarm"),
            "crossed_8pct_review_alarm": source.get("crossed_8pct_review_alarm"),
            "technical": source.get("technical"),
            "rsi": source.get("rsi"),
            "atr20_percent_of_current_close": source.get("atr20_percent_of_current_close"),
            "named_exception": source.get("named_exception"),
            "path_state": source.get("path_state"),
        }
        for field, expected in expected_fields.items():
            _require(
                dynamic_evidence.get(field) == expected,
                f"embedded R17 path field {field} differs from source for {key}",
                errors,
            )
    return errors


def _count_states(rows: list[dict[str, Any]], field: str, states: set[str]) -> dict[str, int]:
    counts = Counter(str(row.get(field) or "") for row in rows)
    return {state: counts.get(state, 0) for state in sorted(states)}


def _normalized_state_summary(value: Any, states: set[str]) -> dict[str, int]:
    source = value if isinstance(value, dict) else {}
    return {state: int(source.get(state, 0) or 0) for state in sorted(states)}


def _nonnegative_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _nonnegative_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value >= 0
    )


def _first_present(mapping: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in mapping:
            return mapping[name]
    return None


def _broker_sell_protection_block(payload: dict[str, Any]) -> dict[str, Any] | None:
    block = payload.get("broker_sell_protection")
    if isinstance(block, dict):
        return block
    governance = payload.get("live_governance")
    if isinstance(governance, dict) and isinstance(
        governance.get("broker_sell_protection"), dict
    ):
        return governance["broker_sell_protection"]
    return None


def _broker_sell_account_rows(value: Any) -> list[dict[str, Any]] | None:
    if isinstance(value, list) and all(isinstance(row, dict) for row in value):
        return value
    if isinstance(value, dict) and all(
        isinstance(row, dict) for row in value.values()
    ):
        rows: list[dict[str, Any]] = []
        for tenant, source in value.items():
            row = dict(source)
            row.setdefault("tenant_session_id", str(tenant))
            rows.append(row)
        return rows
    return None


def _broker_sell_per_instrument_rows(value: Any) -> list[dict[str, Any]] | None:
    if isinstance(value, list) and all(isinstance(row, dict) for row in value):
        return value
    if isinstance(value, dict) and all(
        isinstance(row, dict) for row in value.values()
    ):
        rows: list[dict[str, Any]] = []
        for orderbook_id, source in value.items():
            row = dict(source)
            row.setdefault("orderbook_id", str(orderbook_id))
            rows.append(row)
        return rows
    return None


def _zero_sell_position_count(value: Any) -> int | None:
    if _nonnegative_integer(value):
        return int(value)
    if isinstance(value, list):
        return len(value)
    return None


def _valid_evidence_source_ids(value: Any) -> bool:
    return bool(
        isinstance(value, list)
        and value
        and all(isinstance(item, str) and item.strip() for item in value)
        and len(value) == len(set(value))
    )


def _validate_dynamic_no_stop_evidence(
    row: dict[str, Any],
    *,
    reference_time: datetime | None,
    label: str,
    errors: list[str],
) -> None:
    status = str(
        row.get("no_stop_exception_evidence_status") or ""
    ).strip().upper()
    if not status:
        return
    _require(
        status in NO_STOP_EVIDENCE_STATUSES,
        f"{label}.no_stop_exception_evidence_status is invalid",
        errors,
    )
    _require(
        row.get("no_stop_exception_decision_current")
        is (status == "CURRENT"),
        f"{label} no-stop decision-current flag contradicts evidence status",
        errors,
    )
    if status != "CURRENT":
        return
    evidence = row.get("no_stop_exception_evidence")
    _require(
        isinstance(evidence, dict),
        f"{label}.no_stop_exception_evidence must be an object",
        errors,
    )
    if not isinstance(evidence, dict):
        return
    _require(
        set(evidence) == NO_STOP_EVIDENCE_FIELDS,
        f"{label}.no_stop_exception_evidence must contain the exact closed fields",
        errors,
    )
    choice = str(
        row.get("no_stop_exception_protection_choice") or ""
    ).strip().upper()
    _require(
        choice in NO_STOP_PROTECTION_CHOICES,
        f"{label} CURRENT no-stop evidence has invalid protection choice",
        errors,
    )
    _require(
        isinstance(evidence.get("protection_choice"), str)
        and evidence["protection_choice"].strip().upper() == choice,
        f"{label} no-stop protection choice differs from its evidence",
        errors,
    )
    _require(
        isinstance(evidence.get("gap_risk_statement"), str)
        and bool(evidence["gap_risk_statement"].strip()),
        f"{label} CURRENT no-stop evidence requires a gap risk statement",
        errors,
    )
    _require(
        _valid_evidence_source_ids(evidence.get("evidence_source_ids")),
        f"{label} CURRENT no-stop evidence requires nonempty unique source IDs",
        errors,
    )
    expected_action_required = choice in {
        "TACTICAL_PROFIT_SLICE",
        "WIDER_CALIBRATED_CORE_ROW",
    }
    _require(
        row.get("no_stop_exception_protection_action_required")
        is expected_action_required,
        f"{label} no-stop action-required flag contradicts protection choice",
        errors,
    )
    decision_at = _artifact_aware_time(evidence.get("decision_at"))
    evidence_as_of = _artifact_aware_time(evidence.get("evidence_as_of"))
    next_review_at = _artifact_aware_time(evidence.get("next_review_at"))
    valid_until = _artifact_aware_time(evidence.get("valid_until"))
    _require(
        None not in (decision_at, evidence_as_of, next_review_at, valid_until),
        f"{label} CURRENT no-stop evidence timestamps must be timezone-aware",
        errors,
    )
    if evidence_as_of is not None and decision_at is not None:
        _require(
            evidence_as_of <= decision_at,
            f"{label} evidence_as_of must be at or before decision_at",
            errors,
        )
    if decision_at is not None and next_review_at is not None:
        _require(
            next_review_at > decision_at,
            f"{label} next_review_at must be after decision_at",
            errors,
        )
    if next_review_at is not None and valid_until is not None:
        _require(
            valid_until >= next_review_at,
            f"{label} valid_until must be at or after next_review_at",
            errors,
        )
    if reference_time is None:
        errors.append(f"{label} cannot be CURRENT without an artifact time")
        return
    for field, timestamp in (
        ("evidence_as_of", evidence_as_of),
        ("decision_at", decision_at),
    ):
        if timestamp is not None:
            _require(
                timestamp <= reference_time,
                f"{label} {field} must not be future-dated",
                errors,
            )
    if next_review_at is not None:
        _require(
            next_review_at > reference_time,
            f"{label} next_review_at has elapsed",
            errors,
        )
    if valid_until is not None:
        _require(
            valid_until > reference_time,
            f"{label} valid_until has elapsed",
            errors,
        )


def _verified_non_stop_eligible_dynamic_row(
    row: dict[str, Any],
    *,
    reference_time: datetime | None,
) -> bool:
    classification = str(
        row.get("current_protection_classification") or ""
    ).strip().upper()
    if classification not in DYNAMIC_NON_STOP_ELIGIBLE_PROTECTION_CLASSES:
        return False
    evidence = row.get("non_stop_eligible_evidence")
    if not isinstance(evidence, dict):
        return False
    source_ids = evidence.get("evidence_source_ids")
    evidence_as_of = _artifact_aware_time(evidence.get("evidence_as_of"))
    valid_until = _artifact_aware_time(evidence.get("valid_until"))
    if (
        row.get("non_stop_eligible_verified") is not True
        or str(row.get("non_stop_eligible_evidence_status") or "").upper()
        != "CURRENT"
        or set(evidence) != NON_STOP_ELIGIBLE_EVIDENCE_FIELDS
        or not isinstance(evidence.get("capability_statement"), str)
        or not evidence["capability_statement"].strip()
        or not isinstance(source_ids, list)
        or not source_ids
        or not all(isinstance(item, str) and item.strip() for item in source_ids)
        or len(source_ids) != len(set(source_ids))
        or evidence_as_of is None
        or valid_until is None
        or valid_until <= evidence_as_of
    ):
        return False
    if reference_time is None:
        return False
    try:
        return evidence_as_of <= reference_time < valid_until
    except TypeError:
        return False


def _material_stop_eligible_dynamic_row(
    row: dict[str, Any],
    *,
    reference_time: datetime | None,
) -> bool:
    holding = row.get("live_holding")
    return bool(
        _nonnegative_number(holding)
        and holding > 1
        and not _verified_non_stop_eligible_dynamic_row(
            row,
            reference_time=reference_time,
        )
    )


def dynamic_broker_sell_protection_state(payload: dict[str, Any]) -> dict[str, Any]:
    """Summarize explicit broker protection without upgrading missing data.

    Coverage is proven with position counts and exact per-orderbook Antal so
    unlike instruments are never added together.
    """

    block = _broker_sell_protection_block(payload)
    if block is None:
        return {
            "explicit": False,
            "assessment_status": "NOT_ASSESSED",
            "accounts": [],
        }
    assessment_status = str(block.get("assessment_status") or "").strip().upper()
    accounts = _broker_sell_account_rows(block.get("accounts"))
    return {
        "explicit": True,
        "assessment_status": assessment_status,
        "accounts": accounts,
    }


def _validate_dynamic_broker_sell_protection(
    payload: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    schema_version: int,
    errors: list[str],
) -> dict[str, Any]:
    state = dynamic_broker_sell_protection_state(payload)
    if not state["explicit"]:
        state_counts = payload.get("summary", {}).get(
            "buyback_coverage_state_counts", {}
        )
        legacy_repair_count = (
            state_counts.get("REPAIR_REQUIRED", 0)
            if isinstance(state_counts, dict)
            else 0
        )
        legacy_schema9_fail_closed = bool(
            schema_version == 9
            and _nonnegative_integer(legacy_repair_count)
            and legacy_repair_count > 0
        )
        if schema_version >= 10 or (
            schema_version == 9 and not legacy_schema9_fail_closed
        ):
            errors.append(
                "dynamic broker SELL protection is NOT_ASSESSED; schema 9 can remain structurally valid only while REPAIR_REQUIRED rows make completion impossible"
            )
        return state

    block = _broker_sell_protection_block(payload)
    assert block is not None
    assessment_status = state["assessment_status"]
    _require(
        assessment_status in BROKER_SELL_ASSESSMENT_STATUSES,
        "dynamic broker SELL protection assessment_status is invalid",
        errors,
    )
    if assessment_status == "NOT_ASSESSED":
        _require(
            str(block.get("coverage_status") or "NOT_ASSESSED").strip().upper()
            == "NOT_ASSESSED",
            "dynamic broker SELL protection NOT_ASSESSED block cannot claim coverage",
            errors,
        )
        _require(
            str(block.get("review_status") or "NOT_ASSESSED").strip().upper()
            == "NOT_ASSESSED",
            "dynamic broker SELL protection NOT_ASSESSED block cannot claim a current review",
            errors,
        )
        return state

    accounts = state.get("accounts")
    _require(
        isinstance(accounts, list),
        "dynamic broker SELL protection accounts must be a list or map",
        errors,
    )
    if not isinstance(accounts, list):
        return state
    scopes = {
        (
            str(account.get("tenant_session_id") or ""),
            str(account.get("account_id") or ""),
        )
        for account in accounts
    }
    _require(
        scopes == EXPECTED_DYNAMIC_SCOPES,
        "dynamic broker SELL protection must contain both exact accounts",
        errors,
    )

    dynamic_by_scope: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if isinstance(row, dict):
            dynamic_by_scope[
                (
                    str(row.get("tenant_session_id") or ""),
                    str(row.get("account_id") or ""),
                )
            ].append(row)
    reference_time = _artifact_time(
        payload.get("live_state_as_of") or payload.get("generated_at")
    )

    for account_index, account in enumerate(accounts):
        label = f"dynamic broker SELL protection accounts[{account_index}]"
        tenant = str(account.get("tenant_session_id") or "")
        account_id = str(account.get("account_id") or "")
        scope = (tenant, account_id)
        account_assessment_status = str(
            account.get("assessment_status")
            or (assessment_status if schema_version < 10 else "")
        ).strip().upper()
        _require(
            account_assessment_status == "ASSESSED",
            f"{label} assessment_status must be ASSESSED",
            errors,
        )
        _require(
            account.get("coverage_semantics")
            == "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY",
            f"{label} coverage_semantics must prohibit cross-instrument Antal coverage",
            errors,
        )
        _require(
            account.get("cross_instrument_antal_aggregated") is False,
            f"{label} cross_instrument_antal_aggregated must be false",
            errors,
        )
        if schema_version >= 10:
            for field in (
                "active_sell_row_count",
                "eligible_position_count",
                "covered_position_count",
                "zero_sell_material_positions",
                "per_instrument",
                "strategy_target_mismatch_position_count",
                "verified_non_stop_eligible_position_count",
                "verified_non_stop_eligible_positions",
            ):
                _require(
                    field in account,
                    f"{label} canonical field {field} is required",
                    errors,
                )
        scope_rows = dynamic_by_scope.get(scope, [])
        eligible_rows = [
            row
            for row in scope_rows
            if _material_stop_eligible_dynamic_row(
                row,
                reference_time=reference_time,
            )
        ]
        eligible_by_orderbook = {
            str(row.get("orderbook_id") or ""): row for row in eligible_rows
        }

        coverage_status = str(
            _first_present(
                account,
                "coverage_status",
                "broker_sell_protection_status",
            )
            or ""
        ).strip().upper()
        review_status = str(
            _first_present(
                account,
                "review_status",
                "broker_sell_protection_review_status",
            )
            or ""
        ).strip().upper()
        active_sell_row_count = _first_present(
            account,
            "active_sell_row_count",
            "active_sell_count",
        )
        eligible_position_count = account.get("eligible_position_count")
        covered_position_count = _first_present(
            account,
            "covered_position_count",
            "positions_with_active_sell_count",
        )
        zero_sell_value = _first_present(
            account,
            "zero_sell_material_positions",
            "zero_sell_material_position_count",
        )
        zero_sell_count = _zero_sell_position_count(zero_sell_value)
        per_instrument = _broker_sell_per_instrument_rows(
            account.get("per_instrument")
        )
        reported_target_mismatch_count = account.get(
            "strategy_target_mismatch_position_count"
        )
        verified_non_stop_count = account.get(
            "verified_non_stop_eligible_position_count"
        )
        verified_non_stop_positions = account.get(
            "verified_non_stop_eligible_positions"
        )

        _require(
            coverage_status in BROKER_SELL_COVERAGE_STATUSES,
            f"{label} coverage_status is invalid",
            errors,
        )
        _require(
            review_status in BROKER_SELL_REVIEW_STATUSES,
            f"{label} review_status is invalid",
            errors,
        )
        _require(
            _nonnegative_integer(active_sell_row_count),
            f"{label} active_sell_row_count must be a non-negative integer",
            errors,
        )
        _require(
            _nonnegative_integer(eligible_position_count),
            f"{label} eligible_position_count must be a non-negative integer",
            errors,
        )
        _require(
            _nonnegative_integer(covered_position_count),
            f"{label} covered_position_count must be a non-negative integer",
            errors,
        )
        _require(
            zero_sell_count is not None,
            f"{label} zero_sell_material_positions must be a list or non-negative count",
            errors,
        )
        _require(
            per_instrument is not None,
            f"{label} per_instrument evidence must be a list or map",
            errors,
        )
        _require(
            _nonnegative_integer(reported_target_mismatch_count),
            f"{label} strategy_target_mismatch_position_count must be a non-negative integer",
            errors,
        )
        _require(
            _nonnegative_integer(verified_non_stop_count),
            f"{label} verified_non_stop_eligible_position_count must be a non-negative integer",
            errors,
        )
        _require(
            isinstance(verified_non_stop_positions, list),
            f"{label} verified_non_stop_eligible_positions must be a list",
            errors,
        )
        expected_verified_non_stop = [
            row
            for row in scope_rows
            if _verified_non_stop_eligible_dynamic_row(
                row,
                reference_time=reference_time,
            )
        ]
        if _nonnegative_integer(verified_non_stop_count):
            _require(
                verified_non_stop_count == len(expected_verified_non_stop),
                f"{label} verified non-stop count differs from current sourced capability evidence",
                errors,
            )
        if isinstance(verified_non_stop_positions, list):
            recorded_verified_ids = {
                str(row.get("orderbook_id") or "").strip()
                for row in verified_non_stop_positions
                if isinstance(row, dict)
            }
            expected_verified_ids = {
                str(row.get("orderbook_id") or "").strip()
                for row in expected_verified_non_stop
            }
            _require(
                len(recorded_verified_ids) == len(verified_non_stop_positions)
                and recorded_verified_ids == expected_verified_ids,
                f"{label} verified non-stop identities differ from current sourced capability evidence",
                errors,
            )

        if _nonnegative_integer(eligible_position_count):
            _require(
                eligible_position_count == len(eligible_rows),
                f"{label} eligible_position_count differs from dynamic material stop-eligible rows",
                errors,
            )
        derived_with_sell = 0
        derived_zero_ids: list[str] = []
        derived_eligible_active_rows = 0
        derived_target_mismatches = 0
        any_partial = False
        per_instrument_ids: set[str] = set()
        for row_index, instrument_row in enumerate(per_instrument or []):
            row_label = f"{label}.per_instrument[{row_index}]"
            if schema_version >= 10:
                for field in (
                    "orderbook_id",
                    "holding_antal",
                    "active_sell_row_count",
                    "active_sell_antal",
                    "protected_antal",
                    "active_sell_rows",
                ):
                    _require(
                        field in instrument_row,
                        f"{row_label}.{field} is required by the canonical schema",
                        errors,
                    )
            orderbook_id = str(instrument_row.get("orderbook_id") or "").strip()
            dynamic_row = eligible_by_orderbook.get(orderbook_id)
            _require(
                bool(orderbook_id) and orderbook_id not in per_instrument_ids,
                f"{row_label}.orderbook_id is missing or duplicated",
                errors,
            )
            per_instrument_ids.add(orderbook_id)
            _require(
                dynamic_row is not None,
                f"{row_label} is not a current material stop-eligible position",
                errors,
            )
            if dynamic_row is None:
                continue
            holding_antal = instrument_row.get(
                "holding_antal", instrument_row.get("holding")
            )
            protected_antal = instrument_row.get("protected_antal")
            row_active_sell_count = _first_present(
                instrument_row,
                "active_sell_row_count",
                "active_sell_count",
            )
            row_active_sell_antal = _first_present(
                instrument_row,
                "active_sell_antal",
                "active_sell_volume",
            )
            active_sell_rows = instrument_row.get("active_sell_rows")
            target_status = str(
                instrument_row.get("strategy_target_coverage_status") or ""
            ).strip().upper()
            protection_target_antal = instrument_row.get(
                "protection_target_antal"
            )
            retained_core_antal = instrument_row.get("retained_core_antal")
            if "protection_target_antal" in dynamic_row:
                _require(
                    protection_target_antal
                    == dynamic_row.get("protection_target_antal"),
                    f"{row_label}.protection_target_antal differs from the dynamic row",
                    errors,
                )
            if "retained_core_antal" in dynamic_row:
                _require(
                    retained_core_antal == dynamic_row.get("retained_core_antal"),
                    f"{row_label}.retained_core_antal differs from the dynamic row",
                    errors,
                )
            _require(
                holding_antal == dynamic_row.get("live_holding"),
                f"{row_label}.holding_antal differs from the dynamic row",
                errors,
            )
            _require(
                row_active_sell_antal == dynamic_row.get("active_sell_volume"),
                f"{row_label}.active_sell_antal differs from the dynamic row",
                errors,
            )
            _require(
                _nonnegative_integer(row_active_sell_count),
                f"{row_label}.active_sell_row_count must be a non-negative integer",
                errors,
            )
            _require(
                _nonnegative_number(protected_antal),
                f"{row_label}.protected_antal must be a non-negative number",
                errors,
            )
            _require(
                isinstance(active_sell_rows, list),
                f"{row_label}.active_sell_rows must be a list",
                errors,
            )
            _validate_dynamic_no_stop_evidence(
                instrument_row,
                reference_time=reference_time,
                label=row_label,
                errors=errors,
            )
            _require(
                target_status in STRATEGY_TARGET_COVERAGE_STATUSES,
                f"{row_label}.strategy_target_coverage_status is missing or invalid",
                errors,
            )
            if _nonnegative_integer(row_active_sell_count) and row_active_sell_count > 0:
                _require(
                    target_status != "NOT_APPLICABLE",
                    f"{row_label} active SELL row cannot have NOT_APPLICABLE strategy target coverage",
                    errors,
                )
            elif _nonnegative_number(protection_target_antal) and protection_target_antal > 0:
                _require(
                    target_status in STRATEGY_TARGET_MISMATCH_STATUSES,
                    f"{row_label} positive target without a SELL must count as a mismatch",
                    errors,
                )
            elif target_status == "NOT_APPLICABLE" and (
                "target_coverage_state_counts" in account
                or reference_time is None or reference_time.date() >= date(2026, 12, 14)
            ):
                _require(
                    instrument_row.get("no_stop_exception_evidence_status") == "CURRENT"
                    and instrument_row.get("no_stop_exception_protection_choice") == "DELIBERATELY_UNPROTECTED_CORE",
                    f"{row_label} NOT_APPLICABLE requires a current deliberate no-stop decision",
                    errors,
                )
            if target_status in STRATEGY_TARGET_MISMATCH_STATUSES:
                derived_target_mismatches += 1
            if (
                _nonnegative_number(protection_target_antal)
                and _nonnegative_number(retained_core_antal)
                and _nonnegative_number(holding_antal)
            ):
                _require(
                    abs(
                        protection_target_antal
                        + retained_core_antal
                        - holding_antal
                    )
                    <= 1e-8,
                    f"{row_label} target plus retained core differs from holding",
                    errors,
                )
            if target_status == "MATCHED":
                _require(
                    _nonnegative_number(protection_target_antal)
                    and protection_target_antal > 0
                    and _nonnegative_number(retained_core_antal),
                    f"{row_label} MATCHED target requires positive protection_target_antal and non-negative retained_core_antal",
                    errors,
                )
                if _nonnegative_number(row_active_sell_antal):
                    _require(
                        protection_target_antal == row_active_sell_antal,
                        f"{row_label} MATCHED target differs from active SELL Antal",
                        errors,
                    )
            elif target_status == "UNDERCOVERED" and _nonnegative_number(
                protection_target_antal
            ):
                _require(
                    _nonnegative_number(row_active_sell_antal)
                    and row_active_sell_antal < protection_target_antal,
                    f"{row_label} UNDERCOVERED status contradicts target Antal",
                    errors,
                )
            elif target_status == "OVERCOVERED" and _nonnegative_number(
                protection_target_antal
            ):
                _require(
                    _nonnegative_number(row_active_sell_antal)
                    and row_active_sell_antal > protection_target_antal,
                    f"{row_label} OVERCOVERED status contradicts target Antal",
                    errors,
                )
            active_row_ids: list[str] = []
            active_row_antal: list[float] = []
            for active_index, active_row in enumerate(active_sell_rows or []):
                active_label = f"{row_label}.active_sell_rows[{active_index}]"
                if not isinstance(active_row, dict):
                    errors.append(f"{active_label} must be an object")
                    continue
                if schema_version >= 10:
                    _require(
                        "antal" in active_row,
                        f"{active_label}.antal is required by the canonical schema",
                        errors,
                    )
                antal = _first_present(active_row, "antal", "volume")
                _require(
                    _nonnegative_number(antal) and antal > 0,
                    f"{active_label}.antal must be a positive number",
                    errors,
                )
                if _nonnegative_number(antal):
                    active_row_antal.append(float(antal))
                row_id = str(
                    _first_present(
                        active_row,
                        "stop_loss_id",
                        "order_id",
                        "id",
                    )
                    or ""
                ).strip()
                if row_id:
                    active_row_ids.append(row_id)
            _require(
                len(active_row_ids) == len(set(active_row_ids)),
                f"{row_label}.active_sell_rows contains duplicate broker IDs",
                errors,
            )
            if _nonnegative_integer(row_active_sell_count) and _nonnegative_number(
                row_active_sell_antal
            ):
                _require(
                    (row_active_sell_count == 0) == (row_active_sell_antal == 0),
                    f"{row_label} active SELL row count/Antal are inconsistent",
                    errors,
                )
                if isinstance(active_sell_rows, list):
                    _require(
                        len(active_sell_rows) == row_active_sell_count,
                        f"{row_label}.active_sell_rows count differs from active_sell_row_count",
                        errors,
                    )
                    _require(
                        abs(sum(active_row_antal) - float(row_active_sell_antal))
                        <= 1e-8,
                        f"{row_label}.active_sell_rows Antal does not sum to the per-orderbook active SELL Antal",
                        errors,
                    )
                derived_eligible_active_rows += row_active_sell_count
                if row_active_sell_count > 0:
                    derived_with_sell += 1
                else:
                    derived_zero_ids.append(orderbook_id)
            if _nonnegative_number(protected_antal):
                _require(
                    protected_antal <= dynamic_row.get("live_holding", 0),
                    f"{row_label}.protected_antal exceeds holding_antal",
                    errors,
                )
                _require(
                    protected_antal <= dynamic_row.get("active_sell_volume", 0),
                    f"{row_label}.protected_antal exceeds active SELL Antal",
                    errors,
                )
                _require(
                    protected_antal
                    == min(
                        dynamic_row.get("live_holding", 0),
                        dynamic_row.get("active_sell_volume", 0),
                    ),
                    f"{row_label}.protected_antal does not match per-orderbook broker SELL coverage",
                    errors,
                )
                if dynamic_row.get("active_sell_volume", 0) > 0:
                    _require(
                        protected_antal > 0,
                        f"{row_label} active SELL row has zero actual protected Antal",
                        errors,
                    )
                any_partial = any_partial or (
                    0 < protected_antal < dynamic_row.get("live_holding", 0)
                )

        _require(
            per_instrument_ids == set(eligible_by_orderbook),
            f"{label} per_instrument identities differ from dynamic material stop-eligible rows",
            errors,
        )
        if _nonnegative_integer(covered_position_count):
            _require(
                covered_position_count == derived_with_sell,
                f"{label} covered_position_count differs from per_instrument evidence",
                errors,
            )
        if _nonnegative_integer(active_sell_row_count):
            _require(
                active_sell_row_count >= derived_eligible_active_rows,
                f"{label} active_sell_row_count is below the eligible per_instrument row count",
                errors,
            )
        if _nonnegative_integer(reported_target_mismatch_count):
            _require(
                reported_target_mismatch_count == derived_target_mismatches,
                f"{label} strategy target mismatch count differs from per-instrument evidence",
                errors,
            )
        if zero_sell_count is not None:
            _require(
                zero_sell_count == len(derived_zero_ids),
                f"{label} zero_sell_material_positions differs from per_instrument evidence",
                errors,
            )
            if isinstance(zero_sell_value, list):
                recorded_ids = {
                    str(item.get("orderbook_id") or "").strip()
                    if isinstance(item, dict)
                    else str(item).strip()
                    for item in zero_sell_value
                }
                _require(
                    recorded_ids == set(derived_zero_ids),
                    f"{label} zero-SELL material identities differ from per_instrument evidence",
                    errors,
                )

        if zero_sell_count is not None and zero_sell_count > 0:
            _require(
                coverage_status == "BROKER_SELL_PROTECTION_ABSENT"
                and review_status == "PROTECTION_REVIEW_REQUIRED",
                f"{label} material zero-SELL rows must be BROKER_SELL_PROTECTION_ABSENT / PROTECTION_REVIEW_REQUIRED",
                errors,
            )
        elif zero_sell_count == 0 and eligible_position_count == 0:
            _require(
                coverage_status == "NOT_APPLICABLE"
                and review_status == "CURRENT",
                f"{label} empty eligible universe must be current NOT_APPLICABLE",
                errors,
            )
        elif zero_sell_count == 0 and _nonnegative_integer(
            eligible_position_count
        ):
            _require(
                covered_position_count == eligible_position_count,
                f"{label} every eligible position must have an active SELL row",
                errors,
            )
            expected_status = (
                "BROKER_SELL_PROTECTION_PARTIAL"
                if any_partial
                else "BROKER_SELL_PROTECTION_PRESENT"
            )
            expected_review_status = (
                "PROTECTION_REVIEW_REQUIRED"
                if derived_target_mismatches
                else "CURRENT"
            )
            _require(
                coverage_status == expected_status
                and review_status == expected_review_status,
                f"{label} coverage/review status contradicts per-instrument protected and target Antal",
                errors,
            )
    return state


def validate_pinned_sell_assessment(
    dynamic: dict[str, Any], errors: list[str], *, require_clean: bool = False
) -> None:
    """A pinned recovery projection is not itself a SELL-coverage assessment."""
    governance = dynamic.get("live_governance")
    blocks = [
        container["broker_sell_protection"] for container in (dynamic, governance)
        if isinstance(container, dict) and "broker_sell_protection" in container
    ]
    if not blocks:
        if require_clean:
            errors.append("pinned broker SELL protection is NOT_ASSESSED")
        return
    if not isinstance(blocks[0], dict) or any(block != blocks[0] for block in blocks):
        errors.append("pinned broker SELL protection is malformed or contradictory")
        return
    rows = dynamic.get("rows")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        errors.append("pinned broker SELL protection has no checkable position rows")
        return
    state = _validate_dynamic_broker_sell_protection(dynamic, rows, schema_version=10, errors=errors)
    accounts = state.get("accounts")
    if state["assessment_status"] != "ASSESSED":
        if require_clean:
            errors.append("pinned broker SELL protection is NOT_ASSESSED")
        if accounts and any(
            row.get("coverage_status", "NOT_ASSESSED") != "NOT_ASSESSED"
            or row.get("review_status", "NOT_ASSESSED") != "NOT_ASSESSED"
            or row.get("assessment_status", "NOT_ASSESSED") != "NOT_ASSESSED"
            for row in accounts
        ):
            errors.append("unassessed pinned broker SELL block claims account coverage")
        return
    if not isinstance(accounts, list) or len(accounts) != len(EXPECTED_DYNAMIC_SCOPES):
        errors.append("pinned broker SELL protection requires one assessment per exact account")
    if not rows or any(not _nonnegative_number(row.get("live_holding")) for row in rows):
        errors.append("pinned broker SELL assessment cannot infer a flat position from missing holdings")
    if require_clean and any(row.get("review_status") != "CURRENT" for row in accounts or []):
        errors.append("pinned broker SELL protection retains an outstanding account review")


def describe_dynamic_broker_sell_protection(payload: dict[str, Any]) -> str:
    state = dynamic_broker_sell_protection_state(payload)
    if not state["explicit"] or state["assessment_status"] != "ASSESSED":
        return "NOT_ASSESSED (active SELL rows and zero-SELL H>1 positions unknown)"
    parts: list[str] = []
    for account in state.get("accounts") or []:
        tenant = str(account.get("tenant_session_id") or "unknown")
        coverage = str(
            _first_present(
                account,
                "coverage_status",
                "broker_sell_protection_status",
            )
            or "UNKNOWN"
        ).strip().upper()
        active_rows = _first_present(
            account,
            "active_sell_row_count",
            "active_sell_count",
        )
        eligible_count = account.get("eligible_position_count")
        covered_count = _first_present(
            account,
            "covered_position_count",
            "positions_with_active_sell_count",
        )
        zero_count = _zero_sell_position_count(
            _first_present(
                account,
                "zero_sell_material_positions",
                "zero_sell_material_position_count",
            )
        )
        parts.append(
            f"{tenant}:{coverage}/active_rows={active_rows}/"
            f"eligible_positions={eligible_count}/covered_positions={covered_count}/"
            f"zero_sell_h_gt_1={zero_count}"
        )
    return ", ".join(parts) or "NOT_ASSESSED"


def validate_dynamic_live_coverage(payload: dict[str, Any]) -> list[str]:
    """Validate current dynamic buyback governance without granting order authority."""

    errors: list[str] = []
    try:
        schema_version = int(payload.get("schema_version", 1) or 1)
    except (TypeError, ValueError):
        schema_version = 1
    rows = payload.get("rows", [])
    summary = payload.get("summary", {})
    governance = payload.get("live_governance", {})
    output_contract = payload.get("user_facing_output_contract", {})

    _require(
        payload.get("artifact") == "PORTFOLIO_BUYBACK_LIVE_COVERAGE",
        "dynamic buyback artifact id missing",
        errors,
    )
    _require(payload.get("authority") == "REVIEW_ONLY", "dynamic buyback authority must be REVIEW_ONLY", errors)
    _require(payload.get("broker_mutation_authorized") is False, "dynamic buyback broker mutation must be false", errors)
    _require(bool(str(payload.get("generated_at") or "").strip()), "dynamic buyback generated_at missing", errors)
    dynamic_reference_time = _latest_time(payload.get("generated_at"), payload.get("live_state_as_of"))
    _require(dynamic_reference_time is not None, "dynamic buyback reference time is invalid", errors)
    _require(bool(str(payload.get("live_state_as_of") or "").strip()), "dynamic buyback live_state_as_of missing", errors)
    _require(
        "No fixed historical candidate count" in str(payload.get("universe_contract") or ""),
        "dynamic universe contract must reject fixed historical counts",
        errors,
    )
    _require(output_contract.get("percentage_only") is True, "dynamic output must be percentage-only", errors)
    _require(output_contract.get("raw_prices_prohibited") is True, "dynamic output must prohibit raw prices", errors)
    _require(output_contract.get("raw_triggers_prohibited") is True, "dynamic output must prohibit raw triggers", errors)
    _require(
        output_contract.get("monetary_order_values_prohibited") is True,
        "dynamic output must prohibit monetary order values",
        errors,
    )
    _require(
        output_contract.get("unsupported_stages") == "PERCENTAGE_NOT_SET",
        "dynamic unsupported-stage marker must be PERCENTAGE_NOT_SET",
        errors,
    )

    scopes = {
        (str(row.get("tenant_session_id") or ""), str(row.get("account_id") or ""))
        for row in payload.get("scope", [])
        if isinstance(row, dict)
    }
    _require(scopes == EXPECTED_DYNAMIC_SCOPES, "dynamic buyback scope must contain both exact accounts", errors)
    _require(governance.get("sessions_verified") is True, "dynamic buyback sessions must be verified", errors)
    _require(
        governance.get("authorization_off") == {render_scope_text("__PRIMARY_TENANT__"): True, render_scope_text("__SECONDARY_TENANT__"): True},
        "dynamic buyback live authorization must be off for both tenants",
        errors,
    )
    _require(
        governance.get(render_scope_text("__PRIMARY_TENANT___unresolved_position_drift")) == 0
        and governance.get(render_scope_text("__SECONDARY_TENANT___unresolved_position_drift")) == 0,
        "dynamic buyback position drift must be zero",
        errors,
    )
    _require(isinstance(rows, list) and bool(rows), "dynamic buyback rows must be a non-empty list", errors)
    if not isinstance(rows, list):
        return errors

    keys: list[tuple[str, str, str]] = []
    supported_count = 0
    percentage_not_set_count = 0
    full_path_evidence_count = 0
    crossed_path_count = 0
    missed_path_repair_count = 0
    named_path_review_count = 0
    small_hold_revalidation_required_rows = 0
    small_hold_revalidation_status_counts: Counter[str] = Counter()
    vectors_by_instrument: dict[tuple[float, ...], set[str]] = defaultdict(set)
    required_fields = {
        "tenant_session_id",
        "account_id",
        "instrument",
        "orderbook_id",
        "live_holding",
        "market_value_band",
        "selection_reasons",
        "active_buy_volume",
        "active_sell_volume",
        "current_protection_classification",
        "low_exposure_decision",
        "buyback_coverage_state",
        "stages_percent_below_sold_marker",
        "coverage_reason",
        "exact_next_gate",
    }
    if schema_version >= 3:
        required_fields.add("live_market_value_sek")
    if schema_version >= 4:
        required_fields.add("economic_resolution")
    for row in rows:
        if not isinstance(row, dict):
            errors.append("dynamic buyback contains a non-object row")
            continue
        tenant = str(row.get("tenant_session_id") or "")
        account = str(row.get("account_id") or "")
        orderbook = str(row.get("orderbook_id") or "")
        instrument = str(row.get("instrument") or "").strip()
        key = (tenant, account, orderbook)
        keys.append(key)
        _require(required_fields.issubset(row), f"dynamic buyback row fields missing for {key}", errors)
        _require((tenant, account) in EXPECTED_DYNAMIC_SCOPES, f"dynamic buyback account scope invalid for {key}", errors)
        _require(bool(orderbook), f"dynamic buyback orderbook missing for {key}", errors)
        _require(bool(instrument), f"dynamic buyback instrument missing for {key}", errors)
        _require(
            isinstance(row.get("live_holding"), (int, float)) and row.get("live_holding", -1) >= 0,
            f"dynamic buyback holding invalid for {key}",
            errors,
        )
        if schema_version >= 3:
            live_holding = row.get("live_holding")
            market_value = row.get("live_market_value_sek")
            _require(
                isinstance(market_value, (int, float)) and market_value >= 0,
                f"dynamic live market value invalid for {key}",
                errors,
            )
            if isinstance(live_holding, (int, float)) and isinstance(market_value, (int, float)):
                expected_band = (
                    "ZERO_POSITION"
                    if live_holding == 0
                    else "BELOW_20000_SEK"
                    if market_value < 20000
                    else "AT_OR_ABOVE_20000_SEK"
                )
                _require(
                    row.get("market_value_band") == expected_band,
                    f"dynamic market-value band contradicts live SEK value for {key}",
                    errors,
                )
        _require(
            isinstance(row.get("active_buy_volume"), (int, float)) and row.get("active_buy_volume", -1) >= 0,
            f"dynamic buyback active BUY volume invalid for {key}",
            errors,
        )
        _require(
            isinstance(row.get("active_sell_volume"), (int, float)) and row.get("active_sell_volume", -1) >= 0,
            f"dynamic buyback active SELL volume invalid for {key}",
            errors,
        )
        reasons = row.get("selection_reasons")
        _require(isinstance(reasons, list) and bool(reasons), f"dynamic buyback selection reasons missing for {key}", errors)
        if schema_version >= 3 and isinstance(reasons, list):
            _require(
                ("BELOW_20000_SEK" in reasons)
                == (row.get("market_value_band") == "BELOW_20000_SEK"),
                f"dynamic low-exposure selection reason contradicts market-value band for {key}",
                errors,
            )
        _require(
            row.get("buyback_coverage_state") in DYNAMIC_BUYBACK_STATES,
            f"dynamic buyback state invalid for {key}",
            errors,
        )
        _require(
            row.get("low_exposure_decision") in DYNAMIC_LOW_EXPOSURE_STATES,
            f"dynamic low-exposure decision invalid for {key}",
            errors,
        )
        _require(
            bool(str(row.get("current_protection_classification") or "").strip()),
            f"dynamic protection classification missing for {key}",
            errors,
        )
        _require(bool(str(row.get("coverage_reason") or "").strip()), f"dynamic coverage reason missing for {key}", errors)
        _require(bool(str(row.get("exact_next_gate") or "").strip()), f"dynamic exact next gate missing for {key}", errors)

        if schema_version >= 4:
            resolution = row.get("economic_resolution")
            _require(isinstance(resolution, dict), f"dynamic economic resolution missing for {key}", errors)
            if isinstance(resolution, dict):
                _require(
                    resolution.get("state") == row.get("low_exposure_decision"),
                    f"dynamic economic resolution state mismatch for {key}",
                    errors,
                )
                for field in ("source", "reason", "next_review"):
                    _require(
                        bool(str(resolution.get(field) or "").strip()),
                        f"dynamic economic resolution {field} missing for {key}",
                        errors,
                    )
            if row.get("low_exposure_decision") == "INTENTIONAL_MARKER_OR_CORE_HOLD":
                independent_protection_repair = (
                    row.get("current_protection_classification") == "REPAIR_REQUIRED"
                    and isinstance(resolution, dict)
                    and resolution.get("source")
                    == "CURRENT_REVIEWED_CORE_WITH_INDEPENDENT_PROTECTION_REPAIR"
                )
                _require(
                    row.get("current_protection_classification")
                    in {"CORE_HOLD_EXCEPTION", "MARKER_EXCEPTION"}
                    or independent_protection_repair,
                    f"dynamic intentional hold lacks a reviewed hold protection class for {key}",
                    errors,
                )
            if row.get("low_exposure_decision") == "BUILD_REVIEW":
                independent_ladder_gaps = _independent_dormant_ladder_decision_gaps(
                    row.get("dormant_ladder_decision"),
                    tenant_session_id=row.get("tenant_session_id"),
                    account_id=row.get("account_id"),
                    orderbook_id=row.get("orderbook_id"),
                    recovery_cycle_id=row.get("recovery_cycle_id"),
                    exact_open_sale_lot_ids=row.get("open_sale_lot_ids"),
                    target_rebuild_quantity=row.get("target_rebuild_quantity"),
                    stages_percent_below_sold_marker=row.get(
                        "stages_percent_below_sold_marker"
                    ),
                    stage_quantities=row.get("stage_quantities"),
                    allow_legacy=(
                        row.get("buyback_coverage_state") == "LADDER_DORMANT"
                        and not (
                            isinstance(row.get("full_path_evidence"), dict)
                            and row["full_path_evidence"].get("crossed_8pct_review_alarm")
                            is True
                        )
                    ),
                )
                independently_recorded_repair_ladder = (
                    row.get("buyback_coverage_state") == "REPAIR_REQUIRED"
                    and not independent_ladder_gaps
                    and isinstance(row.get("full_path_evidence"), dict)
                    and row["full_path_evidence"].get("crossed_8pct_review_alarm") is True
                    and row["full_path_evidence"].get("named_exception") is not True
                )
                _require(
                    (
                        row.get("buyback_coverage_state") in {"LADDER_ACTIVE", "LADDER_DORMANT"}
                        or independently_recorded_repair_ladder
                    )
                    and isinstance(row.get("stages_percent_below_sold_marker"), list)
                    and isinstance(row.get("stage_quantities"), list),
                    f"dynamic BUILD_REVIEW lacks a quantified stock-specific ladder for {key}",
                    errors,
                )
                if row.get("dormant_ladder_decision") is not None:
                    for gap in independent_ladder_gaps:
                        errors.append(
                            f"dynamic independent dormant ladder is invalid for {key}: {gap}"
                        )
                    if not independent_ladder_gaps:
                        for gap in _independent_dormant_ladder_semantic_gaps(row):
                            errors.append(
                                f"dynamic independent dormant ladder is invalid for {key}: {gap}"
                            )

            if schema_version >= 9 and isinstance(resolution, dict):
                live_holding = row.get("live_holding")
                market_value = row.get("live_market_value_sek")
                small_exposure = (
                    isinstance(live_holding, (int, float))
                    and not isinstance(live_holding, bool)
                    and live_holding > 0
                    and (
                        live_holding <= 5
                        or (
                            isinstance(market_value, (int, float))
                            and not isinstance(market_value, bool)
                            and market_value < 20_000
                        )
                    )
                )
                hold_revalidation_required = (
                    resolution.get("hold_revalidation_required") is True
                )
                if (
                    small_exposure
                    and row.get("low_exposure_decision")
                    == "INTENTIONAL_MARKER_OR_CORE_HOLD"
                ):
                    _require(
                        hold_revalidation_required,
                        f"dynamic small intentional hold lacks structured revalidation for {key}",
                        errors,
                    )
                if hold_revalidation_required:
                    small_hold_revalidation_required_rows += 1
                    status = str(resolution.get("revalidation_status") or "")
                    small_hold_revalidation_status_counts[status] += 1
                    _require(
                        status in SMALL_HOLD_REVALIDATION_STATUSES,
                        f"dynamic small-hold revalidation status is invalid for {key}",
                        errors,
                    )
                    _require(
                        resolution.get("revalidation_regular_session_limit")
                        == SMALL_HOLD_MAX_REGULAR_SESSIONS,
                        f"dynamic small-hold revalidation session limit is invalid for {key}",
                        errors,
                    )
                    _require(
                        resolution.get("revalidation_calendar_basis")
                        == SMALL_HOLD_CALENDAR_BASIS,
                        f"dynamic small-hold revalidation calendar basis is invalid for {key}",
                        errors,
                    )
                    for field in (
                        "economic_purpose",
                        "why_rebuild_is_currently_inferior",
                        "why_exit_is_currently_inferior",
                    ):
                        _require(
                            len(str(resolution.get(field) or "").strip()) >= 30,
                            f"dynamic small-hold {field} is not specific for {key}",
                            errors,
                        )

                    reviewed_at = _artifact_time(
                        resolution.get("revalidation_reviewed_at")
                    )
                    due_by = _artifact_date(resolution.get("revalidation_due_by"))
                    if status in {"CURRENT", "EXPIRED"}:
                        _require(
                            reviewed_at is not None and reviewed_at.tzinfo is not None,
                            f"dynamic small-hold reviewed timestamp is invalid for {key}",
                            errors,
                        )
                        _require(
                            due_by is not None,
                            f"dynamic small-hold deadline is invalid for {key}",
                            errors,
                        )
                        if reviewed_at is not None and reviewed_at.tzinfo is not None and due_by is not None:
                            _require(
                                due_by == _conservative_weekday_deadline(reviewed_at),
                                f"dynamic small-hold deadline exceeds or contradicts the five-session ceiling for {key}",
                                errors,
                            )
                        if dynamic_reference_time is not None and due_by is not None:
                            reference_date = dynamic_reference_time.astimezone(STOCKHOLM).date()
                            _require(
                                (status == "CURRENT") == (reference_date <= due_by),
                                f"dynamic small-hold revalidation status contradicts its deadline for {key}",
                                errors,
                            )
                    if status == "CURRENT":
                        _require(
                            row.get("low_exposure_decision")
                            == "INTENTIONAL_MARKER_OR_CORE_HOLD",
                            f"current small-hold revalidation is not an intentional hold for {key}",
                            errors,
                        )
                    else:
                        _require(
                            row.get("low_exposure_decision") == "REPAIR_REQUIRED",
                            f"stale small-hold revalidation did not fail closed for {key}",
                            errors,
                        )

        if schema_version >= 7 and isinstance(row.get("mixed_lot_resolution"), dict):
            mixed_resolution = row["mixed_lot_resolution"]
            _require(
                mixed_resolution.get("schema_version") in {2, 3}
                and mixed_resolution.get("broker_mutation") is False,
                f"dynamic R19 mixed-lot authority is invalid for {key}",
                errors,
            )
            target = row.get("target_rebuild_quantity")
            _require(
                target == mixed_resolution.get("remaining_open_quantity")
                if _is_positive_integer(mixed_resolution.get("remaining_open_quantity"))
                else target is None,
                f"dynamic R19 target does not equal the exact residual for {key}",
                errors,
            )
            if _is_positive_integer(mixed_resolution.get("remaining_open_quantity")):
                _require(
                    row.get("low_exposure_decision") != "EXIT_OR_NO_REENTRY_REVIEW",
                    f"dynamic R19 residual is incorrectly terminal for {key}",
                    errors,
                )

        if schema_version >= 5 and _is_positive_number(row.get("target_rebuild_quantity")):
            evidence = row.get("full_path_evidence")
            path_errors = _validate_embedded_path_evidence(
                evidence,
                key=key,
                expected_quantity=row.get("target_rebuild_quantity"),
            )
            errors.extend(path_errors)
            if isinstance(evidence, dict):
                full_path_evidence_count += 1
                crossed = evidence.get("crossed_8pct_review_alarm") is True
                named = evidence.get("named_exception") is True
                crossed_path_count += crossed
                missed_path_repair_count += crossed and not named
                named_path_review_count += crossed and named
                _require(
                    named == (row.get("current_protection_classification") == "NAMED_EXCEPTION"),
                    f"dynamic named-exception path flag mismatch for {key}",
                    errors,
                )
                _require(
                    evidence.get("active_buy_quantity") == row.get("active_buy_volume"),
                    f"dynamic active BUY quantity differs from complete-path evidence for {key}",
                    errors,
                )
                _require(
                    evidence.get("sale_attributed_active_buy_quantity")
                    == row.get("sale_attributed_active_buy_quantity", 0),
                    f"dynamic sale-attributed BUY quantity differs from complete-path evidence for {key}",
                    errors,
                )
                if crossed and not named:
                    _require(
                        row.get("buyback_coverage_state") == "REPAIR_REQUIRED",
                        f"crossed ordinary sold cycle is not REPAIR_REQUIRED for {key}",
                        errors,
                    )
                elif crossed:
                    _require(
                        row.get("buyback_coverage_state") == "LADDER_GAP"
                        and row.get("low_exposure_decision") == "NAMED_EXCEPTION"
                        and row.get("current_protection_classification") == "NAMED_EXCEPTION",
                        f"crossed named complete path is not separately review-blocked for {key}",
                        errors,
                    )
                if crossed and schema_version >= 6:
                    _validate_instrument_specific_path_context(row, evidence, key, errors)
                elif schema_version >= 8:
                    _require(
                        PATH_CONTEXT_FIELD not in row,
                        f"noncrossed complete path retains stale instrument-specific path context for {key}",
                        errors,
                    )
                    resolution = row.get("economic_resolution")
                    if isinstance(resolution, dict):
                        _require(
                            PATH_CONTEXT_FIELD not in resolution,
                            f"noncrossed economic resolution retains stale instrument-specific path context for {key}",
                            errors,
                        )
        elif schema_version >= 5:
            _require(
                row.get("full_path_evidence") is None,
                f"closed sold-cycle row carries unexpected open-lot path evidence for {key}",
                errors,
            )

        if (
            row.get("low_exposure_decision") == "EXIT_OR_NO_REENTRY_REVIEW"
            and _is_positive_number(
                row.get("sale_attributed_active_buy_quantity", row.get("active_buy_volume"))
            )
        ):
            errors.append(f"dynamic exit/no-reentry row is contradicted by active same-sale BUY inventory for {key}")

        if _is_terminal_no_reentry_dynamic_row(row):
            decision = row.get("no_reentry_decision")
            decision_sold_quantity = decision.get("sold_quantity") if isinstance(decision, dict) else None
            identity = {
                "tenant_session_id": tenant,
                "account_id": account,
                "orderbook_id": orderbook,
                "sale_date": row.get("latest_recent_sale_date"),
                "sold_quantity": decision_sold_quantity,
                "remaining_open_quantity": 0,
            }
            for gap in _no_reentry_decision_gaps(identity, decision, dynamic_reference_time):
                errors.append(f"dynamic no-reentry decision is invalid for {key}: {gap}")
            _require(
                row.get("buyback_coverage_state") == "LEDGER_ONLY"
                and row.get("sale_attributed_active_buy_quantity", row.get("active_buy_volume")) == 0
                and row.get("target_rebuild_quantity") is None
                and row.get("stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET",
                f"dynamic terminal no-reentry state is incomplete or contradicted for {key}",
                errors,
            )

        stages = row.get("stages_percent_below_sold_marker")
        quantities = row.get("stage_quantities")
        state = row.get("buyback_coverage_state")
        if stages == "PERCENTAGE_NOT_SET":
            percentage_not_set_count += 1
            _require(quantities is None, f"unsupported ladder must not carry stage quantities for {key}", errors)
            _require(
                state not in {"LADDER_ACTIVE", "LADDER_DORMANT"},
                f"active or dormant ladder lacks supported percentages for {key}",
                errors,
            )
            continue

        _require(isinstance(stages, list) and 1 <= len(stages) <= 3, f"dynamic ladder must have 1-3 stages for {key}", errors)
        if not isinstance(stages, list) or not stages:
            continue
        supported_count += 1
        _require(
            all(isinstance(value, (int, float)) and value > 0 for value in stages),
            f"dynamic ladder percentages must be positive for {key}",
            errors,
        )
        numeric_stages = tuple(float(value) for value in stages if isinstance(value, (int, float)))
        _require(
            len(numeric_stages) == len(stages)
            and list(numeric_stages) == sorted(numeric_stages)
            and len(set(numeric_stages)) == len(numeric_stages),
            f"dynamic ladder percentages must increase strictly for {key}",
            errors,
        )
        vectors_by_instrument[numeric_stages].add(orderbook)
        target = row.get("target_rebuild_quantity")
        _require(
            isinstance(target, (int, float)) and target > 0,
            f"supported dynamic ladder target quantity missing for {key}",
            errors,
        )
        if quantities is not None:
            _require(
                isinstance(quantities, list)
                and len(quantities) == len(stages)
                and all(isinstance(value, int) and value > 0 for value in quantities),
                f"dynamic ladder stage quantities invalid for {key}",
                errors,
            )
            if isinstance(quantities, list) and all(isinstance(value, int) for value in quantities):
                _require(sum(quantities) == target, f"dynamic ladder quantities do not equal target for {key}", errors)
        if state == "LADDER_ACTIVE":
            _require(row.get("active_buy_volume", 0) > 0, f"active dynamic ladder has no active BUY for {key}", errors)

    _require(len(keys) == len(set(keys)), "dynamic buyback contains duplicate account/orderbook rows", errors)
    for vector, orderbooks in vectors_by_instrument.items():
        _require(
            len(orderbooks) == 1,
            f"dynamic ladder vector {list(vector)} is duplicated across different instruments",
            errors,
        )

    scope_by_tenant = dict(EXPECTED_DYNAMIC_SCOPES)
    primary_rows = sum(
        row.get("tenant_session_id") == render_scope_text("__PRIMARY_TENANT__")
        and row.get("account_id") == scope_by_tenant.get(render_scope_text("__PRIMARY_TENANT__"))
        for row in rows
        if isinstance(row, dict)
    )
    secondary_rows = sum(
        row.get("tenant_session_id") == render_scope_text("__SECONDARY_TENANT__")
        and row.get("account_id") == scope_by_tenant.get(render_scope_text("__SECONDARY_TENANT__"))
        for row in rows
        if isinstance(row, dict)
    )
    one_share_rows = sum(row.get("live_holding") == 1 for row in rows if isinstance(row, dict))
    below_20000_rows = sum(
        row.get("market_value_band") == "BELOW_20000_SEK"
        for row in rows
        if isinstance(row, dict)
    )
    full_exit_rows = sum(
        "FULL_EXIT" in row.get("selection_reasons", [])
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("selection_reasons"), list)
    )
    pending_rows = sum(bool(row.get("pending_cleanup_id")) for row in rows if isinstance(row, dict))
    _require(summary.get("exact_account_rows") == len(rows), "dynamic summary exact row count mismatch", errors)
    _require(summary.get(render_scope_text("__PRIMARY_TENANT___rows")) == primary_rows, render_scope_text("dynamic summary __PRIMARY_LABEL__ count mismatch"), errors)
    _require(summary.get(render_scope_text("__SECONDARY_TENANT___rows")) == secondary_rows, render_scope_text("dynamic summary __SECONDARY_LABEL__ count mismatch"), errors)
    _require(primary_rows + secondary_rows == len(rows), "dynamic rows contain an unexpected account", errors)
    _require(summary.get("current_one_share_rows") == one_share_rows, "dynamic summary one-share count mismatch", errors)
    _require(summary.get("below_20000_sek_rows") == below_20000_rows, "dynamic summary low-exposure count mismatch", errors)
    if schema_version >= 3:
        at_or_above_rows = sum(
            row.get("market_value_band") == "AT_OR_ABOVE_20000_SEK"
            for row in rows
            if isinstance(row, dict)
        )
        _require(
            summary.get("at_or_above_20000_sek_rows") == at_or_above_rows,
            "dynamic summary at-or-above-20k count mismatch",
            errors,
        )
    _require(summary.get("full_exit_rows") == full_exit_rows, "dynamic summary full-exit count mismatch", errors)
    _require(
        _normalized_state_summary(summary.get("buyback_coverage_state_counts"), DYNAMIC_BUYBACK_STATES)
        == _count_states(rows, "buyback_coverage_state", DYNAMIC_BUYBACK_STATES),
        "dynamic buyback state counts mismatch",
        errors,
    )
    _require(
        _normalized_state_summary(summary.get("low_exposure_decision_counts"), DYNAMIC_LOW_EXPOSURE_STATES)
        == _count_states(rows, "low_exposure_decision", DYNAMIC_LOW_EXPOSURE_STATES),
        "dynamic low-exposure decision counts mismatch",
        errors,
    )
    if schema_version >= 9:
        _require(
            summary.get("small_hold_revalidation_required_rows")
            == small_hold_revalidation_required_rows,
            "dynamic small-hold revalidation required-row count mismatch",
            errors,
        )
        _require(
            _normalized_state_summary(
                summary.get("small_hold_revalidation_status_counts"),
                SMALL_HOLD_REVALIDATION_STATUSES,
            )
            == {
                status: small_hold_revalidation_status_counts.get(status, 0)
                for status in SMALL_HOLD_REVALIDATION_STATUSES
            },
            "dynamic small-hold revalidation status counts mismatch",
            errors,
        )
    _require(
        summary.get("percentage_ladders_with_supported_stages") == supported_count,
        "dynamic supported-ladder count mismatch",
        errors,
    )
    _require(
        summary.get("percentage_not_set_rows") == percentage_not_set_count,
        "dynamic PERCENTAGE_NOT_SET count mismatch",
        errors,
    )
    _require(supported_count + percentage_not_set_count == len(rows), "dynamic percentage coverage is incomplete", errors)
    _require(summary.get("pending_r6a_cleanup_rows") == pending_rows, "dynamic pending-cleanup count mismatch", errors)
    if schema_version >= 5:
        open_target_rows = sum(
            _is_positive_number(row.get("target_rebuild_quantity"))
            for row in rows
            if isinstance(row, dict)
        )
        _require(
            summary.get("full_path_evidence_rows") == full_path_evidence_count == open_target_rows,
            "dynamic full-path evidence count mismatch",
            errors,
        )
        _require(
            summary.get("rows_crossing_8pct_review_alarm") == crossed_path_count,
            "dynamic crossed-path count mismatch",
            errors,
        )
        _require(
            summary.get("repair_required_missed_path_rows") == missed_path_repair_count,
            "dynamic missed-path repair count mismatch",
            errors,
        )
        _require(
            summary.get("sold_cycle_repair_required_rows") == missed_path_repair_count,
            "dynamic sold-cycle repair count mismatch",
            errors,
        )
        _require(
            summary.get("named_exception_path_review_rows") == named_path_review_count,
            "dynamic named path-review count mismatch",
            errors,
        )
        _require(
            summary.get("rows_without_crossing_8pct_review_alarm")
            == full_path_evidence_count - crossed_path_count,
            "dynamic noncrossed path count mismatch",
            errors,
        )
        _require(
            summary.get("path_evidence_missing_rows") == 0,
            "dynamic path-evidence missing count must be zero",
            errors,
        )
    _validate_dynamic_broker_sell_protection(
        payload,
        rows,
        schema_version=schema_version,
        errors=errors,
    )
    return errors


def validate_staged_row(row: dict[str, Any], expected_volumes: tuple[int, ...]) -> list[str]:
    errors: list[str] = []
    key = (row.get("account_id"), row.get("ticker"))
    required = {
        "account_id",
        "tenant_session_id",
        "ticker",
        "instrument",
        "holding",
        "current_value_sek",
        "reference",
        "classification",
        "stages",
        "fx_presentation_rate_usd_sek",
        "promotion_gate",
    }
    _require(required.issubset(row), f"stock-specific ladder fields missing for {key}", errors)
    _require(str(row.get("reference", "")).strip() != "", f"reference missing for {key}", errors)
    _require("NOT_VALIDATED_LADDER" in str(row.get("classification", "")), f"ladder classification must remain unvalidated for {key}", errors)
    _require(bool(str(row.get("promotion_gate", "")).strip()), f"promotion gate missing for {key}", errors)

    stages = row.get("stages", [])
    _require(isinstance(stages, list) and 1 <= len(stages) <= 3, f"stage count must be 1-3 for {key}", errors)
    if not isinstance(stages, list) or not stages:
        return errors
    _require(tuple(stage.get("volume") for stage in stages) == expected_volumes, f"stage volumes do not match source contract for {key}", errors)
    pulls = [float(stage.get("pullback_percent", 0)) for stage in stages]
    _require(all(pull > 0 for pull in pulls), f"pullback percentages must be positive for {key}", errors)
    _require(pulls == sorted(pulls) and len(set(pulls)) == len(pulls), f"pullback percentages must increase by stage for {key}", errors)
    _require(10.0 <= pulls[-1] <= 15.0, f"final stage must be within 10-15% for {key}", errors)
    _require(
        all({"volume", "pullback_percent", "review_price_usd", "mark_implied_sek"}.issubset(stage) for stage in stages),
        f"stage price fields missing for {key}",
        errors,
    )
    if all("review_price_usd" in stage for stage in stages):
        prices = [float(stage["review_price_usd"]) for stage in stages]
        _require(prices == sorted(prices, reverse=True), f"review prices must decrease by stage for {key}", errors)
    return errors


def validate(plan: dict[str, Any], table: str) -> list[str]:
    errors: list[str] = []
    authority = plan.get("authority", {})
    guard = plan.get("render_guard", {})
    contract = plan.get("presentation_contract", {})
    latest_recovery = plan.get("latest_sold_slice_recovery_refresh", {})
    latest_inventory = plan.get("latest_active_buy_governance_audit", {})
    expected = governance_expectation("legacy_buyback")

    _require(authority.get("trade_authority") is False, "trade authority must be false", errors)
    _require(authority.get("broker_mutation") is False, "broker mutation must be false", errors)
    ladders = plan.get("validated_ladders")
    _require(isinstance(ladders, list), "validated_ladders must be a list", errors)
    _require(guard.get("current_source_of_truth") is not None, "render source must be declared", errors)
    _require(guard.get("stale_template_status") == "HISTORICAL_METADATA_ONLY", "stale templates must be historical-only", errors)
    _require(guard.get("stale_template_count") == expected["stale_template_count"], "unexpected stale-template count", errors)
    _require("validated_ladders" in contract.get("main_table_rule", ""), "main table rule must name validated ladders", errors)
    _require("active broker BUY rows are not printed as ladders" in guard.get("table_assertions", []), "active-row render assertion missing", errors)
    _require("sold-slice recovery is a separate queue" in guard.get("table_assertions", []), "sold-slice separation assertion missing", errors)
    _require("repair-needed floating rows are separate" in guard.get("table_assertions", []), "floating-child separation assertion missing", errors)
    for key in expected["recovery_refresh_keys"]:
        _require(bool(latest_recovery.get(key)), f"sold-slice refresh missing: {key}", errors)
    _require(latest_inventory.get("active_buy_rows") == expected["active_buy_rows"], "active BUY inventory count differs from trusted history", errors)
    _require(latest_inventory.get("validated_ladders") == 0, "inventory must record zero validated ladders", errors)
    _require("**Validated ladder:** none." in table, "table must state that no ladder is validated", errors)
    _require("## Live sold-slice recovery queue" in table, "sold-slice queue section missing", errors)
    _require("## Structures requiring repair, not ladder promotion" in table, "repair section missing", errors)
    _require("## Conditional-row control inventory" in table, "control inventory section missing", errors)
    _require("20%" not in table, "historical 20% template must not render in current table", errors)
    return errors


def validate_current_live_refresh(plan: dict[str, Any], table: str) -> list[str]:
    """Validate a successful exact refresh without granting trade authority."""

    errors: list[str] = []
    authority = plan.get("authority", {})
    controls = plan.get("live_control", {})
    contract = plan.get("render_contract", {})
    freshness = plan.get("freshness", {})
    staged = plan.get("dormant_staged_rebuilds", [])

    _require(authority.get("trade_authority") is False, "trade authority must be false", errors)
    _require(authority.get("broker_mutation") is False, "broker mutation must be false", errors)
    _require(authority.get("paper_mutation") is False, "paper mutation must be false", errors)
    _require(
        freshness.get("status") in {"CURRENT_LIVE_REFRESH", "LIVE_REFRESH_VERIFIED"},
        "current ladder refresh status must be explicitly live-verified",
        errors,
    )
    _require(freshness.get("live_state_current") is True, "current ladder refresh must mark live state current", errors)
    _require(freshness.get("live_refresh_verified") is True, "current ladder refresh must be verified", errors)
    _require(
        freshness.get("requires_new_scoped_live_refresh_before_action") is False,
        "current ladder refresh must clear the refresh gate",
        errors,
    )
    _require(
        freshness.get("last_refresh_attempt_status") in {"LIVE_REFRESH_VERIFIED", "RECORDED"},
        "current ladder refresh attempt status must be explicit",
        errors,
    )
    _require("Fresh exact live snapshot:" in table, "current table must label the exact live snapshot", errors)
    _require("Latest stamped source snapshot:" not in table, "current table must not retain a stamped-only header", errors)
    _require("## Snapshot controls (not current live)" not in table, "current table must not retain stale controls", errors)
    _require(contract.get("active_broker_rows_are_not_ladders") is True, "broker rows must remain separate", errors)
    _require(contract.get("historical_20_percent_templates") == "HISTORICAL_METADATA_ONLY", "historical templates must remain metadata-only", errors)
    _require(
        contract.get("validated_ladder_count") == len(contract.get("validated_ladders", [])),
        "validated ladder count/list mismatch",
        errors,
    )
    _require(controls.get("live_authorization") == {render_scope_text("__PRIMARY_TENANT__"): False, render_scope_text("__SECONDARY_TENANT__"): False}, "live authorization must be off", errors)
    _require(controls.get("raw_failed_orders") == {render_scope_text("__PRIMARY_TENANT__"): 0, render_scope_text("__SECONDARY_TENANT__"): 0}, "raw failed-order control is not zero", errors)
    _require(controls.get("protection_gaps") == {render_scope_text("__PRIMARY_TENANT__"): 0, render_scope_text("__SECONDARY_TENANT__"): 0}, "protection-gap control is not zero", errors)
    _require(isinstance(staged, list), "current dormant staged rebuilds must be a list", errors)
    for row in staged:
        stages = row.get("stages", []) if isinstance(row, dict) else []
        expected_volumes = tuple(stage.get("volume") for stage in stages) if isinstance(stages, list) else ()
        errors.extend(validate_staged_row(row, expected_volumes))
    return errors


def validate_live_refresh(plan: dict[str, Any], table: str) -> list[str]:
    """Validate the dated live-refresh schema used after the initial repair."""

    errors: list[str] = []
    authority = plan.get("authority", {})
    controls = plan.get("live_control", {})
    contract = plan.get("render_contract", {})
    staged = plan.get("dormant_staged_rebuilds", [])
    freshness = plan.get("freshness", {})

    if freshness.get("live_refresh_verified") is True:
        return validate_current_live_refresh(plan, table)

    _require(authority.get("trade_authority") is False, "trade authority must be false", errors)
    _require(authority.get("broker_mutation") is False, "broker mutation must be false", errors)
    _require(authority.get("paper_mutation") is False, "paper mutation must be false", errors)
    _require(freshness.get("status") == "STAMPED_REVIEW_SNAPSHOT", "ladder freshness must be stamped review-only", errors)
    _require(freshness.get("live_state_current") is False, "ladder source must not claim current live state", errors)
    _require(freshness.get("live_refresh_verified") is False, "ladder source must not claim verified live refresh", errors)
    _require(
        freshness.get("requires_new_scoped_live_refresh_before_action") is True,
        "ladder source must require a new scoped refresh before action",
        errors,
    )
    _require(freshness.get("last_refresh_attempt_status") == "SESSION_UNAVAILABLE", "ladder refresh failure state must be explicit", errors)
    _require("Latest stamped source snapshot:" in table, "table must label the source as stamped, not live", errors)
    _require("## Snapshot controls (not current live)" in table, "table must label controls as non-current", errors)
    _require("Fresh exact live snapshot:" not in table, "table must not claim a current live snapshot", errors)
    _require(contract.get("validated_ladders") == [], "validated ladder list must be empty until promotion", errors)
    _require(contract.get("validated_ladder_count") == 0, "validated ladder count must be zero", errors)
    _require(contract.get("active_broker_rows_are_not_ladders") is True, "broker rows must remain separate", errors)
    _require(contract.get("historical_20_percent_templates") == "HISTORICAL_METADATA_ONLY", "historical templates must be metadata-only", errors)
    scope = get_governance_scope()
    historical = governance_expectation("legacy_buyback")
    expected_stages = {
        (getattr(scope, row["account"]).account_id, row["ticker"]): tuple(row["volumes"])
        for row in governance_expectation("staged_rebuilds")
    }
    _require(len(staged) == len(expected_stages), "dormant staged rebuild count differs from trusted history", errors)
    for row in staged:
        key = (row.get("account_id"), row.get("ticker"))
        _require(key in expected_stages, f"unexpected dormant rebuild source row: {key}", errors)
        if key in expected_stages:
            errors.extend(validate_staged_row(row, expected_stages[key]))
    _require(controls.get("regular_open_orders") == {render_scope_text("__PRIMARY_TENANT__"): 0, render_scope_text("__SECONDARY_TENANT__"): 0}, "regular open-order control is not zero", errors)
    _require(controls.get("raw_failed_orders") == {render_scope_text("__PRIMARY_TENANT__"): 0, render_scope_text("__SECONDARY_TENANT__"): 0}, "raw failed-order control is not zero", errors)
    _require(controls.get("protection_gaps") == {render_scope_text("__PRIMARY_TENANT__"): 0, render_scope_text("__SECONDARY_TENANT__"): 0}, "protection-gap control is not zero", errors)
    _require(controls.get("live_authorization") == {render_scope_text("__PRIMARY_TENANT__"): False, render_scope_text("__SECONDARY_TENANT__"): False}, "live authorization must be off", errors)
    _require(controls.get("stop_audits") == historical["stop_audits"], "stop-audit control is incomplete", errors)
    manual = {item.get("ticker"): item for item in plan.get("manual_exit_review", [])}
    for ticker, classification in historical["manual_classifications"].items():
        _require(manual.get(ticker, {}).get("classification") == classification, f"manual-exit classification missing: {ticker}", errors)
    _require(len(plan.get("repair_needed", [])) == historical["repair_needed_count"], "repair-needed floating-child inventory differs from trusted history", errors)
    _require("## Dormant staged rebuilds" in table, "dormant rebuild section missing", errors)
    _require(
        ("## Manual exits without a ladder" in table or "## Manual exits and recovery separation" in table),
        "manual-exit section missing",
        errors,
    )
    _require("## Repair-needed floating children" in table, "repair section missing", errors)
    _require("Validated ladder:** none" in table, "table must state that no ladder is validated", errors)
    _require("A final approximately one-third stage may use" in table, "stock-specific final-stage policy must be visible", errors)
    _require("Ladder stages: volume @ % / USD / SEK" in table, "table must show percentage, native price, and SEK stage values", errors)
    for marker in historical["stage_price_markers"]:
        _require(marker in table, "configured stage price missing from table", errors)
    _require("20%" not in table, "historical 20% template must not render in current table", errors)
    return errors


def validate_daily_coverage(table: str) -> list[str]:
    """Validate the recurring candidate-coverage ledger render."""

    errors: list[str] = []
    account_rows = [
        line for line in table.splitlines()
        if line.startswith(render_scope_text("| __PRIMARY_LABEL__ | ")) or line.startswith(render_scope_text("| __SECONDARY_LABEL__ | "))
    ]
    primary_rows = [line for line in account_rows if line.startswith(render_scope_text("| __PRIMARY_LABEL__ | "))]
    secondary_rows = [line for line in account_rows if line.startswith(render_scope_text("| __SECONDARY_LABEL__ | "))]
    expected = governance_expectation("daily_coverage")
    _require(len(account_rows) == expected["candidate_rows"], f"daily coverage candidate count differs from trusted history: {len(account_rows)}", errors)
    _require(len(primary_rows) == expected["primary_rows"], "daily coverage primary row count differs from trusted history", errors)
    _require(len(secondary_rows) == expected["secondary_rows"], "daily coverage secondary row count differs from trusted history", errors)
    _require("## Coverage contract" in table, "daily coverage contract section missing", errors)
    _require("## Dormant stock-specific ladder designs currently visible" in table, "daily staged-ladder section missing", errors)
    _require("## Daily candidate coverage" in table, "daily candidate section missing", errors)
    _require("## Daily procedure" in table, "daily procedure section missing", errors)
    _require("LADDER_DORMANT" in table, "dormant ladder state missing", errors)
    _require("LEDGER_ONLY" in table, "ledger-only state missing", errors)
    _require("LADDER_GAP" in table, "ladder-gap state missing", errors)
    _require("REPAIR_REQUIRED" in table, "repair-required state missing", errors)
    _require("NAMED_EXCEPTION" in table, "named-exception state missing", errors)
    for group in governance_expectation("legacy_buyback")["daily_table_markers"]:
        _require(all(marker in table for marker in group), "configured historical coverage marker missing", errors)
    _require("ordinary broker BUY row" in table and "not proof that a buyback ladder exists" in table, "broker-row separation rule missing", errors)
    _require("20%" not in table, "historical 20% template must not render in daily table", errors)
    _require("Current control state: live authorization off" in table, "daily live-control footer missing", errors)
    return errors


def validate_candidate_rows(rows: list[dict[str, Any]]) -> list[str]:
    """Require daily coverage and explicit promotion/rejection evidence."""

    errors: list[str] = []
    valid_states = {"LADDER_DORMANT", "LEDGER_ONLY", "LADDER_GAP", "REPAIR_REQUIRED", "NAMED_EXCEPTION"}
    for row in rows:
        key = (row.get("account_id"), row.get("ticker"))
        account_id = str(row.get("account_id", ""))
        expected_tenant = {render_scope_text("__PRIMARY_ACCOUNT__"): render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__"): render_scope_text("__SECONDARY_TENANT__")}.get(account_id)
        _require(expected_tenant is not None, f"candidate account scope is invalid for {key}", errors)
        _require(row.get("tenant_session_id") == expected_tenant, f"candidate tenant scope mismatch for {key}", errors)
        _require(bool(str(row.get("instrument", "")).strip()), f"candidate instrument missing for {key}", errors)
        _require(bool(str(row.get("ticker", "")).strip()), f"candidate ticker missing for {key}", errors)
        _require(bool(str(row.get("orderbook_id", "")).strip()), f"candidate orderbook missing for {key}", errors)
        _require(isinstance(row.get("holding"), (int, float)) and row.get("holding", 0) >= 1, f"candidate holding invalid for {key}", errors)
        _require(isinstance(row.get("value_sek"), (int, float)) and row.get("value_sek", -1) >= 0, f"candidate value invalid for {key}", errors)
        _require(row.get("coverage_state") in valid_states, f"candidate coverage state invalid for {key}", errors)
        _require(bool(str(row.get("next_daily_evidence", "")).strip()), f"candidate next evidence missing for {key}", errors)
        promotion = str(row.get("promotion_evidence", "")).strip()
        rejection = str(row.get("rejection_evidence", "")).strip()
        _require(bool(promotion), f"candidate promotion evidence missing for {key}", errors)
        _require(bool(rejection), f"candidate rejection evidence missing for {key}", errors)
        promotion_markers = ("event", "catalyst", "higher low", "reclaim", "support", "range", "approval", "friction")
        rejection_markers = ("reject", "failed", "thesis", "friction", "capacity", "risk", "spread", "approval", "support", "reclaim")
        _require(any(marker in promotion.lower() for marker in promotion_markers), f"candidate promotion evidence is generic for {key}", errors)
        _require(any(marker in rejection.lower() for marker in rejection_markers), f"candidate rejection evidence is generic for {key}", errors)
    return errors


def validate_daily_coverage_json(table: str) -> list[str]:
    errors: list[str] = []
    if not DAILY_COVERAGE_JSON_PATH.exists():
        return [f"daily coverage JSON missing: {DAILY_COVERAGE_JSON_PATH}"]
    payload = json.loads(DAILY_COVERAGE_JSON_PATH.read_text(encoding="utf-8"))
    rows = payload.get("rows", [])
    table_rows = [
        line for line in table.splitlines()
        if line.startswith(render_scope_text("| __PRIMARY_LABEL__ | ")) or line.startswith(render_scope_text("| __SECONDARY_LABEL__ | "))
    ]
    _require(payload.get("artifact") == "PORTFOLIO_BUYBACK_DAILY_COVERAGE", "daily coverage JSON artifact id missing", errors)
    freshness = payload.get("freshness", {})
    current_live = freshness.get("live_refresh_verified") is True
    if current_live:
        _require(freshness.get("status") in {"CURRENT_LIVE_REFRESH", "LIVE_REFRESH_VERIFIED"}, "daily coverage live freshness must be explicit", errors)
        _require(freshness.get("live_state_current") is True, "daily coverage live state must be current", errors)
        _require(freshness.get("requires_new_scoped_live_refresh_before_action") is False, "daily coverage live refresh gate must be cleared", errors)
        _require("Fresh exact live snapshot:" in table, "daily table must label the exact live snapshot", errors)
    else:
        _require(freshness.get("status") == "STAMPED_REVIEW_SNAPSHOT", "daily coverage freshness must be explicitly stamped", errors)
        _require(freshness.get("live_state_current") is False, "daily coverage must not claim current live state", errors)
        _require(freshness.get("requires_new_scoped_live_refresh_before_action") is True, "fresh scoped refresh gate is missing", errors)
        _require("Stamped source snapshot:" in table, "daily table must label stamped evidence", errors)
    _require(payload.get("authority", {}).get("trade_authority") is False, "daily coverage JSON trade authority must be false", errors)
    _require(payload.get("authority", {}).get("broker_mutation") is False, "daily coverage JSON broker mutation must be false", errors)
    expected = governance_expectation("daily_coverage")
    _require(len(rows) == len(table_rows) == expected["candidate_rows"], "daily coverage JSON/table row count mismatch", errors)
    _require(payload.get("candidate_universe", {}).get("count") == expected["candidate_rows"], "daily coverage JSON candidate count mismatch", errors)
    _require(payload.get("candidate_universe", {}).get("account_rows") == {render_scope_text("__PRIMARY_TENANT_____PRIMARY_ACCOUNT__"): expected["primary_rows"], render_scope_text("__SECONDARY_TENANT_____SECONDARY_ACCOUNT__"): expected["secondary_rows"]}, "daily coverage JSON account counts mismatch", errors)
    for field in ("one_share_rows", "low_sek_rows", "without_active_buy_rows"):
        _require(payload.get("candidate_universe", {}).get(field) == expected[field], f"daily coverage JSON {field} mismatch", errors)
    required_states = {"LADDER_DORMANT", "LEDGER_ONLY", "LADDER_GAP", "REPAIR_REQUIRED", "NAMED_EXCEPTION"}
    _require(required_states.issubset(set(payload.get("coverage_states", {}))), "daily coverage JSON state coverage incomplete", errors)
    _require(all({"account_id", "tenant_session_id", "ticker", "instrument", "orderbook_id", "holding", "value_sek", "existing_buy", "coverage_state", "next_daily_evidence", "promotion_evidence", "rejection_evidence"}.issubset(row) for row in rows), "daily coverage JSON row fields incomplete", errors)
    errors.extend(validate_candidate_rows(rows))
    _require(payload.get("live_controls", {}).get("live_authorization") == {render_scope_text("__PRIMARY_TENANT__"): False, render_scope_text("__SECONDARY_TENANT__"): False}, "daily coverage JSON authorization must be off", errors)
    return errors


def validate_candidate_live_overlay() -> list[str]:
    """Validate the latest live value overlay without promoting any row."""

    errors: list[str] = []
    if not CANDIDATE_OVERLAY_PATH.exists():
        return [f"candidate live overlay missing: {CANDIDATE_OVERLAY_PATH}"]
    payload = json.loads(CANDIDATE_OVERLAY_PATH.read_text(encoding="utf-8"))
    rows = payload.get("rows", [])
    _require(payload.get("artifact") == "PORTFOLIO_BUYBACK_CANDIDATE_LIVE_OVERLAY", "candidate overlay artifact id missing", errors)
    _require(payload.get("authority", {}).get("trade_authority") is False, "candidate overlay trade authority must be false", errors)
    _require(payload.get("authority", {}).get("broker_mutation") is False, "candidate overlay broker mutation must be false", errors)
    _require(payload.get("authority", {}).get("paper_mutation") is False, "candidate overlay paper mutation must be false", errors)
    expected = governance_expectation("daily_coverage")
    _require(payload.get("row_count") == expected["candidate_rows"], "candidate overlay row count differs from trusted history", errors)
    _require(len(rows) == expected["candidate_rows"], "candidate overlay row length differs from trusted history", errors)
    _require(
        {row.get("account_id") for row in rows} == {render_scope_text("__PRIMARY_ACCOUNT__"), render_scope_text("__SECONDARY_ACCOUNT__")},
        "candidate overlay account scope mismatch",
        errors,
    )
    _require(sum(row.get("account_id") == render_scope_text("__PRIMARY_ACCOUNT__") for row in rows) == expected["primary_rows"], "candidate overlay primary row count mismatch", errors)
    _require(sum(row.get("account_id") == render_scope_text("__SECONDARY_ACCOUNT__") for row in rows) == expected["secondary_rows"], "candidate overlay secondary row count mismatch", errors)
    keys = [(row.get("account_id"), str(row.get("orderbook_id"))) for row in rows]
    _require(len(set(keys)) == expected["candidate_rows"], "candidate overlay contains duplicate account/orderbook rows", errors)
    valid_states = {"LADDER_DORMANT", "LEDGER_ONLY", "LADDER_GAP", "REPAIR_REQUIRED", "NAMED_EXCEPTION"}
    _require(all(row.get("state") in valid_states for row in rows), "candidate overlay contains an unknown coverage state", errors)
    _require(all(isinstance(row.get("holding"), (int, float)) and row.get("holding") >= 1 for row in rows), "candidate overlay holding values are invalid", errors)
    _require(all(isinstance(row.get("value_sek"), (int, float)) and row.get("value_sek") >= 0 for row in rows), "candidate overlay SEK values are invalid", errors)
    if DAILY_COVERAGE_JSON_PATH.exists():
        source = json.loads(DAILY_COVERAGE_JSON_PATH.read_text(encoding="utf-8"))
        source_keys = {(row.get("account_id"), str(row.get("orderbook_id"))) for row in source.get("rows", [])}
        _require(set(keys) == source_keys, "candidate overlay identity does not match daily coverage source", errors)
        _require(
            payload.get("coverage_state_counts") == source.get("coverage_states"),
            "candidate overlay coverage counts do not match daily coverage source",
            errors,
        )
    else:
        errors.append(f"daily coverage JSON missing for candidate overlay parity: {DAILY_COVERAGE_JSON_PATH}")
    return errors


def require_current_release(root: Path, release_id: str) -> None:
    """Check identity/liveness without ever selecting data from a new target."""
    releases = root / "releases"
    directory = releases / release_id
    receipt = directory / "publication.json"
    pointer = root / "current"
    if (
        not _is_sha256(release_id)
        or not pointer.is_symlink()
        or pointer.readlink() != Path("releases") / release_id
        or releases.is_symlink()
        or directory.is_symlink()
        or receipt.is_symlink()
        or not receipt.is_file()
    ):
        raise ValueError("five-role current pointer changed after readback or release is missing")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=PLAN_PATH)
    parser.add_argument("--table", type=Path, default=TABLE_PATH)
    parser.add_argument("--full-history-canonical", type=Path)
    parser.add_argument("--full-dynamic-mirror", type=Path)
    parser.add_argument("--official-close", type=Path)
    parser.add_argument("--raw-boundary", type=Path)
    parser.add_argument(
        "--publication-root",
        type=Path,
        help="Read and validate one schema-2 five-role release through its pinned current pointer.",
    )
    parser.add_argument(
        "--expected-current-release-id",
        help="Require the pinned five-role current pointer to resolve to this release ID.",
    )
    parser.add_argument(
        "--publication-result",
        type=Path,
        help="Optional publisher result JSON used to verify CAS/readback parity.",
    )
    args = parser.parse_args()
    plan_path = args.plan if args.plan.is_absolute() else ROOT / args.plan
    table_path = args.table if args.table.is_absolute() else ROOT / args.table
    if not plan_path.exists() or not table_path.exists():
        missing = [str(path) for path in (plan_path, table_path) if not path.exists()]
        print("[buyback] missing: " + ", ".join(missing))
        return 2
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    table = table_path.read_text(encoding="utf-8")
    errors = validate_live_refresh(plan, table) if "LIVE_REFRESH" in plan_path.name else validate(plan, table)
    pinned_publication: dict[str, Any] | None = None
    if args.publication_root is not None:
        publication_root = (
            args.publication_root
            if args.publication_root.is_absolute()
            else ROOT / args.publication_root
        )
        expected_release_id = args.expected_current_release_id
        if expected_release_id is not None and not _is_sha256(expected_release_id):
            parser.error("--expected-current-release-id must be a published release SHA-256")
        try:
            try:
                from scripts.enrich_r17_economic_classification import (
                    read_pinned_five_role_governance_release,
                )
            except ModuleNotFoundError as exc:
                if exc.name != "scripts":
                    raise
                from enrich_r17_economic_classification import (
                    read_pinned_five_role_governance_release,
                )

            pinned_publication = read_pinned_five_role_governance_release(
                publication_root,
                expected_release_id=expected_release_id,
            )
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"[buyback] FAIL: five-role pinned publication read failed: {exc}")
            return 1
        else:
            errors.extend(
                validate_five_role_governance_publication(
                    pinned_publication,
                    expected_release_id=expected_release_id,
                )
            )
            if args.publication_result is not None:
                result_path = (
                    args.publication_result
                    if args.publication_result.is_absolute()
                    else ROOT / args.publication_result
                )
                try:
                    publication_result = json.loads(
                        result_path.read_text(encoding="utf-8")
                    )
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f"five-role CAS result read failed: {exc}")
                else:
                    if not isinstance(publication_result, dict):
                        errors.append("five-role CAS result must be a JSON object")
                    else:
                        errors.extend(
                            validate_five_role_cas_readback(
                                publication_result,
                                pinned_publication,
                            )
                        )
    elif args.expected_current_release_id is not None or args.publication_result is not None:
        errors.append(
            "five-role expected release/CAS result requires --publication-root"
        )
    governed_dormant_ladders = 0
    full_dynamic_rows = 0
    broker_sell_protection_summary = (
        "NOT_ASSESSED (active SELL rows and zero-SELL H>1 positions unknown)"
    )
    default_table = (
        table_path == TABLE_PATH
        or table_path.name == "PORTFOLIO_BUYBACK_LADDER_TABLE_20260806.md"
    )
    if default_table and pinned_publication is not None:
        daily_path = DAILY_COVERAGE_PATH
        if not daily_path.exists():
            errors.append(f"daily coverage table missing: {daily_path}")
        else:
            daily_table = daily_path.read_text(encoding="utf-8")
            errors.extend(validate_daily_coverage(daily_table))
            errors.extend(validate_daily_coverage_json(daily_table))
            errors.extend(validate_candidate_live_overlay())
        full_dynamic_rows = len(pinned_publication["mirror"].get("rows", []))
        broker_sell_protection_summary = describe_dynamic_broker_sell_protection(
            pinned_publication["dynamic"]
        )
    if default_table and pinned_publication is None:
        daily_path = DAILY_COVERAGE_PATH
        if not daily_path.exists():
            errors.append(f"daily coverage table missing: {daily_path}")
        else:
            daily_table = daily_path.read_text(encoding="utf-8")
            errors.extend(validate_daily_coverage(daily_table))
            errors.extend(validate_daily_coverage_json(daily_table))
            errors.extend(validate_candidate_live_overlay())
        dynamic_path = latest_dynamic_coverage_path()
        if dynamic_path is None:
            errors.append(f"dynamic live coverage missing for glob: {DYNAMIC_LIVE_GLOB}")
        else:
            dynamic_payload = json.loads(dynamic_path.read_text(encoding="utf-8"))
            broker_sell_protection_summary = (
                describe_dynamic_broker_sell_protection(dynamic_payload)
            )
            remediation_path = latest_sold_marker_remediation_path()
            if remediation_path is None:
                errors.append(f"sold-marker remediation missing for glob: {SOLD_MARKER_REMEDIATION_GLOB}")
            else:
                remediation_payload = json.loads(remediation_path.read_text(encoding="utf-8"))
                governed_dormant_ladders = governed_dormant_ladder_count(
                    dynamic_payload,
                    remediation_payload,
                )
                errors.extend(
                    validate_dynamic_against_sold_marker_recovery(
                        dynamic_payload,
                        remediation_payload,
                    )
                )
                open_path_path = latest_r17_open_path_evidence_path()
                if open_path_path is None:
                    errors.append(
                        f"R17 open-sale path evidence missing for glob: {R17_OPEN_PATH_EVIDENCE_GLOB}"
                    )
                else:
                    open_path_payload = json.loads(open_path_path.read_text(encoding="utf-8"))
                    errors.extend(
                        validate_r17_path_links(
                            dynamic_payload,
                            remediation_payload,
                            open_path_payload,
                        )
                    )
                full_path_path = latest_sold_marker_full_path_path()
                if full_path_path is None:
                    errors.append(
                        f"sold-marker full-path source missing for glob: {SOLD_MARKER_FULL_PATH_GLOB}"
                    )
                else:
                    full_path_payload = json.loads(full_path_path.read_text(encoding="utf-8"))
                    errors.extend(
                        validate_sold_marker_universe_against_full_path(
                            remediation_payload,
                            full_path_payload,
                        )
                    )
                worklist_path = latest_r17_migration_worklist_path()
                if worklist_path is None:
                    errors.append(
                        f"R17 migration worklist missing for glob: {R17_MIGRATION_WORKLIST_GLOB}"
                    )
                else:
                    worklist_payload = json.loads(worklist_path.read_text(encoding="utf-8"))
                    errors.extend(
                        validate_sold_marker_remediation_against_worklist(
                            remediation_payload,
                            worklist_payload,
                        )
                    )
        full_history_path = args.full_history_canonical or latest_full_history_canonical_path()
        full_dynamic_path = args.full_dynamic_mirror
        if (
            full_dynamic_path is None
            and full_history_path is not None
            and full_history_path.exists()
        ):
            selected_canonical_payload = json.loads(
                full_history_path.read_text(encoding="utf-8")
            )
            full_dynamic_path = latest_full_dynamic_governance_mirror_path(
                _canonical_json_sha256(selected_canonical_payload)
            )
        official_close_path = args.official_close or latest_official_close_reachability_path()
        raw_boundary_path = args.raw_boundary or latest_current_raw_boundary_path()
        required_full_paths = {
            "full-history canonical": full_history_path,
            "full dynamic governance mirror": full_dynamic_path,
            "official-close reachability": official_close_path,
            "current raw boundary": raw_boundary_path,
        }
        for label, path in required_full_paths.items():
            if path is None or not path.exists():
                errors.append(f"{label} artifact is missing")
        if all(path is not None and path.exists() for path in required_full_paths.values()):
            assert full_history_path is not None
            assert full_dynamic_path is not None
            assert official_close_path is not None
            assert raw_boundary_path is not None
            full_history_payload = json.loads(
                full_history_path.read_text(encoding="utf-8")
            )
            full_dynamic_payload = json.loads(
                full_dynamic_path.read_text(encoding="utf-8")
            )
            official_close_payload = json.loads(
                official_close_path.read_text(encoding="utf-8")
            )
            raw_boundary_payload = json.loads(
                raw_boundary_path.read_text(encoding="utf-8")
            )
            errors.extend(
                validate_full_history_canonical(
                    full_history_payload,
                    raw_boundary_payload,
                )
            )
            errors.extend(
                validate_full_dynamic_governance_mirror(
                    full_dynamic_payload,
                    full_history_payload,
                    official_close_payload,
                )
            )
            full_dynamic_rows = len(full_dynamic_payload.get("rows", []))
    if pinned_publication is not None:
        try:
            require_current_release(publication_root, pinned_publication["release_id"])
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
    if errors:
        for error in errors:
            print(f"[buyback] FAIL: {error}")
        return 1
    ladders = plan.get("validated_ladders", plan.get("render_contract", {}).get("validated_ladders", []))
    dynamic_rows = 0
    remediation_rows = 0
    if pinned_publication is not None:
        dynamic_rows = len(pinned_publication["dynamic"].get("rows", []))
        remediation_rows = len(pinned_publication["remediation"].get("rows", []))
    else:
        dynamic_path = latest_dynamic_coverage_path()
        if dynamic_path is not None:
            dynamic_rows = len(json.loads(dynamic_path.read_text(encoding="utf-8")).get("rows", []))
        remediation_path = latest_sold_marker_remediation_path()
        if remediation_path is not None:
            remediation_rows = len(json.loads(remediation_path.read_text(encoding="utf-8")).get("rows", []))
    print(
        f"[buyback] PASS: {len(ladders)} executable broker ladders; "
        f"{governed_dormant_ladders} governed dormant review ladders; "
        f"{dynamic_rows} dynamic live rows; {remediation_rows} sold-marker remediation rows; "
        f"{full_dynamic_rows} full-history dynamic rows; broker SELL protection: "
        f"{broker_sell_protection_summary}; registry classification remains separate"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
