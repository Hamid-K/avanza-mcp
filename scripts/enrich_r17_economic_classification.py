#!/usr/bin/env python3
"""Attach current economic exposure decisions to an R17 buyback artifact.

The full-history replay answers which sale lots remain unmatched. This script
answers a different question: whether the current account-position is an
intentional hold, a named/non-stop exception, or still requires repair. It is
strictly local and never accesses or mutates broker state.
"""

from __future__ import annotations

import argparse
import base64
import copy
import fcntl
import hashlib
import json
import os
import shutil
import tempfile
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from scripts.governance_scope import governance_expectation, pin_governance_scope, render_scope_text
except ModuleNotFoundError:  # Direct script execution resolves sibling modules.
    from governance_scope import governance_expectation, pin_governance_scope, render_scope_text

pin_governance_scope()


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY = ROOT / ".avanza_position_strategy.json"
HOLD_PROTECTION_CLASSES = {"CORE_HOLD_EXCEPTION", "MARKER_EXCEPTION"}
FULL_EXIT_PROTECTION_CLASSES = {"FULL_EXIT_REVIEW", "NON_STOP_ELIGIBLE_FULL_EXIT"}
REGISTRY_PROTECTION_CLASSES = {
    "CALIBRATED_STOP_PROFIT_LADDER",
    "CORE_HOLD_EXCEPTION",
    "MARKER_EXCEPTION",
    "NAMED_EXCEPTION",
    "NON_STOP_ELIGIBLE",
    "REPAIR_REQUIRED",
}
NAMED_PATH_STATE = "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"
MISSED_PATH_STATE = "MISSED_PATH_REPAIR_REQUIRED"
OPEN_PATH_STATE = "LADDER_GAP_PERCENTAGE_NOT_SET"
TERMINAL_DECISION_ARTIFACT = "PORTFOLIO_R17_TERMINAL_DECISIONS"
TERMINAL_DECISION_MAX_VALIDITY = timedelta(days=14)
SMALL_HOLD_MAX_REGULAR_SESSIONS = 5
SMALL_HOLD_CALENDAR_BASIS = "CONSERVATIVE_WEEKDAY_CEILING"
STOCKHOLM = ZoneInfo("Europe/Stockholm")
PATH_CONTEXT_FIELD = "instrument_specific_path_context"
PATH_RECONCILIATION_MARKER = " Complete authenticated path evidence records a maximum "
POSTED_SALE_DELTA_ARTIFACT = "PORTFOLIO_POSTED_SALE_DELTA_MANIFEST"
POSTED_SALE_DELTA_SCHEMA_VERSIONS = {1, 2}
POSTED_SALE_RECEIPT_MAX_AGE = timedelta(hours=1)
POSTED_SALE_MANIFEST_MAX_AGE = timedelta(hours=1)
POSTED_SALE_TERMINAL_MAX_VALIDITY = timedelta(days=14)
POSTED_SALE_TERMINAL_OUTCOMES = {
    "NO_REENTRY",
    "RISK_OFF",
    "THESIS_BROKEN",
    "CORPORATE_ACTION_CLOSED",
}
POSTED_SALE_RECOVERY_ARRAYS = (
    "immutable_sale_lots",
    "buy_sources",
    "qualifying_fill_allocations",
    "active_recovery_sources",
    "active_recovery_allocations",
)
POSTED_SALE_RECEIPT_ROLES = {
    "NATIVE_POSTED_SALE",
    "NATIVE_ACTIVE_PARENT_BEFORE",
    "NATIVE_ACTIVE_PARENT_AFTER",
    "NATIVE_FILL",
    "TERMINAL_CLOSURE_DECISION",
}
POSTED_SALE_TRUST_BOUNDARY = {
    "authority_boundary": "LOCAL_AUTHENTICATED_AVANZA_MCP_CAPTURE_PRODUCER",
    "broker_cryptographic_attestation": "UNAVAILABLE",
    "signed_broker_provenance": False,
}
POSTED_SALE_SOURCE_ORIGINS = {
    "NATIVE_POSTED_SALE": (
        "AVANZA_MCP_TRANSACTIONS_SNAPSHOT",
        "avanza_mcp",
        "avanza_transactions",
    ),
    "NATIVE_ACTIVE_PARENT_BEFORE": (
        "AVANZA_MCP_ORDER_STATE_SNAPSHOT",
        "avanza_mcp",
        "avanza_orders",
    ),
    "NATIVE_ACTIVE_PARENT_AFTER": (
        "AVANZA_MCP_ORDER_STATE_SNAPSHOT",
        "avanza_mcp",
        "avanza_orders",
    ),
    "NATIVE_FILL": (
        "AVANZA_MCP_FILLS_SNAPSHOT",
        "avanza_mcp",
        "avanza_fills",
    ),
    "TERMINAL_CLOSURE_DECISION": (
        "PORTFOLIO_TERMINAL_CLOSURE_VALIDATION",
        "portfolio_governance",
        "terminal_closure_validator",
    ),
}

FIVE_ROLE_PUBLICATION_ARTIFACT = "FULL_GOVERNANCE_ATOMIC_PUBLICATION"
FIVE_ROLE_NORMALIZED_GRAPH_ARTIFACT = "PORTFOLIO_GOVERNANCE_NORMALIZED_GRAPH"
FIVE_ROLE_SPECS: dict[str, tuple[str, int, str]] = {
    "canonical": ("PORTFOLIO_FULL_HISTORY_CANONICAL", 3, "canonical.json"),
    "remediation": (
        "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
        6,
        "remediation.json",
    ),
    "dynamic": ("PORTFOLIO_BUYBACK_LIVE_COVERAGE", 10, "dynamic.json"),
    "path": ("PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE", 2, "path.json"),
    "mirror": ("PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR", 3, "mirror.json"),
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
FIVE_ROLE_LIFECYCLE_ORDER = (
    "withdraw expired terminal current credit while retaining immutable history",
    "de-credit absent active recovery sources",
    "append durable sales and qualifying fills",
    "allocate every qualifying source exactly once",
    "add current active reservations with zero fill and economic-restoration credit",
    "quarantine provisional or unbound rows",
)
INDEPENDENT_TARGET_BUILD_CLASSIFICATION = "INDEPENDENT_TARGET_BUILD_ACTIVE_BUY"
FIVE_ROLE_REQUIRED_NATIVE_SCOPES = (
    (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")),
    (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")),
)
FIVE_ROLE_REQUIRED_NATIVE_SOURCE_COUNT = 13
FIVE_ROLE_NATIVE_MAX_AGE = timedelta(hours=1)
FIVE_ROLE_REQUIRED_NATIVE_SEMANTIC_ROLES = (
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
FIVE_ROLE_FAIL_CLOSED_PATH_STATES = {
    "PATH_EVIDENCE_INCOMPLETE",
    "REPAIR_REQUIRED_MISSED_PATH",
}
FIVE_ROLE_PROJECTION_FIELDS = {
    "canonical": (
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
    ),
    "remediation": (
        "effective_lineages",
        "immutable_sale_lots",
        "active_recovery_sources",
        "independent_target_build_sources",
        "active_recovery_allocations",
        "current_terminal_closures",
        "terminal_withdrawal_events",
        "immutable_terminal_withdrawal_history",
    ),
    "dynamic": (
        "effective_lineages",
        "immutable_sale_lots",
        "active_recovery_sources",
        "independent_target_build_sources",
        "active_recovery_allocations",
        "current_terminal_closures",
        "terminal_withdrawal_events",
        "immutable_terminal_withdrawal_history",
    ),
    "path": (
        "effective_lineages",
        "immutable_sale_lots",
        "active_recovery_sources",
        "independent_target_build_sources",
        "active_recovery_allocations",
        "current_terminal_closures",
    ),
    "mirror": (
        "effective_lineages",
        "immutable_sale_lots",
        "active_recovery_sources",
        "independent_target_build_sources",
        "active_recovery_allocations",
        "current_terminal_closures",
        "terminal_withdrawal_events",
        "immutable_terminal_withdrawal_history",
    ),
}


def _canonical_json_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8") + b"\n"
    return hashlib.sha256(encoded).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _exact_decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"invalid exact quantity: {value!r}") from exc


def _exact_text(value: Any) -> str:
    decimal = _exact_decimal(value)
    text = format(decimal, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _relative_source(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path.resolve())


def _source_rows(
    source_paths: dict[str, Path] | None,
    source_sha256: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for role, path in (source_paths or {}).items():
        rows.append(
            {
                "path": _relative_source(path),
                "sha256": (
                    source_sha256[role]
                    if source_sha256 is not None and role in source_sha256
                    else _file_sha256(path)
                ),
                "role": role,
            }
        )
    return rows


def _load_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def _load_json_bytes_once(path: Path) -> tuple[dict[str, Any], str]:
    """Hash and parse the same immutable byte read."""

    payload, digest, _ = _load_json_bytes_once_raw(path)
    return payload, digest


def _load_json_bytes_once_raw(path: Path) -> tuple[dict[str, Any], str, bytes]:
    """Return parsed JSON, hash, and the exact single byte read."""

    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload, digest, raw


def _load_receipt_source_artifacts(
    manifest: dict[str, Any], manifest_path: Path
) -> dict[str, dict[str, Any]]:
    """Bind receipt payloads to independently loaded native source rows."""

    if manifest.get("trust_boundary") != POSTED_SALE_TRUST_BOUNDARY:
        raise ValueError("posted sale delta trust boundary is invalid")
    manifest_runtime_id = str(manifest.get("capture_runtime_id") or "")
    if not manifest_runtime_id:
        raise ValueError("posted sale delta capture runtime is missing")
    cache: dict[Path, tuple[dict[str, Any], str, bytes]] = {}
    verified: dict[str, dict[str, Any]] = {}
    for receipt in manifest.get("source_receipts", []):
        if not isinstance(receipt, dict):
            continue
        receipt_id = str(receipt.get("receipt_id") or "")
        source_text = str(receipt.get("source_path") or "")
        if not receipt_id or not source_text:
            raise ValueError("source receipt artifact path is missing")
        candidate = Path(source_text)
        source_path = (
            candidate if candidate.is_absolute() else manifest_path.parent / candidate
        ).resolve()
        if source_path not in cache:
            cache[source_path] = _load_json_bytes_once_raw(source_path)
        artifact, file_sha256, source_raw = cache[source_path]
        if file_sha256 != str(receipt.get("source_file_sha256") or ""):
            raise ValueError(f"source receipt file hash mismatch: {receipt_id}")
        role = str(receipt.get("role") or "")
        expected_origin = POSTED_SALE_SOURCE_ORIGINS.get(role)
        origin = artifact.get("snapshot_identity")
        authority = artifact.get("authority")
        payload = receipt.get("payload")
        if (
            expected_origin is None
            or artifact.get("artifact") != expected_origin[0]
            or receipt.get("source_artifact") != expected_origin[0]
            or artifact.get("schema_version") != 1
            or artifact.get("trust_boundary") != POSTED_SALE_TRUST_BOUNDARY
            or not isinstance(authority, dict)
            or any(
                authority.get(field) is not False
                for field in ("trade_authority", "broker_mutation", "paper_mutation")
            )
            or not isinstance(origin, dict)
            or origin.get("provider") != expected_origin[1]
            or origin.get("mcp_tool") != expected_origin[2]
            or origin.get("broker") != "AVANZA"
            or origin.get("capture_authority") != "AUTHENTICATED_READ_ONLY"
            or not str(origin.get("snapshot_id") or "")
            or not str(origin.get("capture_id") or "")
            or origin.get("capture_freshness_contract") != "CURRENT_RUNTIME"
            or not str(origin.get("runtime_instance_id") or "")
            or not isinstance(payload, dict)
            or str(origin.get("tenant_session_id") or "")
            != str(payload.get("tenant_session_id") or "")
            or str(origin.get("account_id") or "")
            != str(payload.get("account_id") or "")
            or origin.get("observed_at") != receipt.get("observed_at")
            or receipt.get("source_snapshot_identity") != origin
            or (
                role
                in {"NATIVE_ACTIVE_PARENT_BEFORE", "NATIVE_ACTIVE_PARENT_AFTER"}
                and origin.get("runtime_instance_id") != manifest_runtime_id
            )
        ):
            raise ValueError(f"source receipt origin is not allowlisted: {receipt_id}")
        rows = artifact.get("rows")
        identity = receipt.get("source_row_identity")
        if not isinstance(rows, list) or not isinstance(identity, dict) or not identity:
            raise ValueError(f"source receipt row identity is invalid: {receipt_id}")
        matches = [
            row
            for row in rows
            if isinstance(row, dict)
            and all(str(row.get(field) or "") == str(value) for field, value in identity.items())
        ]
        if len(matches) != 1:
            raise ValueError(f"source receipt row identity is not unique: {receipt_id}")
        row_sha256 = _posted_delta_json_sha256(matches[0])
        if (
            row_sha256 != str(receipt.get("source_row_sha256") or "")
            or matches[0].get("receipt_id") != receipt_id
            or matches[0].get("role") != receipt.get("role")
            or matches[0].get("source_artifact") != receipt.get("source_artifact")
            or matches[0].get("generated_at") != receipt.get("generated_at")
            or matches[0].get("observed_at") != receipt.get("observed_at")
            or matches[0].get("payload") != receipt.get("payload")
            or _posted_delta_json_sha256(matches[0].get("payload"))
            != str(receipt.get("sha256") or "")
        ):
            raise ValueError(f"source receipt native row mismatch: {receipt_id}")
        verified[receipt_id] = {
            "source_path": source_text,
            "resolved_source_path": str(source_path),
            "source_file_sha256": file_sha256,
            "source_row_sha256": row_sha256,
            "immutable_receipt": copy.deepcopy(matches[0]),
            "source_artifact_copy": copy.deepcopy(artifact),
            "source_artifact_bytes_base64": base64.b64encode(source_raw).decode("ascii"),
        }
    return verified


def _registry_position(
    registry: dict[str, Any], account_id: str, orderbook_id: str
) -> dict[str, Any] | None:
    position = (
        registry.get("accounts", {})
        .get(account_id, {})
        .get("positions", {})
        .get(orderbook_id)
    )
    return position if isinstance(position, dict) else None


def _row_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(row.get("tenant_session_id") or ""),
        str(row.get("account_id") or ""),
        str(row.get("orderbook_id") or ""),
    )


def _is_positive_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_nonnegative_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _clear_instrument_specific_path_context(row: dict[str, Any]) -> None:
    """Discard path context whenever the exact residual lot set changes."""

    context = row.get(PATH_CONTEXT_FIELD)
    if isinstance(context, dict) and str(context.get("coverage_reason") or "").strip():
        row["coverage_reason"] = str(context["coverage_reason"]).strip()
    row.pop(PATH_CONTEXT_FIELD, None)
    resolution = row.get("economic_resolution")
    if isinstance(resolution, dict) and PATH_CONTEXT_FIELD in resolution:
        resolution = dict(resolution)
        resolution.pop(PATH_CONTEXT_FIELD, None)
        row["economic_resolution"] = resolution


def _base_path_coverage_reason(value: Any) -> str:
    """Return the stock-specific reason without a prior derived path suffix."""

    reason = str(value or "").strip()
    if PATH_RECONCILIATION_MARKER in reason:
        reason = reason.split(PATH_RECONCILIATION_MARKER, 1)[0].rstrip()
    return reason


def _quantified_ladder_is_valid(row: dict[str, Any]) -> bool:
    """Prove that one current active/dormant ladder covers its exact target."""

    target = row.get("target_rebuild_quantity")
    stages = row.get("stages_percent_below_sold_marker")
    quantities = row.get("stage_quantities")
    quantified = (
        _is_positive_integer(target)
        and isinstance(stages, list)
        and 1 <= len(stages) <= 3
        and all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and float(value) > 0
            for value in stages
        )
        and all(float(left) < float(right) for left, right in zip(stages, stages[1:]))
        and isinstance(quantities, list)
        and len(quantities) == len(stages)
        and all(_is_positive_integer(value) for value in quantities)
        and sum(quantities) == target
    )
    if not quantified:
        return False
    if row.get("buyback_coverage_state") in {"LADDER_ACTIVE", "LADDER_DORMANT"}:
        return True
    return (
        row.get("buyback_coverage_state") == "REPAIR_REQUIRED"
        and _independent_dormant_ladder_decision_is_valid(
            row,
            target=target,
            stages=stages,
            quantities=quantities,
        )
    )


def _independent_dormant_ladder_decision_is_valid(
    row: dict[str, Any],
    *,
    target: Any,
    stages: Any,
    quantities: Any,
) -> bool:
    """Validate future rebuild intent independently from historical path repair."""

    decision = row.get("dormant_ladder_decision")
    lot_ids = decision.get("exact_open_sale_lot_ids") if isinstance(decision, dict) else None
    return (
        isinstance(decision, dict)
        and decision.get("authority") == "LOCAL_REVIEW_ONLY"
        and decision.get("broker_mutation") is False
        and decision.get("trade_authority") is False
        and decision.get("state") == "LADDER_DORMANT"
        and decision.get("economic_state") == "BUILD_REVIEW"
        and str(decision.get("tenant_session_id") or "")
        == str(row.get("tenant_session_id") or "")
        and str(decision.get("account_id") or "") == str(row.get("account_id") or "")
        and str(decision.get("orderbook_id") or "") == str(row.get("orderbook_id") or "")
        and str(decision.get("recovery_cycle_id") or "")
        == str(row.get("recovery_cycle_id") or "")
        and decision.get("target_rebuild_quantity") == target
        and decision.get("stages_percent_below_sold_marker") == stages
        and decision.get("stage_quantities") == quantities
        and isinstance(lot_ids, list)
        and bool(lot_ids)
        and len(lot_ids) == len(set(str(value) for value in lot_ids))
        and all(str(value or "") for value in lot_ids)
        and all(
            bool(str(decision.get(field) or "").strip())
            for field in (
                "decision_id",
                "calibration_evidence",
                "promotion_evidence",
                "rejection_evidence",
                "next_review",
                "expires_at",
            )
        )
    )


def _independent_dormant_ladder_semantics(row: dict[str, Any]) -> tuple[str, str]:
    """Return the canonical build rationale without erasing path-repair state."""

    decision = row.get("dormant_ladder_decision")
    if not isinstance(decision, dict):
        raise ValueError(f"independent dormant ladder decision is missing for {_row_key(row)}")
    instrument = str(row.get("instrument") or decision.get("instrument") or "").strip()
    calibration = str(decision.get("calibration_evidence") or "").strip()
    next_review = str(decision.get("next_review") or "").strip()
    if not instrument or not calibration or not next_review:
        raise ValueError(f"independent dormant ladder semantics are incomplete for {_row_key(row)}")
    return f"{instrument}: {calibration}", next_review


def _remediation_dormant_ladder_is_valid(row: dict[str, Any]) -> bool:
    """Prove that the sale-lot ledger carries a complete dormant review ladder."""

    stages = row.get("recorded_stage_percentages_below_marker")
    quantities = row.get("recorded_stage_quantities")
    remaining = row.get("remaining_open_quantity")
    quantified = (
        _is_positive_integer(remaining)
        and isinstance(stages, list)
        and 1 <= len(stages) <= 3
        and all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and float(value) > 0
            for value in stages
        )
        and all(float(left) < float(right) for left, right in zip(stages, stages[1:]))
        and isinstance(quantities, list)
        and len(quantities) == len(stages)
        and all(_is_positive_integer(value) for value in quantities)
        and sum(quantities) == remaining
    )
    return quantified and (
        row.get("state") == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
        or _independent_dormant_ladder_decision_is_valid(
            row,
            target=remaining,
            stages=stages,
            quantities=quantities,
        )
    )


def _instrument_specific_path_context(
    row: dict[str, Any],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    """Preserve the stock-specific decision that complete-path evidence refines."""

    instrument = str(row.get("instrument") or "").strip()
    context = row.get(PATH_CONTEXT_FIELD)
    context = context if isinstance(context, dict) else {}
    reason = _base_path_coverage_reason(
        context.get("coverage_reason") or row.get("coverage_reason")
    )
    next_gate = str(row.get("exact_next_gate") or "").strip()
    if not instrument or not reason or not next_gate:
        raise ValueError(f"R17 complete-path row lacks stock-specific decision evidence for {_row_key(row)}")
    if instrument.casefold() not in reason.casefold():
        raise ValueError(f"R17 complete-path reason is not instrument-specific for {_row_key(row)}")

    resolution = row.get("economic_resolution")
    resolution = resolution if isinstance(resolution, dict) else {}
    return {
        "instrument": instrument,
        "source": resolution.get("source"),
        "registry_updated_at": resolution.get("registry_updated_at"),
        "coverage_reason": reason,
        "exact_next_gate": next_gate,
        "remaining_open_quantity": evidence.get("remaining_open_quantity"),
        "remaining_open_lot_count": evidence.get("remaining_open_lot_count"),
        "maximum_open_lot_drop_percent": evidence.get("maximum_open_lot_drop_percent"),
        "current_drop_below_weighted_marker_percent": evidence.get(
            "current_drop_below_weighted_marker_percent"
        ),
    }


def _path_reconciled_reason(context: dict[str, Any], *, named: bool) -> str:
    maximum = context.get("maximum_open_lot_drop_percent")
    maximum_text = f"{float(maximum):.2f}%" if isinstance(maximum, (int, float)) else "an authenticated amount"
    suffix = (
        f" Complete authenticated path evidence records a maximum {maximum_text} drop below the "
        "applicable sold markers and an unserved 8% review-alarm crossing. A later rebound does not "
        "erase that crossing."
    )
    if named:
        suffix += " The named-instrument restrictions remain binding."
    return f"{context['coverage_reason']}{suffix}"


def _remediation_summary(
    rows: list[dict[str, Any]],
    existing: dict[str, Any] | None,
) -> dict[str, Any]:
    summary = dict(existing or {})
    repair_rows = [row for row in rows if str(row.get("state") or "").startswith("REPAIR_REQUIRED")]
    percentage_gap_rows = [
        row for row in rows if row.get("state") == "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET"
    ]
    named_path_rows = [
        row for row in rows if row.get("state") == "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"
    ]
    dormant_ladder_rows = [
        row
        for row in rows
        if row.get("state") == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
    ]
    no_reentry_rows = [
        row for row in rows if row.get("state") == "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
    ]
    partial_rows = [
        row for row in rows if str(row.get("state") or "").startswith("PARTIAL_SOLD_SLICE_RECOVERY")
    ]
    open_rows = [row for row in rows if _is_positive_integer(row.get("remaining_open_quantity"))]
    percentage_not_set_rows = [
        row
        for row in open_rows
        if row.get("recorded_stage_percentages_below_marker") in (None, "PERCENTAGE_NOT_SET")
    ]
    path_rows = [row for row in open_rows if isinstance(row.get("full_path_evidence"), dict)]
    crossed_rows = [
        row
        for row in path_rows
        if row["full_path_evidence"].get("crossed_8pct_review_alarm") is True
    ]

    summary.update(
        {
            "repair_required_missed_path_rows": len(repair_rows),
            "sold_cycle_repair_required_rows": len(repair_rows),
            "percentage_not_set_open_rows": len(percentage_not_set_rows),
            "material_path_open_rows": len(percentage_gap_rows),
            "named_exception_path_review_rows": len(named_path_rows),
            "dormant_stock_specific_review_ladder_rows": len(dormant_ladder_rows),
            "explicit_no_reentry_rows": len(no_reentry_rows),
            "partial_sale_attributed_active_rows": len(partial_rows),
            "open_material_rows": len(open_rows),
            "remaining_open_quantity_across_material_rows": sum(
                int(row.get("remaining_open_quantity", 0) or 0) for row in open_rows
            ),
            "full_path_evidence_rows": len(path_rows),
            "rows_crossing_8pct_review_alarm": len(crossed_rows),
            "path_evidence_missing_rows": len(open_rows) - len(path_rows),
        }
    )
    return summary


def _remediation_conclusion(summary: dict[str, Any]) -> str:
    identities = int(summary.get("exact_account_rows_with_prior_same_account_sales", 0) or 0)
    lots = int(summary.get("modeled_sale_lots", 0) or 0)
    filled = int(summary.get("qualifying_filled_quantity_total", 0) or 0)
    remaining = int(summary.get("remaining_open_quantity_across_material_rows", 0) or 0)
    return (
        f"R17 B9/B11 boundary and allocation gaps are cleared for all {identities:,} governed "
        f"prior-sale identities. The ledger preserves {lots:,} raw sale lots, split-normalized "
        f"parity, {filled:,} filled recovery shares and {remaining:,} still-open shares. Open "
        "percentage design and economic position decisions remain fail-closed; no broker or paper "
        "mutation occurred."
    )


def _artifact_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _terminal_decision_rows(
    payload: dict[str, Any],
    *,
    reference_time: str,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Validate a review-only overlay that closes exact residual sale-lot slices."""

    if payload.get("artifact") != TERMINAL_DECISION_ARTIFACT:
        raise ValueError("terminal decision input is not an R17 terminal-decision artifact")
    schema_version = payload.get("schema_version")
    if schema_version not in {1, 2, 3}:
        raise ValueError("R17 terminal-decision schema version must be 1, 2 or 3")
    if payload.get("authority") != "LOCAL_REVIEW_ONLY":
        raise ValueError("R17 terminal decisions must remain LOCAL_REVIEW_ONLY")
    if payload.get("broker_mutation") is not False or payload.get("trade_authority") is not False:
        raise ValueError("R17 terminal decisions must record zero broker/trade authority")
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("R17 terminal decisions must contain rows")

    reference = _artifact_time(reference_time)
    if reference is None:
        raise ValueError("R17 terminal-decision reference time is invalid")
    result: dict[tuple[str, str, str], dict[str, Any]] = {}
    reallocation_ids: set[str] = set()
    active_allocation_ids: set[str] = set()
    closure_ids: set[str] = set()
    renewal_ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("R17 terminal decisions contain a non-object row")
        key = _row_key(row)
        if not all(key) or key in result:
            raise ValueError(f"R17 terminal-decision key is invalid or duplicated: {key}")
        for field in (
            "instrument",
            "recovery_cycle_id",
            "decision_id",
            "decision_basis",
            "thesis_evidence",
            "event_evidence",
            "technical_evidence",
            "path_evidence",
        ):
            if not str(row.get(field) or "").strip():
                raise ValueError(f"R17 terminal-decision {field} is missing for {key}")
        decision_at = _artifact_time(row.get("decision_at"))
        revalidated_at = _artifact_time(row.get("last_revalidated_at"))
        expires_at = _artifact_time(row.get("expires_at"))
        if None in (decision_at, revalidated_at, expires_at):
            raise ValueError(f"R17 terminal-decision timestamps are invalid for {key}")
        assert decision_at is not None and revalidated_at is not None and expires_at is not None
        try:
            if revalidated_at < decision_at or revalidated_at > reference:
                raise ValueError(f"R17 terminal-decision revalidation ordering is invalid for {key}")
            if expires_at <= revalidated_at or expires_at - revalidated_at > TERMINAL_DECISION_MAX_VALIDITY:
                raise ValueError(f"R17 terminal-decision expiry is invalid for {key}")
        except TypeError as exc:
            raise ValueError(f"R17 terminal-decision timezone forms are incompatible for {key}") from exc
        if row.get("newer_evidence_reviewed") is not True or row.get("contradiction_status") != "NONE":
            raise ValueError(f"R17 terminal-decision evidence is not current and contradiction-free for {key}")
        if not _is_nonnegative_integer(row.get("current_holding")):
            raise ValueError(f"R17 terminal-decision current holding is invalid for {key}")
        closures = row.get("sale_lot_closures", [])
        reallocations = row.get("qualifying_fill_reallocations", [])
        active_allocations = row.get("active_recovery_allocations", [])
        renewal = row.get("terminal_decision_renewal")
        for field, value in (
            ("sale_lot_closures", closures),
            ("qualifying_fill_reallocations", reallocations),
            ("active_recovery_allocations", active_allocations),
        ):
            if not isinstance(value, list):
                raise ValueError(f"R17 terminal-decision {field} must be a list for {key}")
        if schema_version == 1 and not closures:
            raise ValueError(f"R17 terminal-decision sale-lot closures are missing for {key}")
        if schema_version in {2, 3} and not (
            closures or reallocations or active_allocations or isinstance(renewal, dict)
        ):
            raise ValueError(f"R19/R31 mixed-lot decision has no governed operation for {key}")
        if renewal is not None:
            if schema_version != 3 or not isinstance(renewal, dict):
                raise ValueError(f"R31 terminal renewal is invalid for {key}")
            if closures or reallocations or active_allocations:
                raise ValueError(f"R31 terminal renewal cannot mix with allocation or closure operations for {key}")
            renewal_id = str(renewal.get("renewal_id") or "")
            prior_decision_id = str(renewal.get("prior_decision_id") or "")
            lot_decision_ids = renewal.get("sale_lot_decision_ids")
            if (
                not renewal_id
                or renewal_id in renewal_ids
                or not prior_decision_id
                or prior_decision_id == str(row.get("decision_id") or "")
                or not _is_positive_integer(renewal.get("closed_quantity"))
                or not isinstance(lot_decision_ids, list)
                or not lot_decision_ids
                or any(not str(value or "") for value in lot_decision_ids)
                or len(lot_decision_ids) != len(set(str(value) for value in lot_decision_ids))
            ):
                raise ValueError(f"R31 terminal renewal identity or quantity is invalid for {key}")
            renewal_ids.add(renewal_id)

        for reallocation in reallocations:
            if not isinstance(reallocation, dict):
                raise ValueError(f"R19 fill reallocations contain a non-object row for {key}")
            reallocation_id = str(reallocation.get("reallocation_id") or "")
            source_lot_id = str(reallocation.get("source_sale_lot_id") or "")
            target_lot_id = str(reallocation.get("target_sale_lot_id") or "")
            if not all(
                str(reallocation.get(field) or "")
                for field in ("buy_transaction_id", "source_allocation_id")
            ):
                raise ValueError(f"R19 fill reallocation source identity is missing for {key}")
            if not reallocation_id or reallocation_id in reallocation_ids:
                raise ValueError(f"R19 fill reallocation id is invalid or duplicated for {key}")
            if not source_lot_id or not target_lot_id or source_lot_id == target_lot_id:
                raise ValueError(f"R19 fill reallocation lot identity is invalid for {key}")
            if not _is_positive_integer(reallocation.get("quantity")):
                raise ValueError(f"R19 fill reallocation quantity is invalid for {key}")
            if schema_version == 3:
                target_allocation_id = str(reallocation.get("target_allocation_id") or "")
                before = reallocation.get("target_quantity_before")
                after = reallocation.get("target_quantity_after")
                if not target_allocation_id or target_allocation_id == str(
                    reallocation.get("source_allocation_id") or ""
                ):
                    raise ValueError(f"R31 target allocation identity is invalid for {key}")
                if not _is_positive_integer(before) or not _is_positive_integer(after):
                    raise ValueError(f"R31 target allocation quantity is invalid for {key}")
                if int(after) - int(before) != int(reallocation.get("quantity") or 0):
                    raise ValueError(f"R31 target allocation delta does not match the reallocation for {key}")
            reallocation_ids.add(reallocation_id)

        active_source_quantities: dict[str, int] = {}
        active_allocated_quantities: Counter[str] = Counter()
        for allocation in active_allocations:
            if not isinstance(allocation, dict):
                raise ValueError(f"R19 active allocations contain a non-object row for {key}")
            allocation_id = str(allocation.get("allocation_id") or "")
            stop_loss_id = str(allocation.get("stop_loss_id") or "")
            lot_id = str(allocation.get("sale_lot_id") or "")
            source_quantity = allocation.get("source_quantity")
            quantity = allocation.get("quantity")
            if not allocation_id or allocation_id in active_allocation_ids:
                raise ValueError(f"R19 active allocation id is invalid or duplicated for {key}")
            if not stop_loss_id or not lot_id:
                raise ValueError(f"R19 active allocation source or lot is missing for {key}")
            if not _is_positive_integer(source_quantity) or not _is_positive_integer(quantity):
                raise ValueError(f"R19 active allocation quantity is invalid for {key}")
            if stop_loss_id in active_source_quantities and active_source_quantities[stop_loss_id] != source_quantity:
                raise ValueError(f"R19 active source quantity changes between allocations for {key}")
            active_source_quantities[stop_loss_id] = int(source_quantity)
            active_allocated_quantities[stop_loss_id] += int(quantity)
            active_allocation_ids.add(allocation_id)
        for stop_loss_id, quantity in active_allocated_quantities.items():
            if quantity != active_source_quantities[stop_loss_id]:
                raise ValueError(f"R19 active stop source is not fully attributed for {key}/{stop_loss_id}")

        lot_ids: list[str] = []
        for closure in closures:
            if not isinstance(closure, dict):
                raise ValueError(f"R17 terminal-decision contains a non-object lot for {key}")
            lot_id = str(closure.get("sale_lot_id") or "")
            if not lot_id or not str(closure.get("sale_transaction_id") or ""):
                raise ValueError(f"R17 terminal-decision lot identity is missing for {key}")
            if not str(closure.get("sale_timestamp") or "") or not _is_positive_integer(
                closure.get("remaining_open_quantity_to_close")
            ):
                raise ValueError(f"R17 terminal-decision lot quantity is invalid for {key}")
            if schema_version in {2, 3}:
                closure_id = str(closure.get("closure_id") or "")
                if not closure_id or closure_id in closure_ids:
                    raise ValueError(f"R19 closure id is invalid or duplicated for {key}")
                closure_ids.add(closure_id)
            lot_ids.append(lot_id)
        if len(lot_ids) != len(set(lot_ids)):
            raise ValueError(f"R17 terminal-decision reuses a sale lot for {key}")
        result[key] = row
    return result


def _recompute_recovery_row(row: dict[str, Any]) -> None:
    """Rebuild exact lot and cycle parity after an R19 reviewed allocation."""

    lots = row.get("sale_lots")
    fill_allocations = row.get("qualifying_fill_allocations")
    active_allocations = row.get("active_recovery_allocations")
    if not isinstance(lots, list) or not isinstance(fill_allocations, list) or not isinstance(
        active_allocations, list
    ):
        raise ValueError(f"R19 recovery structures are missing for {_row_key(row)}")

    fill_by_lot: Counter[str] = Counter()
    active_by_lot: Counter[str] = Counter()
    for allocation in fill_allocations:
        if isinstance(allocation, dict):
            fill_by_lot[str(allocation.get("sale_lot_id") or "")] += int(
                allocation.get("quantity", 0) or 0
            )
    for allocation in active_allocations:
        if isinstance(allocation, dict):
            active_by_lot[str(allocation.get("sale_lot_id") or "")] += int(
                allocation.get("quantity", 0) or 0
            )

    for lot in lots:
        if not isinstance(lot, dict):
            raise ValueError(f"R19 recovery contains a non-object lot for {_row_key(row)}")
        lot_id = str(lot.get("sale_lot_id") or "")
        sold = int(lot.get("sold_quantity", 0) or 0)
        filled = fill_by_lot.get(lot_id, 0)
        active = active_by_lot.get(lot_id, 0)
        closed = int(lot.get("closed_no_reentry_quantity", 0) or 0)
        remaining = sold - filled - active - closed
        if sold <= 0 or min(filled, active, closed, remaining) < 0:
            raise ValueError(f"R19 sale-lot parity is invalid for {_row_key(row)}/{lot_id}")
        lot["qualifying_filled_quantity"] = filled
        lot["active_recovery_quantity"] = active
        lot["remaining_open_quantity"] = remaining
        if remaining == 0 and closed > 0:
            lot["state"] = "TERMINAL_DECISION_CLOSED"
        elif remaining == 0:
            lot["state"] = "RECOVERY_ALLOCATED"
        elif filled or active or closed:
            lot["state"] = "PARTIALLY_RECOVERED_OPEN"
        else:
            lot["state"] = "OPEN_UNRECOVERED"

    row["later_filled_quantity"] = sum(
        int(lot.get("qualifying_filled_quantity", 0) or 0)
        for lot in lots
        if isinstance(lot, dict)
    )
    row["sale_attributed_active_buy_quantity"] = sum(
        int(lot.get("active_recovery_quantity", 0) or 0)
        for lot in lots
        if isinstance(lot, dict)
    )
    row["closed_no_reentry_quantity"] = sum(
        int(lot.get("closed_no_reentry_quantity", 0) or 0)
        for lot in lots
        if isinstance(lot, dict)
    )
    row["remaining_open_quantity"] = sum(
        int(lot.get("remaining_open_quantity", 0) or 0)
        for lot in lots
        if isinstance(lot, dict)
    )
    row["pre_sale_active_buy_quantity"] = sum(
        int(item.get("quantity", 0) or 0)
        for item in row.get("pre_sale_active_buy_inventory", [])
        if isinstance(item, dict)
    )
    row["unattributed_active_buy_quantity"] = sum(
        int(item.get("quantity", 0) or 0)
        for item in row.get("unattributed_active_buy_inventory", [])
        if isinstance(item, dict)
    )


def _r19_decision_already_applied(
    row: dict[str, Any],
    decision: dict[str, Any],
    *,
    key: tuple[str, str, str],
    schema_version: int,
) -> bool:
    """Return True only when every operation from one decision is already exact."""

    mixed = row.get("mixed_lot_resolution")
    decision_id = str(decision.get("decision_id") or "")
    if not isinstance(mixed, dict) or str(mixed.get("decision_id") or "") != decision_id:
        return False

    problems: list[str] = []
    if mixed.get("schema_version") != schema_version or mixed.get("broker_mutation") is not False:
        problems.append("mixed-lot resolution metadata differs")

    fill_allocations = row.get("qualifying_fill_allocations")
    active_allocations = row.get("active_recovery_allocations")
    events = row.get("qualifying_fill_reallocation_events", [])
    lots = row.get("sale_lots")
    if not all(isinstance(value, list) for value in (fill_allocations, active_allocations, events, lots)):
        problems.append("governed recovery structures are missing")
    else:
        assert isinstance(fill_allocations, list)
        assert isinstance(active_allocations, list)
        assert isinstance(events, list)
        assert isinstance(lots, list)
        lot_by_id = {
            str(lot.get("sale_lot_id") or ""): lot
            for lot in lots
            if isinstance(lot, dict)
        }

        for operation in decision.get("qualifying_fill_reallocations", []):
            operation_id = str(operation.get("reallocation_id") or "")
            matches = [
                event
                for event in events
                if isinstance(event, dict)
                and str(event.get("reallocation_id") or "") == operation_id
            ]
            if len(matches) != 1 or any(
                matches[0].get(field) != operation.get(field)
                for field in operation
            ):
                problems.append(f"reallocation {operation_id} differs")
                continue
            target_allocation_id = (
                str(operation.get("target_allocation_id") or "")
                if schema_version == 3
                else operation_id
            )
            target_quantity = (
                operation.get("target_quantity_after")
                if schema_version == 3
                else operation.get("quantity")
            )
            targets = [
                allocation
                for allocation in fill_allocations
                if isinstance(allocation, dict)
                and str(allocation.get("allocation_id") or "") == target_allocation_id
                and str(allocation.get("buy_transaction_id") or "")
                == str(operation.get("buy_transaction_id") or "")
                and str(allocation.get("sale_lot_id") or "")
                == str(operation.get("target_sale_lot_id") or "")
                and allocation.get("quantity") == target_quantity
            ]
            if len(targets) != 1:
                problems.append(f"reallocation target {target_allocation_id} differs")

        for operation in decision.get("active_recovery_allocations", []):
            allocation_id = str(operation.get("allocation_id") or "")
            matches = [
                allocation
                for allocation in active_allocations
                if isinstance(allocation, dict)
                and str(allocation.get("allocation_id") or "") == allocation_id
                and allocation.get("decision_id") == decision.get("decision_id")
                and all(allocation.get(field) == operation.get(field) for field in operation)
            ]
            if len(matches) != 1:
                problems.append(f"active allocation {allocation_id} differs")

        for operation in decision.get("sale_lot_closures", []):
            lot_id = str(operation.get("sale_lot_id") or "")
            lot = lot_by_id.get(lot_id)
            closure_id = str(operation.get("closure_id") or "")
            closures = lot.get("terminal_closure_decisions", []) if isinstance(lot, dict) else []
            matches = [
                closure
                for closure in closures
                if isinstance(closure, dict)
                and str(closure.get("decision_id") or "") == closure_id
                and closure.get("closed_quantity")
                == operation.get("remaining_open_quantity_to_close")
                and str(closure.get("sale_transaction_id") or "")
                == str(operation.get("sale_transaction_id") or "")
                and str(closure.get("sale_timestamp") or "")
                == str(operation.get("sale_timestamp") or "")
            ]
            if len(matches) != 1:
                problems.append(f"terminal closure {closure_id} differs")

    cumulative_terminal_closure_count = (
        sum(
            len(lot.get("terminal_closure_decisions", []))
            for lot in lots
            if isinstance(lot, dict)
            and isinstance(lot.get("terminal_closure_decisions", []), list)
        )
        if isinstance(lots, list)
        else 0
    )
    expected_counts = {
        "fill_reallocation_count": len(decision.get("qualifying_fill_reallocations", [])),
        "active_allocation_count": len(decision.get("active_recovery_allocations", [])),
        "terminal_closure_count": cumulative_terminal_closure_count,
        "remaining_open_quantity": int(row.get("remaining_open_quantity", 0) or 0),
    }
    for field, expected in expected_counts.items():
        if mixed.get(field) != expected:
            problems.append(f"{field} differs")

    if problems:
        raise ValueError(
            f"R19/R31 decision {decision_id} is only partially applied for {key}: "
            + "; ".join(dict.fromkeys(problems))
        )
    return True


def _apply_r31_terminal_renewal(
    row: dict[str, Any],
    decision: dict[str, Any],
    *,
    key: tuple[str, str, str],
) -> None:
    """Renew an exact already-closed terminal decision without changing lot parity."""

    renewal = decision.get("terminal_decision_renewal")
    if not isinstance(renewal, dict):
        raise ValueError(f"R31 terminal renewal is missing for {key}")
    existing = row.get("no_reentry_decision")
    lots = row.get("sale_lots")
    if not isinstance(existing, dict) or not isinstance(lots, list):
        raise ValueError(f"R31 terminal renewal source is missing for {key}")
    if (
        row.get("state") != "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
        or int(row.get("remaining_open_quantity", 0) or 0) != 0
        or int(row.get("sale_attributed_active_buy_quantity", 0) or 0) != 0
    ):
        raise ValueError(f"R31 terminal renewal source is not fully closed for {key}")

    lot_decisions: list[dict[str, Any]] = []
    for lot in lots:
        if not isinstance(lot, dict):
            raise ValueError(f"R31 terminal renewal contains a non-object lot for {key}")
        legacy = lot.get("no_reentry_decision")
        closures = lot.get("terminal_closure_decisions", [])
        if legacy is not None and closures:
            raise ValueError(f"R31 terminal renewal source mixes closure models for {key}")
        if isinstance(legacy, dict):
            lot_decisions.append(legacy)
        elif isinstance(closures, list):
            lot_decisions.extend(item for item in closures if isinstance(item, dict))
        else:
            raise ValueError(f"R31 terminal renewal closure list is invalid for {key}")

    actual_ids = [str(item.get("decision_id") or "") for item in lot_decisions]
    expected_ids = [str(value) for value in renewal.get("sale_lot_decision_ids", [])]
    closed_total = int(row.get("closed_no_reentry_quantity", 0) or 0)
    if (
        not actual_ids
        or len(actual_ids) != len(set(actual_ids))
        or actual_ids != expected_ids
        or int(renewal.get("closed_quantity", 0) or 0) != closed_total
        or int(existing.get("closed_quantity", 0) or 0) != closed_total
    ):
        raise ValueError(f"R31 terminal renewal does not match exact closed inventory for {key}")

    renewal_id = str(renewal.get("renewal_id") or "")
    prior_decision_id = str(renewal.get("prior_decision_id") or "")
    decision_id = str(decision.get("decision_id") or "")
    evidence_fields = (
        "decision_at",
        "last_revalidated_at",
        "expires_at",
        "decision_basis",
        "thesis_evidence",
        "event_evidence",
        "technical_evidence",
        "path_evidence",
        "newer_evidence_reviewed",
        "contradiction_status",
    )

    if str(existing.get("decision_id") or "") == decision_id:
        problems: list[str] = []
        if (
            existing.get("renewal_id") != renewal_id
            or existing.get("prior_decision_id") != prior_decision_id
            or existing.get("sale_lot_decision_ids") != actual_ids
        ):
            problems.append("aggregate renewal identity differs")
        if any(existing.get(field) != decision.get(field) for field in evidence_fields):
            problems.append("aggregate renewal evidence differs")
        for lot_decision in lot_decisions:
            if (
                lot_decision.get("parent_decision_id") != decision_id
                or lot_decision.get("renewal_id") != renewal_id
                or any(lot_decision.get(field) != decision.get(field) for field in evidence_fields)
            ):
                problems.append(f"sale-lot renewal {lot_decision.get('decision_id')} differs")
        mixed = row.get("mixed_lot_resolution")
        r19_closures = sum(
            len(lot.get("terminal_closure_decisions", []))
            for lot in lots
            if isinstance(lot, dict) and isinstance(lot.get("terminal_closure_decisions", []), list)
        )
        expected_mixed = {
            "schema_version": 3,
            "decision_id": decision_id,
            "fill_reallocation_count": 0,
            "active_allocation_count": 0,
            "terminal_closure_count": r19_closures,
            "terminal_renewal_count": 1,
            "remaining_open_quantity": 0,
            "broker_mutation": False,
        }
        if mixed != expected_mixed:
            problems.append("mixed-lot renewal metadata differs")
        if problems:
            raise ValueError(
                f"R31 terminal renewal {renewal_id} is only partially applied for {key}: "
                + "; ".join(dict.fromkeys(problems))
            )
        return

    if str(existing.get("decision_id") or "") != prior_decision_id:
        raise ValueError(f"R31 terminal renewal prior decision mismatch for {key}")

    prior_event = {
        "renewal_id": renewal_id,
        "prior_decision_id": prior_decision_id,
        "prior_last_revalidated_at": existing.get("last_revalidated_at"),
        "prior_expires_at": existing.get("expires_at"),
        "renewed_at": decision.get("last_revalidated_at"),
    }

    def deduplicate_history(items: list[Any]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        renewal_positions: dict[str, int] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            renewal_key = str(item.get("renewal_id") or "")
            if renewal_key and renewal_key in renewal_positions:
                result[renewal_positions[renewal_key]] = item
                continue
            if renewal_key:
                renewal_positions[renewal_key] = len(result)
            result.append(item)
        return result

    for lot_decision in lot_decisions:
        history = list(lot_decision.get("renewal_history", []))
        history.append(copy.deepcopy(prior_event))
        lot_decision.update({field: decision.get(field) for field in evidence_fields})
        lot_decision.update({
            "parent_decision_id": decision_id,
            "renewal_id": renewal_id,
            "prior_parent_decision_id": prior_decision_id,
            "renewal_history": deduplicate_history(history),
        })

    aggregate_history = list(existing.get("renewal_history", []))
    aggregate_history.append(copy.deepcopy(prior_event))
    renewed = dict(existing)
    renewed.update({field: decision.get(field) for field in evidence_fields})
    renewed.update({
        "decision_id": decision_id,
        "prior_decision_id": prior_decision_id,
        "renewal_id": renewal_id,
        "sale_lot_decision_ids": actual_ids,
        "current_holding": decision.get("current_holding"),
        "renewal_history": deduplicate_history(aggregate_history),
    })
    row["no_reentry_decision"] = renewed
    row["partial_terminal_decisions"] = []
    row["recorded_stage_percentages_below_marker"] = "PERCENTAGE_NOT_SET"
    row["recorded_stage_quantities"] = None
    r19_closures = sum(
        len(lot.get("terminal_closure_decisions", []))
        for lot in lots
        if isinstance(lot, dict) and isinstance(lot.get("terminal_closure_decisions", []), list)
    )
    row["mixed_lot_resolution"] = {
        "schema_version": 3,
        "decision_id": decision_id,
        "fill_reallocation_count": 0,
        "active_allocation_count": 0,
        "terminal_closure_count": r19_closures,
        "terminal_renewal_count": 1,
        "remaining_open_quantity": 0,
        "broker_mutation": False,
    }
    row.pop("full_path_evidence", None)


def _apply_r19_decision(
    row: dict[str, Any],
    decision: dict[str, Any],
    *,
    key: tuple[str, str, str],
    schema_version: int,
) -> None:
    """Apply one schema-v2/v3 review overlay without changing source totals."""

    if schema_version == 3 and isinstance(decision.get("terminal_decision_renewal"), dict):
        _apply_r31_terminal_renewal(row, decision, key=key)
        return

    if _r19_decision_already_applied(
        row,
        decision,
        key=key,
        schema_version=schema_version,
    ):
        return

    lots = row.get("sale_lots")
    fill_allocations = row.get("qualifying_fill_allocations")
    active_allocations = row.get("active_recovery_allocations")
    unattributed_active = row.get("unattributed_active_buy_inventory")
    if not all(isinstance(value, list) for value in (lots, fill_allocations, active_allocations, unattributed_active)):
        raise ValueError(f"R19 recovery structures are missing for {key}")
    assert isinstance(lots, list)
    assert isinstance(fill_allocations, list)
    assert isinstance(active_allocations, list)
    assert isinstance(unattributed_active, list)
    row["partial_terminal_decisions"] = []
    lot_by_id = {
        str(lot.get("sale_lot_id") or ""): lot
        for lot in lots
        if isinstance(lot, dict)
    }

    reallocation_events = list(row.get("qualifying_fill_reallocation_events", []))
    for reallocation in decision.get("qualifying_fill_reallocations", []):
        source_allocation_id = str(reallocation.get("source_allocation_id") or "")
        matches = [
            allocation
            for allocation in fill_allocations
            if isinstance(allocation, dict)
            and str(allocation.get("allocation_id") or "") == source_allocation_id
        ]
        if len(matches) != 1:
            raise ValueError(f"R19 fill source allocation is missing or duplicated for {key}")
        source = matches[0]
        source_lot_id = str(reallocation.get("source_sale_lot_id") or "")
        target_lot_id = str(reallocation.get("target_sale_lot_id") or "")
        buy_transaction_id = str(reallocation.get("buy_transaction_id") or "")
        quantity = int(reallocation.get("quantity") or 0)
        if source_lot_id not in lot_by_id or target_lot_id not in lot_by_id:
            raise ValueError(f"R19 fill reallocation references an unknown lot for {key}")
        if (
            str(source.get("sale_lot_id") or "") != source_lot_id
            or str(source.get("buy_transaction_id") or "") != buy_transaction_id
            or quantity > int(source.get("quantity", 0) or 0)
        ):
            raise ValueError(f"R19 fill reallocation source does not match exact inventory for {key}")
        buy_time = _artifact_time(source.get("buy_timestamp"))
        target_time = _artifact_time(lot_by_id[target_lot_id].get("sale_timestamp"))
        if buy_time is None or target_time is None or buy_time.date() < target_time.date():
            raise ValueError(f"R19 fill predates its target sale lot for {key}")

        target: dict[str, Any] | None = None
        if schema_version == 3:
            target_allocation_id = str(reallocation.get("target_allocation_id") or "")
            target_matches = [
                allocation
                for allocation in fill_allocations
                if isinstance(allocation, dict)
                and str(allocation.get("allocation_id") or "") == target_allocation_id
            ]
            if len(target_matches) != 1:
                raise ValueError(f"R31 target allocation is missing or duplicated for {key}")
            target = target_matches[0]
            before = int(reallocation.get("target_quantity_before") or 0)
            after = int(reallocation.get("target_quantity_after") or 0)
            if (
                target is source
                or str(target.get("sale_lot_id") or "") != target_lot_id
                or str(target.get("buy_transaction_id") or "") != buy_transaction_id
                or int(target.get("quantity", 0) or 0) != before
                or after - before != quantity
            ):
                raise ValueError(f"R31 target allocation does not match exact inventory for {key}")
        elif any(
            isinstance(allocation, dict)
            and str(allocation.get("buy_transaction_id") or "") == buy_transaction_id
            and str(allocation.get("sale_lot_id") or "") == target_lot_id
            for allocation in fill_allocations
        ):
            raise ValueError(f"R19 fill reallocation duplicates an existing source-to-lot pair for {key}")

        source_snapshot = copy.deepcopy(source)
        source["quantity"] = int(source.get("quantity") or 0) - quantity
        if source["quantity"] == 0:
            fill_allocations.remove(source)
        if schema_version == 3:
            assert target is not None
            target["quantity"] = int(reallocation.get("target_quantity_after") or 0)
            reviewed_ids = list(target.get("reviewed_reallocation_ids", []))
            reviewed_ids.append(str(reallocation.get("reallocation_id")))
            target["reviewed_reallocation_ids"] = list(dict.fromkeys(reviewed_ids))
        else:
            target = source_snapshot
            target.update(
                {
                    "allocation_id": str(reallocation.get("reallocation_id")),
                    "sale_lot_id": target_lot_id,
                    "quantity": quantity,
                    "allocation_method": "REVIEWED_EXACT_LOT_REALLOCATION_R19",
                    "reallocation_id": str(reallocation.get("reallocation_id")),
                    "source_allocation_id": source_allocation_id,
                    "source_sale_lot_id": source_lot_id,
                    "decision_id": decision.get("decision_id"),
                }
            )
            fill_allocations.append(target)
        reallocation_events.append(
            {**copy.deepcopy(reallocation), "decision_id": decision.get("decision_id")}
        )
    if reallocation_events:
        row["qualifying_fill_reallocation_events"] = reallocation_events

    unattributed_by_stop = {
        str(item.get("stop_loss_id") or ""): item
        for item in unattributed_active
        if isinstance(item, dict)
    }
    reviewed_active = decision.get("active_recovery_allocations", [])
    active_by_stop: dict[str, list[dict[str, Any]]] = {}
    for allocation in reviewed_active:
        stop_loss_id = str(allocation.get("stop_loss_id") or "")
        active_by_stop.setdefault(stop_loss_id, []).append(allocation)
    for stop_loss_id, allocations in active_by_stop.items():
        inventory = unattributed_by_stop.get(stop_loss_id)
        if inventory is None:
            raise ValueError(f"R19 active stop source is not exact unattributed inventory for {key}/{stop_loss_id}")
        if any(
            isinstance(item, dict) and str(item.get("stop_loss_id") or "") == stop_loss_id
            for item in active_allocations
        ):
            raise ValueError(f"R19 active stop source is already attributed for {key}/{stop_loss_id}")
        source_quantity = int(inventory.get("quantity", 0) or 0)
        if sum(int(item.get("quantity", 0) or 0) for item in allocations) != source_quantity:
            raise ValueError(f"R19 active stop source is not fully allocated for {key}/{stop_loss_id}")
        for allocation in allocations:
            lot_id = str(allocation.get("sale_lot_id") or "")
            if lot_id not in lot_by_id:
                raise ValueError(f"R19 active allocation references an unknown lot for {key}")
            active_allocations.append(
                {
                    **copy.deepcopy(allocation),
                    "source_quantity": source_quantity,
                    "allocation_method": "REVIEWED_EXACT_STOP_TO_LOT_R19",
                    "decision_id": decision.get("decision_id"),
                }
            )
        unattributed_active.remove(inventory)

    _recompute_recovery_row(row)

    closure_summaries: list[dict[str, Any]] = []
    for closure in decision.get("sale_lot_closures", []):
        lot_id = str(closure.get("sale_lot_id") or "")
        lot = lot_by_id.get(lot_id)
        if lot is None:
            raise ValueError(f"R19 terminal closure references an unknown lot for {key}")
        for field in ("sale_transaction_id", "sale_timestamp"):
            if str(closure.get(field) or "") != str(lot.get(field) or ""):
                raise ValueError(f"R19 terminal closure {field} mismatch for {key}/{lot_id}")
        quantity = int(closure.get("remaining_open_quantity_to_close") or 0)
        available = int(lot.get("remaining_open_quantity", 0) or 0)
        if quantity <= 0 or quantity > available:
            raise ValueError(f"R19 terminal closure overcloses the exact residual for {key}/{lot_id}")
        if isinstance(lot.get("no_reentry_decision"), dict):
            raise ValueError(f"R19 terminal closure reuses a previously closed lot for {key}/{lot_id}")
        prior_closures = lot.get("terminal_closure_decisions", [])
        if not isinstance(prior_closures, list):
            raise ValueError(f"R19 terminal closure history is invalid for {key}/{lot_id}")
        closure_id = str(closure.get("closure_id") or "")
        if any(
            isinstance(prior, dict)
            and str(prior.get("decision_id") or "") == closure_id
            for prior in prior_closures
        ):
            raise ValueError(f"R19 terminal closure id already exists for {key}/{lot_id}/{closure_id}")
        recovered_before = (
            int(lot.get("qualifying_filled_quantity", 0) or 0)
            + int(lot.get("active_recovery_quantity", 0) or 0)
            + int(lot.get("closed_no_reentry_quantity", 0) or 0)
        )
        lot_decision = {
            "decision_id": str(closure.get("closure_id")),
            "parent_decision_id": decision.get("decision_id"),
            "tenant_session_id": key[0],
            "account_id": key[1],
            "orderbook_id": key[2],
            "sale_date": str(lot.get("sale_timestamp") or "")[:10],
            "sale_lot_id": lot_id,
            "sale_transaction_id": lot.get("sale_transaction_id"),
            "sale_timestamp": lot.get("sale_timestamp"),
            "original_sold_quantity": int(lot.get("sold_quantity", 0) or 0),
            "recovered_before_decision_quantity": recovered_before,
            "sold_quantity": quantity,
            "closed_quantity": quantity,
            "remaining_after_decision_quantity": available - quantity,
            "decision_at": decision.get("decision_at"),
            "last_revalidated_at": decision.get("last_revalidated_at"),
            "expires_at": decision.get("expires_at"),
            "decision_basis": decision.get("decision_basis"),
            "thesis_evidence": decision.get("thesis_evidence"),
            "event_evidence": decision.get("event_evidence"),
            "technical_evidence": decision.get("technical_evidence"),
            "path_evidence": decision.get("path_evidence"),
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
        }
        lot["terminal_closure_decisions"] = [*prior_closures, lot_decision]
        lot["closed_no_reentry_quantity"] = int(lot.get("closed_no_reentry_quantity", 0) or 0) + quantity
        closure_summaries.append(lot_decision)

    _recompute_recovery_row(row)
    remaining = int(row.get("remaining_open_quantity", 0) or 0)
    active = int(row.get("sale_attributed_active_buy_quantity", 0) or 0)
    closed_total = int(row.get("closed_no_reentry_quantity", 0) or 0)
    cumulative_lot_decision_ids = [
        str(closure.get("decision_id") or "")
        for lot in lots
        if isinstance(lot, dict)
        for closure in lot.get("terminal_closure_decisions", [])
        if isinstance(closure, dict) and str(closure.get("decision_id") or "")
    ]
    cumulative_terminal_closure_count = len(cumulative_lot_decision_ids)
    if remaining == 0 and active == 0 and closed_total > 0:
        row["state"] = "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
        row["partial_terminal_decisions"] = []
        row["no_reentry_decision"] = {
            "decision_id": decision.get("decision_id"),
            "tenant_session_id": key[0],
            "account_id": key[1],
            "orderbook_id": key[2],
            "sale_date": row.get("sale_date"),
            "sold_quantity": closed_total,
            "closed_quantity": closed_total,
            "decision_at": decision.get("decision_at"),
            "last_revalidated_at": decision.get("last_revalidated_at"),
            "expires_at": decision.get("expires_at"),
            "decision_basis": decision.get("decision_basis"),
            "thesis_evidence": decision.get("thesis_evidence"),
            "event_evidence": decision.get("event_evidence"),
            "technical_evidence": decision.get("technical_evidence"),
            "path_evidence": decision.get("path_evidence"),
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "recovery_cycle_id": row.get("recovery_cycle_id"),
            "sale_lot_decision_ids": cumulative_lot_decision_ids,
            "current_holding": decision.get("current_holding"),
        }
    elif remaining == 0:
        row["state"] = "FULL_SOLD_SLICE_RECOVERY_COVERED"
        row.pop("no_reentry_decision", None)
        row["partial_terminal_decisions"] = []
    else:
        row["state"] = "PARTIAL_SOLD_SLICE_RECOVERY_ATTRIBUTED"
        row.pop("no_reentry_decision", None)
        if closure_summaries:
            prior_partial_decisions = [
                item
                for item in row.get("partial_terminal_decisions", [])
                if isinstance(item, dict)
                and str(item.get("decision_id") or "") != str(decision.get("decision_id") or "")
            ]
            row["partial_terminal_decisions"] = [
                *prior_partial_decisions,
                {
                    "decision_id": decision.get("decision_id"),
                    "closure_ids": [item["decision_id"] for item in closure_summaries],
                    "closed_quantity": sum(int(item["closed_quantity"]) for item in closure_summaries),
                    "remaining_open_quantity": remaining,
                    "expires_at": decision.get("expires_at"),
                },
            ]
    row["recorded_stage_percentages_below_marker"] = "PERCENTAGE_NOT_SET"
    row["recorded_stage_quantities"] = None
    row["mixed_lot_resolution"] = {
        "schema_version": schema_version,
        "decision_id": decision.get("decision_id"),
        "fill_reallocation_count": len(decision.get("qualifying_fill_reallocations", [])),
        "active_allocation_count": len(decision.get("active_recovery_allocations", [])),
        "terminal_closure_count": cumulative_terminal_closure_count,
        "remaining_open_quantity": remaining,
        "broker_mutation": False,
    }
    row.pop("full_path_evidence", None)


def apply_terminal_decisions_to_remediation(
    payload: dict[str, Any],
    decisions: dict[str, Any],
    *,
    generated_at: str,
    decision_source_path: str,
) -> dict[str, Any]:
    """Close only the exact unresolved remainder of each selected immutable sale lot."""

    if payload.get("artifact") != "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE":
        raise ValueError("terminal decisions require a sold-marker remediation input")
    decision_rows = _terminal_decision_rows(decisions, reference_time=generated_at)
    result = copy.deepcopy(payload)
    rows = result.get("rows")
    if not isinstance(rows, list):
        raise ValueError("terminal-decision remediation rows must be a list")
    remediation_rows = {_row_key(row): row for row in rows if isinstance(row, dict)}

    if decisions.get("schema_version") in {2, 3}:
        decision_schema_version = int(decisions.get("schema_version") or 0)
        for key, decision in decision_rows.items():
            row = remediation_rows.get(key)
            if row is None:
                raise ValueError(f"R19 mixed-lot remediation row is missing for {key}")
            if row.get("recovery_cycle_id") != decision.get("recovery_cycle_id"):
                raise ValueError(f"R19 recovery cycle mismatch for {key}")
            if row.get("instrument") != decision.get("instrument"):
                raise ValueError(f"R19 instrument mismatch for {key}")
            _apply_r19_decision(
                row,
                decision,
                key=key,
                schema_version=decision_schema_version,
            )

        sources = list(result.get("sources", []))
        if decision_source_path not in sources:
            sources.append(decision_source_path)
        result["sources"] = sources
        existing_overlay = result.get("terminal_decision_overlay")
        overlay_sources = []
        if isinstance(existing_overlay, dict):
            overlay_sources.extend(existing_overlay.get("sources", []))
            if existing_overlay.get("source"):
                overlay_sources.append(existing_overlay["source"])
        overlay_sources.append(decision_source_path)
        result["terminal_decision_overlay"] = {
            "source": decision_source_path,
            "sources": list(dict.fromkeys(str(value) for value in overlay_sources if value)),
            "row_count": len(decision_rows),
            "schema_version": decision_schema_version,
            "broker_mutation": False,
        }
        result["schema_version"] = max(int(result.get("schema_version", 0) or 0), 5)
        result["summary"] = _remediation_summary(rows, result.get("summary"))
        result["conclusion"] = _remediation_conclusion(result["summary"])
        return result

    for key, decision in decision_rows.items():
        row = remediation_rows.get(key)
        if row is None:
            raise ValueError(f"R17 terminal-decision remediation row is missing for {key}")
        if row.get("recovery_cycle_id") != decision.get("recovery_cycle_id"):
            raise ValueError(f"R17 terminal-decision recovery cycle mismatch for {key}")
        if row.get("instrument") != decision.get("instrument"):
            raise ValueError(f"R17 terminal-decision instrument mismatch for {key}")
        if int(row.get("sale_attributed_active_buy_quantity", 0) or 0) != 0:
            raise ValueError(
                f"R17 terminal decision is contradicted by sale_attributed_active_buy_quantity for {key}"
            )

        lots = row.get("sale_lots")
        if not isinstance(lots, list):
            raise ValueError(f"R17 terminal-decision sale lots are missing for {key}")
        open_lots = {
            str(lot.get("sale_lot_id") or ""): lot
            for lot in lots
            if isinstance(lot, dict) and _is_positive_integer(lot.get("remaining_open_quantity"))
        }
        closures = {
            str(item.get("sale_lot_id") or ""): item
            for item in decision.get("sale_lot_closures", [])
            if isinstance(item, dict)
        }
        if set(closures) != set(open_lots):
            raise ValueError(f"R17 terminal decision must close every exact open lot for {key}")

        lot_decision_ids: list[str] = []
        closed_total = 0
        for lot_id, lot in open_lots.items():
            closure = closures[lot_id]
            for field in ("sale_transaction_id", "sale_timestamp"):
                if str(closure.get(field) or "") != str(lot.get(field) or ""):
                    raise ValueError(f"R17 terminal-decision {field} mismatch for {key}/{lot_id}")
            residual = int(lot.get("remaining_open_quantity") or 0)
            if closure.get("remaining_open_quantity_to_close") != residual:
                raise ValueError(f"R17 terminal-decision residual quantity mismatch for {key}/{lot_id}")
            sold = int(lot.get("sold_quantity") or 0)
            recovered_before = sold - residual
            if sold <= 0 or recovered_before < 0:
                raise ValueError(f"R17 terminal-decision lot parity is invalid for {key}/{lot_id}")
            lot_decision_id = f"{decision['decision_id']}::{lot_id}"
            lot_decision_ids.append(lot_decision_id)
            lot["no_reentry_decision"] = {
                "decision_id": lot_decision_id,
                "tenant_session_id": key[0],
                "account_id": key[1],
                "orderbook_id": key[2],
                "sale_date": str(lot.get("sale_timestamp") or "")[:10],
                "sale_lot_id": lot_id,
                "sale_transaction_id": lot.get("sale_transaction_id"),
                "sale_timestamp": lot.get("sale_timestamp"),
                "original_sold_quantity": sold,
                "recovered_before_decision_quantity": recovered_before,
                "sold_quantity": residual,
                "closed_quantity": residual,
                "decision_at": decision.get("decision_at"),
                "last_revalidated_at": decision.get("last_revalidated_at"),
                "expires_at": decision.get("expires_at"),
                "decision_basis": decision.get("decision_basis"),
                "thesis_evidence": decision.get("thesis_evidence"),
                "event_evidence": decision.get("event_evidence"),
                "technical_evidence": decision.get("technical_evidence"),
                "path_evidence": decision.get("path_evidence"),
                "newer_evidence_reviewed": True,
                "contradiction_status": "NONE",
            }
            lot["closed_no_reentry_quantity"] = int(lot.get("closed_no_reentry_quantity", 0) or 0) + residual
            lot["remaining_open_quantity"] = 0
            lot["state"] = "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
            closed_total += residual

        row["closed_no_reentry_quantity"] = sum(
            int(lot.get("closed_no_reentry_quantity", 0) or 0)
            for lot in lots
            if isinstance(lot, dict)
        )
        row["remaining_open_quantity"] = sum(
            int(lot.get("remaining_open_quantity", 0) or 0)
            for lot in lots
            if isinstance(lot, dict)
        )
        if row["remaining_open_quantity"] != 0:
            raise ValueError(f"R17 terminal decision did not close the exact cycle remainder for {key}")
        row["state"] = "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
        row["recorded_stage_percentages_below_marker"] = "PERCENTAGE_NOT_SET"
        row["recorded_stage_quantities"] = None
        row["no_reentry_decision"] = {
            "decision_id": decision.get("decision_id"),
            "tenant_session_id": key[0],
            "account_id": key[1],
            "orderbook_id": key[2],
            "sale_date": row.get("sale_date"),
            "sold_quantity": closed_total,
            "closed_quantity": closed_total,
            "decision_at": decision.get("decision_at"),
            "last_revalidated_at": decision.get("last_revalidated_at"),
            "expires_at": decision.get("expires_at"),
            "decision_basis": decision.get("decision_basis"),
            "thesis_evidence": decision.get("thesis_evidence"),
            "event_evidence": decision.get("event_evidence"),
            "technical_evidence": decision.get("technical_evidence"),
            "path_evidence": decision.get("path_evidence"),
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "recovery_cycle_id": row.get("recovery_cycle_id"),
            "sale_lot_decision_ids": lot_decision_ids,
            "current_holding": decision.get("current_holding"),
        }
        row.pop("full_path_evidence", None)

    sources = list(result.get("sources", []))
    if decision_source_path not in sources:
        sources.append(decision_source_path)
    result["sources"] = sources
    result["terminal_decision_overlay"] = {
        "source": decision_source_path,
        "row_count": len(decision_rows),
        "broker_mutation": False,
    }
    result["summary"] = _remediation_summary(rows, result.get("summary"))
    result["conclusion"] = _remediation_conclusion(result["summary"])
    return result


def filter_path_evidence_to_open_remediation(
    path_payload: dict[str, Any],
    remediation_payload: dict[str, Any],
    *,
    generated_at: str,
    source_path: str,
    decision_source_path: str,
) -> dict[str, Any]:
    """Create the current open-lot path source after dated terminal closures."""

    result = copy.deepcopy(path_payload)
    rows = result.get("rows")
    if not isinstance(rows, list):
        raise ValueError("R17 path evidence rows must be a list")
    open_remediation = {
        _row_key(row): row
        for row in remediation_payload.get("rows", [])
        if isinstance(row, dict) and _is_positive_integer(row.get("remaining_open_quantity"))
    }
    filtered: list[dict[str, Any]] = []
    for source_row in rows:
        if not isinstance(source_row, dict):
            continue
        key = _row_key(source_row)
        remediation = open_remediation.get(key)
        if remediation is None:
            continue
        if not isinstance(remediation.get("mixed_lot_resolution"), dict):
            filtered.append(copy.deepcopy(source_row))
            continue
        open_lots = {
            str(lot.get("sale_transaction_id") or ""): lot
            for lot in remediation.get("sale_lots", [])
            if isinstance(lot, dict) and _is_positive_integer(lot.get("remaining_open_quantity"))
        }
        exact_lots: list[dict[str, Any]] = []
        for source_lot in source_row.get("exact_lots", []):
            if not isinstance(source_lot, dict):
                continue
            transaction_id = str(source_lot.get("sale_transaction_id") or "")
            remediation_lot = open_lots.get(transaction_id)
            if remediation_lot is None:
                continue
            lot = copy.deepcopy(source_lot)
            lot["remaining_open_quantity"] = int(remediation_lot["remaining_open_quantity"])
            exact_lots.append(lot)
        if {str(lot.get("sale_transaction_id") or "") for lot in exact_lots} != set(open_lots):
            raise ValueError(f"R19 path evidence does not contain every exact residual lot for {key}")

        row = copy.deepcopy(source_row)
        row["exact_lots"] = exact_lots
        row["remaining_open_lot_count"] = len(exact_lots)
        row["remaining_open_quantity"] = sum(
            int(lot.get("remaining_open_quantity", 0) or 0) for lot in exact_lots
        )
        row["active_buy_quantity"] = sum(
            int(remediation.get(field, 0) or 0)
            for field in (
                "sale_attributed_active_buy_quantity",
                "pre_sale_active_buy_quantity",
                "unattributed_active_buy_quantity",
            )
        )
        row["sale_attributed_active_buy_quantity"] = int(
            remediation.get("sale_attributed_active_buy_quantity", 0) or 0
        )
        row["open_lots_crossing_8pct_alarm"] = sum(
            lot.get("crossed_8pct_review_alarm") is True for lot in exact_lots
        )
        row["crossed_8pct_review_alarm"] = row["open_lots_crossing_8pct_alarm"] > 0
        row["maximum_open_lot_drop_percent"] = max(
            float(lot.get("maximum_drop_below_marker_percent", 0) or 0)
            for lot in exact_lots
        )
        weighted_marker = sum(
            float(
                lot.get("comparable_sale_marker")
                or source_row.get("weighted_open_sale_marker")
                or 0
            )
            * int(lot.get("remaining_open_quantity", 0) or 0)
            for lot in exact_lots
        ) / row["remaining_open_quantity"]
        if weighted_marker <= 0:
            raise ValueError(f"R19 path evidence lacks a valid sold marker for {key}")
        row["weighted_open_sale_marker"] = round(weighted_marker, 6)
        current_close = float(row.get("current_close", 0) or 0)
        row["current_drop_below_weighted_marker_percent"] = round(
            (weighted_marker - current_close) / weighted_marker * 100,
            4,
        )
        named = row.get("named_exception") is True
        row["path_state"] = (
            NAMED_PATH_STATE
            if row["crossed_8pct_review_alarm"] and named
            else MISSED_PATH_STATE
            if row["crossed_8pct_review_alarm"]
            else OPEN_PATH_STATE
        )
        filtered.append(row)
    if {_row_key(row) for row in filtered} != set(open_remediation):
        raise ValueError("R17 filtered path rows do not match the post-decision open remediation rows")
    result["generated_at"] = generated_at
    result["path_observed_at"] = path_payload.get("generated_at")
    result["supersedes"] = source_path
    result["decision_source"] = decision_source_path
    result["rows"] = filtered
    exact_lots = [
        lot
        for row in filtered
        for lot in row.get("exact_lots", [])
        if isinstance(lot, dict)
    ]
    crossed_rows = [row for row in filtered if row.get("crossed_8pct_review_alarm") is True]
    result["summary"] = {
        "exact_account_rows": len(filtered),
        "unique_orderbooks": len({str(row.get("orderbook_id")) for row in filtered}),
        "exact_open_sale_lots": len(exact_lots),
        "remaining_open_quantity": sum(int(row.get("remaining_open_quantity", 0) or 0) for row in filtered),
        "rows_crossing_8pct_review_alarm": len(crossed_rows),
        "lots_crossing_8pct_review_alarm": sum(
            int(row.get("open_lots_crossing_8pct_alarm", 0) or 0) for row in filtered
        ),
        "named_exception_rows_with_crossing": sum(
            row.get("crossed_8pct_review_alarm") is True and row.get("named_exception") is True
            for row in filtered
        ),
        "path_or_marker_errors": 0,
    }
    return result


def _path_evidence_rows(
    path_payload: dict[str, Any],
    *,
    path_source_path: str,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Validate and normalize exact open-lot path evidence."""

    if path_payload.get("artifact") != "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE":
        raise ValueError("path evidence is not an R17 open-sale path artifact")
    rows = path_payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("R17 open-sale path evidence rows must be non-empty")
    if path_payload.get("authority") != "ANALYSIS_ONLY":
        raise ValueError("R17 open-sale path evidence must remain ANALYSIS_ONLY")
    if path_payload.get("broker_mutation") is not False:
        raise ValueError("R17 open-sale path evidence must record zero broker mutation")

    generated_at = str(path_payload.get("generated_at") or "").strip()
    if not generated_at:
        raise ValueError("R17 open-sale path evidence generated_at is missing")

    result: dict[tuple[str, str, str], dict[str, Any]] = {}
    total_lots = 0
    total_quantity = 0
    crossed_rows = 0
    crossed_lots = 0
    named_crossed_rows = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("R17 open-sale path evidence contains a non-object row")
        key = _row_key(row)
        if not all(key) or key in result:
            raise ValueError(f"R17 open-sale path evidence key is invalid or duplicated: {key}")
        remaining = row.get("remaining_open_quantity")
        lot_count = row.get("remaining_open_lot_count")
        lots = row.get("exact_lots")
        if not _is_positive_integer(remaining):
            raise ValueError(f"R17 open-sale path remaining quantity is invalid for {key}")
        if not _is_positive_integer(lot_count) or not isinstance(lots, list) or len(lots) != lot_count:
            raise ValueError(f"R17 open-sale path lot count is invalid for {key}")

        transaction_ids: list[str] = []
        lot_quantity = 0
        lot_crossings = 0
        lot_maximums: list[float] = []
        for lot in lots:
            if not isinstance(lot, dict):
                raise ValueError(f"R17 open-sale path contains a non-object lot for {key}")
            transaction_id = str(lot.get("sale_transaction_id") or "")
            quantity = lot.get("remaining_open_quantity")
            maximum = lot.get("maximum_drop_below_marker_percent")
            if not transaction_id or not _is_positive_integer(quantity):
                raise ValueError(f"R17 open-sale path lot identity or quantity is invalid for {key}")
            if not isinstance(maximum, (int, float)) or isinstance(maximum, bool):
                raise ValueError(f"R17 open-sale path lot maximum drop is invalid for {key}")
            transaction_ids.append(transaction_id)
            lot_quantity += quantity
            lot_maximums.append(float(maximum))
            lot_crossings += lot.get("crossed_8pct_review_alarm") is True

        if len(transaction_ids) != len(set(transaction_ids)):
            raise ValueError(f"R17 open-sale path reuses a sale transaction for {key}")
        if lot_quantity != remaining:
            raise ValueError(f"R17 open-sale path lot quantity does not reconcile for {key}")
        if row.get("open_lots_crossing_8pct_alarm") != lot_crossings:
            raise ValueError(f"R17 open-sale path crossing count does not reconcile for {key}")
        crossed = row.get("crossed_8pct_review_alarm") is True
        if crossed != (lot_crossings > 0):
            raise ValueError(f"R17 open-sale path crossing state does not reconcile for {key}")
        maximum = row.get("maximum_open_lot_drop_percent")
        if not isinstance(maximum, (int, float)) or isinstance(maximum, bool):
            raise ValueError(f"R17 open-sale path maximum drop is invalid for {key}")
        if abs(float(maximum) - max(lot_maximums)) > 0.0001:
            raise ValueError(f"R17 open-sale path maximum drop does not reconcile for {key}")
        if crossed != (float(maximum) >= 8.0):
            raise ValueError(f"R17 open-sale path 8 percent alarm is inconsistent for {key}")

        named = row.get("named_exception") is True
        expected_path_state = (
            NAMED_PATH_STATE if crossed and named else MISSED_PATH_STATE if crossed else OPEN_PATH_STATE
        )
        if row.get("path_state") != expected_path_state:
            raise ValueError(f"R17 open-sale path state is inconsistent for {key}")
        for field in ("active_buy_quantity", "sale_attributed_active_buy_quantity"):
            value = row.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"R17 open-sale path {field} is invalid for {key}")
        if row.get("sale_attributed_active_buy_quantity", 0) > row.get("active_buy_quantity", 0):
            raise ValueError(f"R17 open-sale path active BUY attribution exceeds inventory for {key}")

        evidence = {
            "source": path_source_path,
            "source_generated_at": generated_at,
            "chart_from": row.get("chart_from"),
            "chart_to": row.get("chart_to"),
            "chart_point_count": row.get("chart_point_count"),
            "remaining_open_quantity": remaining,
            "remaining_open_lot_count": lot_count,
            "open_sale_transaction_ids": transaction_ids,
            "active_buy_quantity": row.get("active_buy_quantity"),
            "sale_attributed_active_buy_quantity": row.get(
                "sale_attributed_active_buy_quantity"
            ),
            "maximum_open_lot_drop_percent": maximum,
            "current_drop_below_weighted_marker_percent": row.get(
                "current_drop_below_weighted_marker_percent"
            ),
            "open_lots_crossing_8pct_alarm": lot_crossings,
            "crossed_8pct_review_alarm": crossed,
            "technical": row.get("technical"),
            "rsi": row.get("rsi"),
            "atr20_percent_of_current_close": row.get("atr20_percent_of_current_close"),
            "named_exception": named,
            "path_state": expected_path_state,
        }
        result[key] = evidence
        total_lots += lot_count
        total_quantity += remaining
        crossed_rows += crossed
        crossed_lots += lot_crossings
        named_crossed_rows += crossed and named

    summary = path_payload.get("summary") if isinstance(path_payload.get("summary"), dict) else {}
    expected_summary = {
        "exact_account_rows": len(result),
        "unique_orderbooks": len({key[2] for key in result}),
        "exact_open_sale_lots": total_lots,
        "remaining_open_quantity": total_quantity,
        "rows_crossing_8pct_review_alarm": crossed_rows,
        "lots_crossing_8pct_review_alarm": crossed_lots,
        "named_exception_rows_with_crossing": named_crossed_rows,
        "path_or_marker_errors": 0,
    }
    for field, expected in expected_summary.items():
        if summary.get(field) != expected:
            raise ValueError(f"R17 open-sale path summary {field} does not reconcile")
    return result


def _has_reviewable_hold_plan(position: dict[str, Any] | None, expected: str) -> bool:
    if not isinstance(position, dict):
        return False
    return (
        position.get("protection_classification") == expected
        and all(
            bool(str(position.get(field) or "").strip())
            for field in (
                "instrument",
                "strategy_class",
                "thesis",
                "audit_status",
                "stance",
                "protection_reason",
                "next_gate",
            )
        )
    )


def _has_explicit_retained_core_during_protection_repair(
    position: dict[str, Any] | None,
) -> bool:
    """Keep economic intent independent from an unresolved tactical stop repair."""

    if not _has_reviewable_hold_plan(position, "REPAIR_REQUIRED"):
        return False
    assert isinstance(position, dict)
    reviewed_text = " ".join(
        str(position.get(field) or "").strip().lower()
        for field in ("stance", "recommendation", "proposed_correction")
    )
    return "core" in reviewed_text and any(
        verb in reviewed_text for verb in ("retain", "preserve")
    )


def _is_small_exposure_row(row: dict[str, Any]) -> bool:
    holding = row.get("live_holding")
    market_value = row.get("live_market_value_sek")
    return (
        isinstance(holding, (int, float))
        and not isinstance(holding, bool)
        and holding > 0
        and (
            holding <= 5
            or (
                isinstance(market_value, (int, float))
                and not isinstance(market_value, bool)
                and market_value < 20_000
            )
        )
    )


def _conservative_weekday_deadline(reviewed_at: datetime) -> str:
    """Return a deadline no later than five actual exchange sessions.

    Exchange holidays can only make this weekday ceiling stricter, never later
    than the objective's five-regular-session maximum.
    """

    cursor = reviewed_at.astimezone(STOCKHOLM).date()
    sessions = 0
    while sessions < SMALL_HOLD_MAX_REGULAR_SESSIONS:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            sessions += 1
    return cursor.isoformat()


def _small_hold_revalidation(
    position: dict[str, Any],
    *,
    reference_time: str,
) -> dict[str, Any]:
    reviewed_raw = str(position.get("updated_at") or "").strip()
    reviewed_at = _artifact_time(reviewed_raw)
    reference_at = _artifact_time(reference_time)
    purpose = str(position.get("thesis") or "").strip()
    hold_reason = (
        str(position.get("stance") or "").strip()
        or str(position.get("protection_reason") or "").strip()
    )
    next_gate = str(position.get("next_gate") or "").strip()
    result: dict[str, Any] = {
        "hold_revalidation_required": True,
        "revalidation_reviewed_at": reviewed_raw or None,
        "revalidation_due_by": None,
        "revalidation_regular_session_limit": SMALL_HOLD_MAX_REGULAR_SESSIONS,
        "revalidation_calendar_basis": SMALL_HOLD_CALENDAR_BASIS,
        "revalidation_status": "INVALID",
        "economic_purpose": purpose,
        "why_rebuild_is_currently_inferior": (
            "Rebuilding is currently inferior until this reviewed instrument-specific gate is met: "
            f"{next_gate}"
        ),
        "why_exit_is_currently_inferior": (
            "Exiting is currently inferior under the reviewed current-holding rationale: "
            f"{hold_reason}"
        ),
    }
    if not reviewed_raw:
        result["revalidation_status"] = "MISSING"
        return result
    if (
        reviewed_at is None
        or reference_at is None
        or reviewed_at.tzinfo is None
        or reference_at.tzinfo is None
    ):
        return result
    if reviewed_at > reference_at:
        return result
    if any(len(value) < 30 for value in (purpose, hold_reason, next_gate)):
        return result
    deadline = _conservative_weekday_deadline(reviewed_at)
    result["revalidation_due_by"] = deadline
    result["revalidation_status"] = (
        "CURRENT"
        if reference_at.astimezone(STOCKHOLM).date().isoformat() <= deadline
        else "EXPIRED"
    )
    return result


def classify_row(
    row: dict[str, Any],
    registry: dict[str, Any],
    registry_updated_at: str | None,
    reference_time: str,
) -> dict[str, Any]:
    """Return the fail-closed economic classification for one exact row."""

    result = dict(row)
    account_id = str(result.get("account_id") or "")
    orderbook_id = str(result.get("orderbook_id") or "")
    position = _registry_position(registry, account_id, orderbook_id)
    embedded_protection = str(result.get("current_protection_classification") or "")
    registry_protection = str((position or {}).get("protection_classification") or "")
    if position is not None:
        if registry_protection in REGISTRY_PROTECTION_CLASSES:
            if registry_protection != embedded_protection:
                result.setdefault(
                    "superseded_embedded_protection_classification",
                    embedded_protection,
                )
            result["current_protection_classification"] = registry_protection
            result["current_protection_source"] = "CURRENT_POSITION_STRATEGY_REGISTRY"
        else:
            result["current_protection_classification"] = "REPAIR_REQUIRED"
            result["current_protection_source"] = "POSITION_STRATEGY_REGISTRY_FAIL_CLOSED"
    else:
        result.setdefault("current_protection_source", "SOURCE_ARTIFACT_NO_CURRENT_REGISTRY_ROW")

    protection = str(result.get("current_protection_classification") or "")
    existing_decision = str(result.get("low_exposure_decision") or "")

    decision = "REPAIR_REQUIRED"
    source = "R17_FULL_HISTORY_AND_POSITION_STRATEGY_RECONCILIATION"
    reason = "The exact row retains unresolved economic recovery or protection work."
    next_review = str(result.get("exact_next_gate") or "").strip()

    if protection == "NAMED_EXCEPTION":
        decision = "NAMED_EXCEPTION"
        source = "CURRENT_NAMED_EXCEPTION"
        reason = (
            str((position or {}).get("protection_reason") or "").strip()
            or "The current row remains governed by its named-instrument exception."
        )
        next_review = str((position or {}).get("next_gate") or next_review).strip()
    elif protection in {"NON_STOP_ELIGIBLE", "NON_STOP_ELIGIBLE_FUND"}:
        decision = "NON_STOP_ELIGIBLE"
        source = "CURRENT_NON_STOP_ELIGIBLE_CLASSIFICATION"
        reason = (
            str((position or {}).get("protection_reason") or "").strip()
            or "The instrument is verified as non-stop-eligible."
        )
        next_review = str((position or {}).get("next_gate") or next_review).strip()
    elif _quantified_ladder_is_valid(result):
        decision = "BUILD_REVIEW"
        source = "CURRENT_QUANTIFIED_STOCK_SPECIFIC_LADDER"
        reason = str(result.get("coverage_reason") or "").strip()
        next_review = str(result.get("exact_next_gate") or "").strip()
    elif (
        protection in HOLD_PROTECTION_CLASSES
        and _has_reviewable_hold_plan(position, protection)
    ):
        decision = "INTENTIONAL_MARKER_OR_CORE_HOLD"
        source = "CURRENT_REVIEWED_POSITION_STRATEGY"
        reason = str(position.get("protection_reason") or "").strip()
        next_review = str(position.get("next_gate") or "").strip()
    elif (
        protection == "REPAIR_REQUIRED"
        and _has_explicit_retained_core_during_protection_repair(position)
    ):
        decision = "INTENTIONAL_MARKER_OR_CORE_HOLD"
        source = "CURRENT_REVIEWED_CORE_WITH_INDEPENDENT_PROTECTION_REPAIR"
        reason = str(position.get("stance") or "").strip()
        next_review = str(position.get("next_gate") or "").strip()
    elif (
        existing_decision == "EXIT_OR_NO_REENTRY_REVIEW"
        and isinstance(result.get("no_reentry_decision"), dict)
    ):
        decision = "EXIT_OR_NO_REENTRY_REVIEW"
        source = "CURRENT_STRUCTURED_EXIT_OR_NO_REENTRY_DECISION"
        reason = str(result.get("coverage_reason") or "").strip()
        next_review = str(result.get("exact_next_gate") or "").strip()
    elif protection in FULL_EXIT_PROTECTION_CLASSES:
        reason = (
            str(result.get("coverage_reason") or "").strip()
            or "The exact full-exit row still requires an instrument-specific rebuild or terminal decision."
        )
        next_review = str(result.get("exact_next_gate") or next_review).strip()
    elif protection == "REPAIR_REQUIRED":
        reason = (
            str((position or {}).get("protection_reason") or "").strip()
            or "The current position-protection plan remains REPAIR_REQUIRED."
        )
        next_review = str((position or {}).get("next_gate") or next_review).strip()

    revalidation: dict[str, Any] = {}
    if (
        decision == "INTENTIONAL_MARKER_OR_CORE_HOLD"
        and _is_small_exposure_row(result)
        and isinstance(position, dict)
    ):
        revalidation = _small_hold_revalidation(
            position,
            reference_time=reference_time,
        )
        status = revalidation["revalidation_status"]
        if status != "CURRENT":
            prior_reason = reason
            decision = "REPAIR_REQUIRED"
            source = f"SMALL_HOLD_REVALIDATION_{status}_FAIL_CLOSED"
            due_by = revalidation.get("revalidation_due_by") or "an unavailable deadline"
            reason = (
                f"{result.get('instrument')}: the prior small-position hold review is {status.lower()} "
                f"and cannot remain economically resolved; its deadline was {due_by}. Prior rationale: "
                f"{prior_reason}"
            )
            next_review = (
                "Revalidate the exact live holding, economic purpose, rebuild-versus-exit comparison, "
                "thesis, catalyst, technicals, risk, factor/capacity and full friction now; then record "
                "a new deadline no later than five regular sessions."
            )
    result["low_exposure_decision"] = decision
    result["economic_resolution"] = {
        "state": decision,
        "source": source,
        "registry_updated_at": registry_updated_at,
        "position_audit_status": (position or {}).get("audit_status"),
        "position_bucket": (position or {}).get("bucket"),
        "strategy_class": (position or {}).get("strategy_class"),
        "reason": reason,
        "next_review": next_review,
        **revalidation,
    }
    return result


def apply_terminal_decisions_to_dynamic_rows(
    rows: list[dict[str, Any]],
    remediation_payload: dict[str, Any],
) -> None:
    """Mirror exact cycle-level terminal decisions into current dynamic coverage."""

    dynamic_rows = {_row_key(row): row for row in rows}
    for remediation in remediation_payload.get("rows", []):
        if not isinstance(remediation, dict):
            continue
        mixed_resolution = remediation.get("mixed_lot_resolution")
        terminal = remediation.get("state") == "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
        dormant_decision_present = remediation.get("dormant_ladder_decision") is not None
        dormant_ladder_valid = _remediation_dormant_ladder_is_valid(remediation)
        if dormant_decision_present and not dormant_ladder_valid:
            raise ValueError(
                f"independent dormant ladder decision is invalid for {_row_key(remediation)}"
            )
        key = _row_key(remediation)
        row = dynamic_rows.get(key)
        if row is None:
            raise ValueError(f"R17 terminal dynamic row is missing for {key}")
        if row.get("recovery_cycle_id") != remediation.get("recovery_cycle_id"):
            raise ValueError(f"R17 terminal dynamic recovery cycle mismatch for {key}")
        row["sale_lot_ids"] = [
            str(lot.get("sale_lot_id") or "")
            for lot in remediation.get("sale_lots", [])
            if isinstance(lot, dict)
        ]
        row["open_sale_lot_ids"] = [
            str(lot.get("sale_lot_id") or "")
            for lot in remediation.get("sale_lots", [])
            if isinstance(lot, dict)
            and int(lot.get("remaining_open_quantity", 0) or 0) > 0
        ]
        row["mixed_lot_resolution"] = copy.deepcopy(mixed_resolution)
        row["partial_terminal_decisions"] = copy.deepcopy(
            remediation.get("partial_terminal_decisions", [])
        )
        if (
            not terminal
            and not isinstance(mixed_resolution, dict)
            and not dormant_ladder_valid
        ):
            continue

        sale_attributed = int(remediation.get("sale_attributed_active_buy_quantity", 0) or 0)
        pre_sale = int(remediation.get("pre_sale_active_buy_quantity", 0) or 0)
        unattributed = int(remediation.get("unattributed_active_buy_quantity", 0) or 0)
        broker_active = sale_attributed + pre_sale + unattributed
        if int(row.get("active_buy_volume", 0) or 0) != broker_active:
            raise ValueError(f"R19 dynamic broker active BUY inventory mismatch for {key}")
        row["sale_attributed_active_buy_quantity"] = sale_attributed
        row["pre_sale_active_buy_quantity"] = pre_sale
        row["unattributed_active_buy_quantity"] = unattributed
        row["unattributed_later_buy_quantity"] = int(
            remediation.get("unattributed_later_buy_quantity", 0) or 0
        )
        row["latest_recent_sale_date"] = remediation.get("sale_date")
        _clear_instrument_specific_path_context(row)

        if not terminal:
            dormant_decision = remediation.get("dormant_ladder_decision")
            if dormant_decision is not None:
                row["dormant_ladder_decision"] = copy.deepcopy(dormant_decision)
            else:
                row.pop("dormant_ladder_decision", None)
            remaining = int(remediation.get("remaining_open_quantity", 0) or 0)
            row["target_rebuild_quantity"] = remaining if remaining > 0 else None
            row["stages_percent_below_sold_marker"] = remediation.get(
                "recorded_stage_percentages_below_marker", "PERCENTAGE_NOT_SET"
            )
            row["stage_quantities"] = remediation.get("recorded_stage_quantities")
            row.pop("no_reentry_decision", None)
            row.pop("full_path_evidence", None)
            if remaining > 0:
                open_lot_count = sum(
                    _is_positive_integer(lot.get("remaining_open_quantity"))
                    for lot in remediation.get("sale_lots", [])
                    if isinstance(lot, dict)
                )
                instrument = str(row.get("instrument") or remediation.get("instrument") or "Instrument")
                closed = int(remediation.get("closed_no_reentry_quantity", 0) or 0)
                if dormant_ladder_valid:
                    if dormant_decision is not None:
                        reason, next_review = _independent_dormant_ladder_semantics(row)
                        row["coverage_reason"] = reason
                        row["exact_next_gate"] = next_review
                    row["buyback_coverage_state"] = "LADDER_DORMANT"
                    if not _quantified_ladder_is_valid(row):
                        raise ValueError(f"R19 dormant ladder does not exactly match dynamic coverage for {key}")
                    row["low_exposure_decision"] = "BUILD_REVIEW"
                    resolution = dict(row.get("economic_resolution") or {})
                    for field in (
                        "hold_revalidation_required",
                        "revalidation_reviewed_at",
                        "revalidation_due_by",
                        "revalidation_regular_session_limit",
                        "revalidation_calendar_basis",
                        "revalidation_status",
                        "economic_purpose",
                        "why_rebuild_is_currently_inferior",
                        "why_exit_is_currently_inferior",
                    ):
                        resolution.pop(field, None)
                    row["economic_resolution"] = {
                        **resolution,
                        "state": "BUILD_REVIEW",
                        "source": "CURRENT_QUANTIFIED_STOCK_SPECIFIC_LADDER",
                        "reason": row.get("coverage_reason"),
                        "next_review": row.get("exact_next_gate"),
                    }
                else:
                    row["buyback_coverage_state"] = "LADDER_GAP"
                    row["coverage_reason"] = (
                        f"{instrument}: R19 exact mixed-lot review attributes {sale_attributed} active BUY "
                        f"shares, records {closed} dated terminal closures, and leaves {remaining} unresolved "
                        f"shares across {open_lot_count} immutable sale lots. The residual has no supported "
                        "stock-specific percentage ladder."
                    )
            else:
                row["buyback_coverage_state"] = "LEDGER_ONLY"
                instrument = str(row.get("instrument") or remediation.get("instrument") or "Instrument")
                filled = int(remediation.get("later_filled_quantity", 0) or 0)
                closed = int(remediation.get("closed_no_reentry_quantity", 0) or 0)
                closure_unit = "share" if closed == 1 else "shares"
                row["coverage_reason"] = (
                    f"{instrument}: exact mixed-lot review reconciles the complete sold cycle with "
                    f"{filled} later filled shares, {sale_attributed} active sale-attributed BUY "
                    f"shares, and {closed} dated terminal-closure {closure_unit}; no sold-slice remainder "
                    "is open."
                )
                resolution = row.get("economic_resolution")
                if isinstance(resolution, dict):
                    current_next_review = str(resolution.get("next_review") or "").strip()
                    if current_next_review:
                        row["exact_next_gate"] = current_next_review
            continue

        decision = remediation.get("no_reentry_decision")
        if not isinstance(decision, dict):
            raise ValueError(f"R17 terminal remediation decision is missing for {key}")
        row.pop("dormant_ladder_decision", None)
        if sale_attributed != 0:
            raise ValueError(f"R17 terminal dynamic row has contradictory same-sale BUY inventory for {key}")
        reviewed_holding = decision.get("current_holding")
        if reviewed_holding is not None and int(row.get("live_holding", 0) or 0) != int(
            reviewed_holding
        ):
            raise ValueError(f"R17 terminal dynamic holding differs from the reviewed decision for {key}")

        expiry = str(decision.get("expires_at") or "")
        row["buyback_coverage_state"] = "LEDGER_ONLY"
        row["target_rebuild_quantity"] = None
        row["stages_percent_below_sold_marker"] = "PERCENTAGE_NOT_SET"
        row["stage_quantities"] = None
        row["no_reentry_decision"] = copy.deepcopy(decision)
        if isinstance(mixed_resolution, dict):
            row["mixed_lot_resolution"] = copy.deepcopy(mixed_resolution)
            row["partial_terminal_decisions"] = copy.deepcopy(
                remediation.get("partial_terminal_decisions", [])
            )
        row["coverage_reason"] = (
            "A current structured no-reentry decision closes only the exact unresolved "
            "sale-lot remainder while preserving all prior fills and immutable sale history."
        )
        row["exact_next_gate"] = (
            f"Revalidate the exact no-reentry decision no later than {expiry}; reopen the "
            "remaining sold slice if newer thesis, event, technical or complete-path evidence contradicts it."
        )
        row.pop("full_path_evidence", None)


def enrich_payload(
    payload: dict[str, Any],
    registry: dict[str, Any],
    *,
    generated_at: str,
    source_path: str,
    path_evidence: dict[str, Any] | None = None,
    path_source_path: str | None = None,
    remediation_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if payload.get("artifact") != "PORTFOLIO_BUYBACK_LIVE_COVERAGE":
        raise ValueError("input is not a live buyback coverage artifact")
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("input buyback coverage rows must be non-empty")

    result = dict(payload)
    registry_updated_at = registry.get("updated_at")
    enriched_rows = [
        classify_row(row, registry, registry_updated_at, generated_at)
        for row in rows
        if isinstance(row, dict)
    ]
    if len(enriched_rows) != len(rows):
        raise ValueError("input buyback coverage contains a non-object row")
    if remediation_payload is not None:
        apply_terminal_decisions_to_dynamic_rows(enriched_rows, remediation_payload)

    path_rows: dict[tuple[str, str, str], dict[str, Any]] | None = None
    if path_evidence is not None:
        if not path_source_path:
            raise ValueError("path_source_path is required with path_evidence")
        path_rows = _path_evidence_rows(
            path_evidence,
            path_source_path=path_source_path,
        )
        open_rows = {
            _row_key(row): row
            for row in enriched_rows
            if _is_positive_integer(row.get("target_rebuild_quantity"))
        }
        if set(open_rows) != set(path_rows):
            missing = sorted(set(open_rows) - set(path_rows))
            extra = sorted(set(path_rows) - set(open_rows))
            raise ValueError(
                f"R17 open-sale path rows do not match dynamic open rows; missing={missing}, extra={extra}"
            )
        for key, row in open_rows.items():
            evidence = path_rows[key]
            if row.get("target_rebuild_quantity") != evidence["remaining_open_quantity"]:
                raise ValueError(f"R17 open-sale path target quantity mismatch for {key}")
            if row.get("active_buy_volume", 0) != evidence["active_buy_quantity"]:
                raise ValueError(f"R17 path evidence active BUY quantity mismatch for {key}")
            if row.get("sale_attributed_active_buy_quantity", 0) != evidence[
                "sale_attributed_active_buy_quantity"
            ]:
                raise ValueError(f"R17 path evidence sale-attributed BUY quantity mismatch for {key}")
            if (row.get("current_protection_classification") == "NAMED_EXCEPTION") != evidence[
                "named_exception"
            ]:
                raise ValueError(f"R17 named-exception path flag mismatch for {key}")

            _clear_instrument_specific_path_context(row)
            row["full_path_evidence"] = evidence
            if evidence["crossed_8pct_review_alarm"] and not evidence["named_exception"]:
                context = _instrument_specific_path_context(row, evidence)
                row["buyback_coverage_state"] = "REPAIR_REQUIRED"
                row[PATH_CONTEXT_FIELD] = context
                row["coverage_reason"] = _path_reconciled_reason(context, named=False)
                row["exact_next_gate"] = context["exact_next_gate"]
                row["economic_resolution"] = {
                    **dict(row.get("economic_resolution") or {}),
                    PATH_CONTEXT_FIELD: copy.deepcopy(context),
                }
            elif evidence["crossed_8pct_review_alarm"]:
                context = _instrument_specific_path_context(row, evidence)
                row["buyback_coverage_state"] = "LADDER_GAP"
                row["low_exposure_decision"] = "NAMED_EXCEPTION"
                row[PATH_CONTEXT_FIELD] = context
                row["coverage_reason"] = _path_reconciled_reason(context, named=True)
                row["exact_next_gate"] = context["exact_next_gate"]
                row["economic_resolution"] = {
                    **dict(row.get("economic_resolution") or {}),
                    PATH_CONTEXT_FIELD: copy.deepcopy(context),
                }
            else:
                resolution = dict(row.get("economic_resolution") or {})
                resolution["source"] = "R17_COMPLETE_PATH_AND_POSITION_STRATEGY_RECONCILIATION"
                row["economic_resolution"] = resolution

    result["schema_version"] = max(int(payload.get("schema_version", 0) or 0), 9)
    result["generated_at"] = generated_at
    result["superseded"] = False
    result["supersedes"] = source_path
    result["rows"] = enriched_rows
    sources = list(payload.get("source_artifacts", []))
    for source in (source_path, ".avanza_position_strategy.json", path_source_path):
        if source is None:
            continue
        if source not in sources:
            sources.append(source)
    if remediation_payload is not None:
        terminal_source = (
            remediation_payload.get("terminal_decision_overlay", {}).get("source")
            if isinstance(remediation_payload.get("terminal_decision_overlay"), dict)
            else None
        )
        if terminal_source and terminal_source not in sources:
            sources.append(terminal_source)
    result["source_artifacts"] = sources
    result["economic_classification"] = {
        "authority": "LOCAL_REVIEW_ONLY",
        "classified_at": generated_at,
        "registry_updated_at": registry_updated_at,
        "contract": (
            "Sold-cycle recovery and current exposure intent are independent controls. "
            "A reviewed current core may coexist with an open recovery repair, but neither "
            "state can close or erase the other. Unsupported percentages and protection "
            "repairs remain fail-closed."
        ),
        "broker_mutation": False,
    }
    if path_rows is not None:
        result["path_evidence_contract"] = {
            "authority": "LOCAL_REVIEW_ONLY",
            "source": path_source_path,
            "source_generated_at": path_evidence.get("generated_at") if path_evidence else None,
            "open_row_count": len(path_rows),
            "review_alarm_percent": 8.0,
            "rebound_erases_crossing": False,
            "broker_mutation": False,
        }

    summary = dict(payload.get("summary", {}))
    buyback_counts = Counter(row["buyback_coverage_state"] for row in enriched_rows)
    low_counts = Counter(row["low_exposure_decision"] for row in enriched_rows)
    summary["buyback_coverage_state_counts"] = {
        state: buyback_counts.get(state, 0)
        for state in (
            "LADDER_ACTIVE",
            "LADDER_DORMANT",
            "LEDGER_ONLY",
            "LADDER_GAP",
            "REPAIR_REQUIRED",
            "NAMED_EXCEPTION",
        )
    }
    summary["low_exposure_decision_counts"] = {
        state: low_counts.get(state, 0)
        for state in (
            "BUILD_REVIEW",
            "INTENTIONAL_MARKER_OR_CORE_HOLD",
            "EXIT_OR_NO_REENTRY_REVIEW",
            "NAMED_EXCEPTION",
            "NON_STOP_ELIGIBLE",
            "REPAIR_REQUIRED",
        )
    }
    summary["economically_unresolved_rows"] = low_counts.get("REPAIR_REQUIRED", 0)
    summary["economically_resolved_rows"] = len(enriched_rows) - summary["economically_unresolved_rows"]
    summary["percentage_ladders_with_supported_stages"] = sum(
        isinstance(row.get("stages_percent_below_sold_marker"), list)
        for row in enriched_rows
    )
    summary["percentage_not_set_rows"] = sum(
        row.get("stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET"
        for row in enriched_rows
    )
    revalidation_counts = Counter(
        str(row.get("economic_resolution", {}).get("revalidation_status") or "")
        for row in enriched_rows
        if row.get("economic_resolution", {}).get("hold_revalidation_required") is True
    )
    summary["small_hold_revalidation_required_rows"] = sum(revalidation_counts.values())
    summary["small_hold_revalidation_status_counts"] = {
        status: revalidation_counts.get(status, 0)
        for status in ("CURRENT", "EXPIRED", "MISSING", "INVALID")
    }
    open_target_rows = [
        row for row in enriched_rows if _is_positive_integer(row.get("target_rebuild_quantity"))
    ]
    summary["full_history_open_rows"] = len(open_target_rows)
    summary["full_history_open_quantity"] = sum(
        int(row.get("target_rebuild_quantity", 0) or 0) for row in open_target_rows
    )
    if path_rows is not None:
        crossed_rows = [evidence for evidence in path_rows.values() if evidence["crossed_8pct_review_alarm"]]
        named_crossed_rows = [evidence for evidence in crossed_rows if evidence["named_exception"]]
        summary["full_path_evidence_rows"] = len(path_rows)
        summary["rows_crossing_8pct_review_alarm"] = len(crossed_rows)
        summary["repair_required_missed_path_rows"] = len(crossed_rows) - len(named_crossed_rows)
        summary["sold_cycle_repair_required_rows"] = summary[
            "repair_required_missed_path_rows"
        ]
        summary["named_exception_path_review_rows"] = len(named_crossed_rows)
        summary["rows_without_crossing_8pct_review_alarm"] = len(path_rows) - len(crossed_rows)
        summary["path_evidence_missing_rows"] = 0
    result["summary"] = summary

    blockers = [
        str(value)
        for value in payload.get("blockers", [])
        if "exact governed rows still need an evidence-backed economic" not in str(value)
        and "ordinary exact account rows crossed the 8 percent" not in str(value)
        and "named exact account rows crossed the 8 percent" not in str(value)
        and "open exact account rows remain below the 8 percent" not in str(value)
    ]
    unresolved = summary["economically_unresolved_rows"]
    below = int(summary.get("below_20000_sek_rows", 0) or 0)
    blockers.insert(
        1,
        f"{unresolved} exact governed rows still need an evidence-backed economic build, "
        f"hold or exit outcome; {below} current live positions are below 20,000 SEK.",
    )
    if path_rows is not None:
        blockers.insert(
            0,
            f"{summary['repair_required_missed_path_rows']} ordinary exact account rows crossed the 8 percent "
            "review alarm without qualifying exact-lot recovery and remain REPAIR_REQUIRED.",
        )
        blockers.insert(
            1,
            f"{summary['named_exception_path_review_rows']} named exact account rows crossed the 8 percent "
            "review alarm and remain separately blocked for fresh named review.",
        )
        blockers.insert(
            2,
            f"{summary['rows_without_crossing_8pct_review_alarm']} open exact account rows remain below the "
            "8 percent alarm but still lack a supported stock-specific percentage ladder or terminal decision.",
        )
    result["blockers"] = blockers
    return result


def enrich_remediation_payload(
    payload: dict[str, Any],
    path_evidence: dict[str, Any],
    *,
    generated_at: str,
    source_path: str,
    path_source_path: str,
) -> dict[str, Any]:
    """Attach the same complete-path evidence to the authoritative sale-lot ledger."""

    if payload.get("artifact") != "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE":
        raise ValueError("remediation input is not a sold-marker remediation artifact")
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("remediation rows must be non-empty")
    path_rows = _path_evidence_rows(path_evidence, path_source_path=path_source_path)
    open_rows = {
        _row_key(row): row
        for row in rows
        if isinstance(row, dict) and _is_positive_integer(row.get("remaining_open_quantity"))
    }
    if set(open_rows) != set(path_rows):
        missing = sorted(set(open_rows) - set(path_rows))
        extra = sorted(set(path_rows) - set(open_rows))
        raise ValueError(
            f"R17 path rows do not match remediation open rows; missing={missing}, extra={extra}"
        )

    result = dict(payload)
    enriched_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("remediation contains a non-object row")
        enriched = dict(row)
        key = _row_key(row)
        evidence = path_rows.get(key)
        if evidence is not None:
            if row.get("remaining_open_quantity") != evidence["remaining_open_quantity"]:
                raise ValueError(f"R17 remediation path quantity mismatch for {key}")
            enriched["full_path_evidence"] = evidence
            if evidence["crossed_8pct_review_alarm"] and evidence["named_exception"]:
                enriched["state"] = "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"
            elif evidence["crossed_8pct_review_alarm"]:
                enriched["state"] = "REPAIR_REQUIRED_MISSED_PATH"
            elif _remediation_dormant_ladder_is_valid(row):
                enriched["state"] = "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
                decision = row.get("dormant_ladder_decision")
                if isinstance(decision, dict):
                    enriched["next_gate"] = str(decision.get("next_review") or "").strip()
            else:
                enriched["state"] = "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET"
        enriched_rows.append(enriched)

    result["schema_version"] = max(int(payload.get("schema_version", 0) or 0), 4)
    result["generated_at"] = generated_at
    result["verified_at"] = generated_at
    result["path_snapshot_at"] = str(path_evidence.get("generated_at") or generated_at)
    result["status"] = "ACTIVE_REPAIR_REQUIRED"
    result["superseded"] = False
    result["supersedes"] = source_path
    result["rows"] = enriched_rows
    sources = list(payload.get("sources", []))
    for source in (source_path, path_source_path):
        if source not in sources:
            sources.append(source)
    result["sources"] = sources
    result["path_evidence_contract"] = {
        "authority": "LOCAL_REVIEW_ONLY",
        "source": path_source_path,
        "source_generated_at": path_evidence.get("generated_at"),
        "open_row_count": len(path_rows),
        "review_alarm_percent": 8.0,
        "rebound_erases_crossing": False,
        "broker_mutation": False,
    }

    summary = _remediation_summary(enriched_rows, payload.get("summary"))
    result["summary"] = summary
    result["conclusion"] = _remediation_conclusion(summary)

    repair_rows = [row for row in enriched_rows if str(row.get("state") or "").startswith("REPAIR_REQUIRED")]
    named_path_rows = [
        row for row in enriched_rows if row.get("state") == "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"
    ]

    verification = dict(payload.get("verification", {}))
    for tenant in (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__SECONDARY_TENANT__")):
        proof = dict(verification.get(tenant, {}))
        proof["sold_cycle_repair_orderbook_ids"] = sorted(
            str(row.get("orderbook_id"))
            for row in repair_rows
            if row.get("tenant_session_id") == tenant
        )
        proof["named_path_review_orderbook_ids"] = sorted(
            str(row.get("orderbook_id"))
            for row in named_path_rows
            if row.get("tenant_session_id") == tenant
        )
        verification[tenant] = proof
    result["verification"] = verification
    return result


def _posted_delta_json_sha256(value: Any) -> str:
    """Hash one posted-delta contract value without the repository file newline."""

    encoded = json.dumps(
        value,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def deterministic_posted_sale_lot_id(row: dict[str, Any]) -> str:
    """Derive the schema-v2 lot identity from the complete broker identity."""

    identity = [
        str(row.get("tenant_session_id") or ""),
        str(row.get("account_id") or ""),
        str(row.get("orderbook_id") or ""),
        str(row.get("transaction_id") or ""),
    ]
    return f"posted-sale-lot-{_posted_delta_json_sha256(identity)[:32]}"


def _posted_delta_aware_timestamp(value: Any, label: str) -> datetime:
    text = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO-8601 timestamp: {text!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware: {text!r}")
    return parsed


def _posted_sale_date_only_bounds(raw: Any, evidence: Any) -> tuple[datetime, datetime]:
    """Validate a broker reporting day; bounds never assert an execution instant."""
    if not isinstance(evidence, dict) or set(evidence) != {
        "schema_version", "raw_date", "reporting_timezone", "timezone_basis",
        "day_start_inclusive", "day_end_exclusive",
    } or type(evidence.get("schema_version")) is not int or evidence.get("schema_version") != 1:
        raise ValueError("date-only sale evidence schema is invalid")
    day = str(evidence.get("raw_date") or "")
    if raw not in (day, day + "T00:00:00") or len(day) != 10:
        raise ValueError("date-only raw broker date differs")
    if evidence.get("timezone_basis") != "AUTHENTICATED_BROKER_REPORTING_TIMEZONE":
        raise ValueError("date-only reporting timezone evidence is missing")
    try:
        zone = ZoneInfo(str(evidence["reporting_timezone"]))
        lower = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=zone)
        upper = lower + timedelta(days=1)
    except (ValueError, KeyError) as exc:
        raise ValueError("date-only reporting day or timezone is invalid") from exc
    if day != lower.strftime("%Y-%m-%d") or (
        evidence.get("day_start_inclusive") != lower.isoformat()
        or evidence.get("day_end_exclusive") != upper.isoformat()
    ):
        raise ValueError("date-only day bounds are invalid")
    return lower, upper


def _posted_delta_nonnegative_decimal(value: Any, label: str) -> Decimal:
    quantity = _exact_decimal(value)
    if not quantity.is_finite() or quantity < 0:
        raise ValueError(f"{label} must be a nonnegative finite Decimal")
    return quantity


def _posted_delta_recovery_content(
    state: dict[str, Any], *, include_terminal_closures: bool = True
) -> dict[str, Any]:
    content = {name: state[name] for name in POSTED_SALE_RECOVERY_ARRAYS}
    if include_terminal_closures:
        content["terminal_closures"] = state.get("terminal_closures", [])
    return content


def _posted_delta_manifest_content(manifest: dict[str, Any]) -> dict[str, Any]:
    content = copy.deepcopy(manifest)
    hashes = content.get("source_hashes")
    if isinstance(hashes, dict):
        hashes.pop("manifest_content_sha256", None)
    return content


def _posted_delta_schema_two_referenced_receipt_ids(
    manifest: dict[str, Any],
) -> set[str]:
    """Return exact semantic receipt references and reject reference padding."""

    referenced: set[str] = set()
    for index, row in enumerate(manifest.get("posted_sale_rows", [])):
        if not isinstance(row, dict):
            raise ValueError(f"posted sale row is not an object: {index}")
        expected = {
            str(value)
            for value in (
                row.get("native_sale_receipt_id"),
                row.get("native_active_parent_receipt_id"),
            )
            if str(value or "")
        }
        proof = row.get("provisional_replacement_proof")
        if isinstance(proof, dict) and str(proof.get("evidence_receipt_id") or ""):
            expected.add(str(proof["evidence_receipt_id"]))
        closures = row.get("terminal_closures", [])
        if not isinstance(closures, list) or any(
            not isinstance(closure, dict) for closure in closures
        ):
            raise ValueError(f"terminal closure receipt references are invalid: {index}")
        expected.update(
            str(closure.get("evidence_receipt_id"))
            for closure in closures
            if str(closure.get("evidence_receipt_id") or "")
        )
        declared = row.get("source_receipt_ids")
        if (
            not isinstance(declared, list)
            or len(declared) != len(expected)
            or {str(value) for value in declared} != expected
        ):
            raise ValueError(f"posted sale semantic receipt references are invalid: {index}")
        referenced.update(expected)

    for index, transition in enumerate(
        manifest.get("active_to_fill_transitions", [])
    ):
        if not isinstance(transition, dict):
            raise ValueError(f"active-to-fill transition is not an object: {index}")
        expected = {
            str(value)
            for value in (
                transition.get("active_parent_before_receipt_id"),
                transition.get("fill_receipt_id"),
            )
            if str(value or "")
        }
        lifecycle = transition.get("source_lifecycle_after")
        if isinstance(lifecycle, dict) and str(
            lifecycle.get("active_parent_after_receipt_id") or ""
        ):
            expected.add(str(lifecycle["active_parent_after_receipt_id"]))
        declared = transition.get("source_receipt_ids")
        if (
            not isinstance(declared, list)
            or len(declared) != len(expected)
            or {str(value) for value in declared} != expected
        ):
            raise ValueError(
                f"active-to-fill semantic receipt references are invalid: {index}"
            )
        referenced.update(expected)
    return referenced


def _posted_delta_mapping_key(row: dict[str, Any]) -> tuple[str, str, str]:
    orderbook_id = str(row.get("orderbook_id") or "")
    native_identity = orderbook_id or (
        f"isin:{row['isin']}" if str(row.get("isin") or "") else ""
    )
    return (
        str(row.get("tenant_session_id") or ""),
        str(row.get("account_id") or ""),
        native_identity,
    )


def _posted_delta_exact_row_replay(
    existing: dict[str, Any], row: dict[str, Any]
) -> bool:
    return existing.get("posted_sale_manifest_row_sha256") == _posted_delta_json_sha256(
        row
    )


def merge_posted_sale_delta_manifest(
    state: dict[str, Any],
    manifest: dict[str, Any],
    *,
    corporate_action_resolution: dict[str, Any] | None = None,
    evaluation_time: str | None = None,
    verified_source_artifacts: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Merge a verified posted-sale snapshot without mutating ``state``.

    Schema 1 is the compatibility contract exercised by the generalized
    regression suite. Schema 2 adds full recovery-state and source-receipt
    binding, deterministic lot IDs, corporate-action normalization proof, and
    provisional replacement proof.
    """

    if manifest.get("artifact") != POSTED_SALE_DELTA_ARTIFACT:
        raise ValueError("posted sale delta manifest artifact is invalid")
    schema_version = manifest.get("schema_version")
    if schema_version not in POSTED_SALE_DELTA_SCHEMA_VERSIONS:
        raise ValueError("posted sale delta manifest schema version is invalid")
    authority = manifest.get("authority")
    if not isinstance(authority, dict) or any(
        authority.get(field) is not False
        for field in ("trade_authority", "broker_mutation", "paper_mutation")
    ):
        raise ValueError("posted sale delta manifest must be read-only")
    if schema_version == 2 and authority.get("tracked_repository_mutation") is not False:
        raise ValueError("posted sale delta manifest must forbid repository mutation")

    generated_at = _posted_delta_aware_timestamp(
        manifest.get("generated_at"), "posted sale delta generated_at"
    )
    evaluated_at = _posted_delta_aware_timestamp(
        evaluation_time or datetime.now(STOCKHOLM).isoformat(timespec="seconds"),
        "posted sale delta evaluation_time",
    )
    observed_at = generated_at
    if schema_version == 2:
        observed_at = _posted_delta_aware_timestamp(
            manifest.get("observed_at"), "posted sale delta observed_at"
        )
        if (
            generated_at > observed_at
            or observed_at > evaluated_at
            or evaluated_at - generated_at > POSTED_SALE_MANIFEST_MAX_AGE
            or evaluated_at - observed_at > POSTED_SALE_MANIFEST_MAX_AGE
        ):
            raise ValueError("posted sale delta observation is stale or chronological invalid")
    posted_rows = manifest.get("posted_sale_rows")
    transitions = manifest.get("active_to_fill_transitions", [])
    declared_hashes = manifest.get("source_hashes")
    if not isinstance(posted_rows, list) or not isinstance(transitions, list):
        raise ValueError("posted sale rows and active-to-fill transitions must be arrays")
    if not isinstance(declared_hashes, dict):
        raise ValueError("posted sale delta source hashes are missing")
    required_hashes = {
        "base_sale_transaction_id_set_sha256",
        "posted_sale_rows_sha256",
        "active_to_fill_transitions_sha256",
    }
    if schema_version == 2:
        required_hashes.update(
            {
                "base_recovery_content_sha256",
                "manifest_content_sha256",
                "source_receipts_sha256",
            }
        )
    missing_hashes = sorted(required_hashes.difference(declared_hashes))
    if missing_hashes:
        raise ValueError(
            "posted sale delta source hashes are incomplete: " + ", ".join(missing_hashes)
        )
    if _posted_delta_json_sha256(posted_rows) != declared_hashes[
        "posted_sale_rows_sha256"
    ]:
        raise ValueError("posted sale rows hash mismatch")
    if _posted_delta_json_sha256(transitions) != declared_hashes[
        "active_to_fill_transitions_sha256"
    ]:
        raise ValueError("active to fill transitions hash mismatch")

    source_receipts = manifest.get("source_receipts", [])
    receipt_ids: set[str] = set()
    receipt_by_id: dict[str, dict[str, Any]] = {}
    if schema_version == 2:
        if manifest.get("trust_boundary") != POSTED_SALE_TRUST_BOUNDARY:
            raise ValueError("posted sale delta trust boundary is invalid")
        capture_runtime_id = str(manifest.get("capture_runtime_id") or "")
        if not capture_runtime_id:
            raise ValueError("posted sale delta capture runtime is missing")
        declared_freshness = manifest.get("freshness_max_seconds")
        if declared_freshness not in (None, int(POSTED_SALE_RECEIPT_MAX_AGE.total_seconds())):
            raise ValueError("posted sale delta cannot override contract freshness")
        if not isinstance(source_receipts, list) or bool(source_receipts) != bool(
            posted_rows or transitions
        ):
            raise ValueError(
                "posted sale delta rows, transitions, and receipts emptiness is inconsistent"
            )
        if _posted_delta_json_sha256(source_receipts) != declared_hashes[
            "source_receipts_sha256"
        ]:
            raise ValueError("posted sale delta source receipt hash mismatch")
        if _posted_delta_json_sha256(
            _posted_delta_manifest_content(manifest)
        ) != declared_hashes["manifest_content_sha256"]:
            raise ValueError("posted sale delta manifest content hash mismatch")
        for receipt in source_receipts:
            if not isinstance(receipt, dict):
                raise ValueError("posted sale delta source receipt is not an object")
            receipt_id = str(receipt.get("receipt_id") or "")
            receipt_sha256 = str(receipt.get("sha256") or "")
            receipt_role = str(receipt.get("role") or "")
            if (
                not receipt_id
                or receipt_id in receipt_ids
                or receipt_role not in POSTED_SALE_RECEIPT_ROLES
                or not str(receipt.get("source_artifact") or "")
                or len(receipt_sha256) != 64
                or any(character not in "0123456789abcdef" for character in receipt_sha256)
                ):
                raise ValueError("posted sale delta source receipt identity or hash is invalid")
            binding = (verified_source_artifacts or {}).get(receipt_id)
            if (
                not isinstance(binding, dict)
                or binding.get("source_file_sha256")
                != str(receipt.get("source_file_sha256") or "")
                or binding.get("source_row_sha256")
                != str(receipt.get("source_row_sha256") or "")
                or not str(binding.get("source_path") or "")
                or not isinstance(binding.get("immutable_receipt"), dict)
                or not isinstance(binding.get("source_artifact_copy"), dict)
                or not str(binding.get("source_artifact_bytes_base64") or "")
            ):
                raise ValueError(
                    f"source receipt independent artifact binding is invalid: {receipt_id}"
                )
            immutable_receipt = binding["immutable_receipt"]
            source_artifact_copy = binding["source_artifact_copy"]
            try:
                source_artifact_bytes = base64.b64decode(
                    binding["source_artifact_bytes_base64"], validate=True
                )
            except Exception as exc:
                raise ValueError(
                    f"source receipt immutable artifact bytes are invalid: {receipt_id}"
                ) from exc
            immutable_expected = {
                "receipt_id": receipt_id,
                "role": receipt_role,
                "source_artifact": str(receipt.get("source_artifact") or ""),
                "generated_at": receipt.get("generated_at"),
                "observed_at": receipt.get("observed_at"),
                "payload": receipt.get("payload"),
            }
            if (
                immutable_receipt != immutable_expected
                or _posted_delta_json_sha256(immutable_receipt)
                != str(receipt.get("source_row_sha256") or "")
                or hashlib.sha256(source_artifact_bytes).hexdigest()
                != str(receipt.get("source_file_sha256") or "")
                or json.loads(source_artifact_bytes) != source_artifact_copy
                or source_artifact_copy.get("snapshot_identity")
                != receipt.get("source_snapshot_identity")
                or source_artifact_copy.get("trust_boundary")
                != POSTED_SALE_TRUST_BOUNDARY
                or (
                    receipt_role
                    in {"NATIVE_ACTIVE_PARENT_BEFORE", "NATIVE_ACTIVE_PARENT_AFTER"}
                    and receipt.get("source_snapshot_identity", {}).get(
                        "runtime_instance_id"
                    )
                    != capture_runtime_id
                )
                or sum(
                    row == immutable_receipt
                    for row in source_artifact_copy.get("rows", [])
                    if isinstance(row, dict)
                )
                != 1
            ):
                raise ValueError(
                    f"source receipt immutable timestamp envelope mismatch: {receipt_id}"
                )
            receipt_time = _posted_delta_aware_timestamp(
                receipt.get("generated_at"), f"source receipt {receipt_id} generated_at"
            )
            receipt_observed_at = _posted_delta_aware_timestamp(
                receipt.get("observed_at"),
                f"source receipt {receipt_id} observed_at",
            )
            if receipt_time > receipt_observed_at or receipt_observed_at > evaluated_at:
                raise ValueError(
                    f"source receipt chronology is invalid: {receipt_id}"
                )
            if (
                evaluated_at - receipt_time > POSTED_SALE_RECEIPT_MAX_AGE
                or evaluated_at - receipt_observed_at > POSTED_SALE_RECEIPT_MAX_AGE
            ):
                raise ValueError(f"source receipt is stale: {receipt_id}")
            if not isinstance(receipt.get("payload"), dict):
                raise ValueError(f"source receipt payload is not an object: {receipt_id}")
            if "payload" not in receipt or _posted_delta_json_sha256(
                receipt["payload"]
            ) != receipt_sha256:
                raise ValueError(
                    f"posted sale delta source receipt payload hash mismatch: {receipt_id}"
                )
            receipt_ids.add(receipt_id)
            receipt_by_id[receipt_id] = receipt

    def require_native_receipt(
        receipt_id: Any,
        role: str,
        expected: dict[str, Any],
        label: str,
    ) -> dict[str, Any]:
        identity = str(receipt_id or "")
        receipt = receipt_by_id.get(identity)
        if receipt is None or receipt.get("role") != role:
            raise ValueError(f"{label} receipt role is invalid: {identity}")
        payload = receipt["payload"]
        for field, value in expected.items():
            observed = payload.get(field)
            matches = (
                type(observed) is bool and observed is value if type(value) is bool
                else isinstance(observed, dict) and observed == value if isinstance(value, dict)
                else str(observed or "") == str(value)
            )
            if not matches:
                raise ValueError(
                    f"{label} receipt field mismatch for {field}: {identity}"
                )
        return receipt

    required_state_arrays = (
        "source_identity_to_lineage_map",
        "effective_lineages",
        *POSTED_SALE_RECOVERY_ARRAYS,
    )
    for name in required_state_arrays:
        if not isinstance(state.get(name), list):
            raise ValueError(f"posted sale delta state array is missing: {name}")
    snapshot = copy.deepcopy(state)
    if "terminal_closures" not in snapshot:
        snapshot["terminal_closures"] = []
    if not isinstance(snapshot["terminal_closures"], list):
        raise ValueError("posted sale delta terminal_closures must be an array")
    mappings = snapshot["source_identity_to_lineage_map"]
    lineages = snapshot["effective_lineages"]
    lots = snapshot["immutable_sale_lots"]

    def unique_index(rows: list[dict[str, Any]], field: str, label: str) -> dict[str, dict[str, Any]]:
        index: dict[str, dict[str, Any]] = {}
        for item in rows:
            if not isinstance(item, dict):
                raise ValueError(f"{label} contains a non-object row")
            identity = str(item.get(field) or "")
            if not identity or identity in index:
                raise ValueError(f"{label} identity is missing or duplicated: {identity}")
            index[identity] = item
        return index

    lineage_by_id = unique_index(lineages, "effective_lineage_id", "lineage")
    mapping_by_source = unique_index(
        mappings, "source_identity_id", "source identity mapping"
    )
    mapping_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for mapping in mappings:
        key = _posted_delta_mapping_key(mapping)
        if not all(key) or key in mapping_by_key:
            raise ValueError(f"source identity mapping full identity is duplicated: {key}")
        mapping_by_key[key] = mapping
    lot_by_transaction = unique_index(lots, "sale_transaction_id", "sale transaction")
    lot_by_id = unique_index(lots, "sale_lot_id", "sale lot")
    active_source_by_id = unique_index(
        snapshot["active_recovery_sources"],
        "active_recovery_source_id",
        "active recovery source",
    )
    active_allocation_by_id = unique_index(
        snapshot["active_recovery_allocations"],
        "allocation_id",
        "active recovery allocation",
    )
    buy_source_by_id = unique_index(
        snapshot["buy_sources"], "buy_transaction_id", "buy source"
    )
    fill_allocation_by_id = unique_index(
        snapshot["qualifying_fill_allocations"],
        "allocation_id",
        "qualifying fill allocation",
    )
    terminal_closure_by_id = unique_index(
        snapshot["terminal_closures"], "closure_id", "terminal closure"
    )

    posted_transaction_ids = [
        str(row.get("transaction_id") or "")
        for row in posted_rows
        if isinstance(row, dict)
    ]
    duplicate_transactions = sorted(
        transaction_id
        for transaction_id, count in Counter(posted_transaction_ids).items()
        if transaction_id and count > 1
    )
    if duplicate_transactions:
        raise ValueError(
            f"duplicate posted sale transaction: {duplicate_transactions[0]}"
        )
    replay_transaction_ids = set(posted_transaction_ids).intersection(
        lot_by_transaction
    )
    base_transaction_ids = sorted(
        transaction_id
        for transaction_id in lot_by_transaction
        if transaction_id not in replay_transaction_ids
    )
    if _posted_delta_json_sha256(base_transaction_ids) != declared_hashes[
        "base_sale_transaction_id_set_sha256"
    ]:
        raise ValueError("base sale transaction id set hash mismatch")

    prior_verification = snapshot.get("posted_sale_delta_verification")
    current_result_hash = _posted_delta_json_sha256(
        _posted_delta_recovery_content(
            snapshot, include_terminal_closures=schema_version == 2
        )
    )
    if (
        isinstance(prior_verification, dict)
        and prior_verification.get("source_hashes") == declared_hashes
        and prior_verification.get("result_content_sha256") != current_result_hash
    ):
        raise ValueError("canonical recovery state changed after posted sale delta receipt")
    if schema_version == 2:
        prior_exact_receipt = (
            isinstance(prior_verification, dict)
            and prior_verification.get("manifest_content_sha256")
            == declared_hashes["manifest_content_sha256"]
            and prior_verification.get("result_content_sha256") == current_result_hash
        )
        observed_base_recovery_hash = (
            str(prior_verification.get("base_recovery_content_sha256"))
            if prior_exact_receipt
            else current_result_hash
        )
        if observed_base_recovery_hash != declared_hashes[
            "base_recovery_content_sha256"
        ]:
            raise ValueError("base recovery content hash mismatch")

    corporate_proofs: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    if corporate_action_resolution is not None:
        for proof in corporate_action_resolution.get("normalization_proofs", []):
            if not isinstance(proof, dict):
                continue
            proof_key = (
                *_posted_delta_mapping_key(proof),
                str(proof.get("resolution_id") or ""),
                str(proof.get("applicable_transaction_id") or ""),
            )
            if proof_key in corporate_proofs:
                raise ValueError(
                    f"corporate-action normalization proof key is duplicated: {proof_key}"
                )
            corporate_proofs[proof_key] = proof

    planned_rows: list[dict[str, Any]] = []
    already_present_sale_count = 0
    planned_lot_ids: set[str] = set()
    planned_active_sources: dict[str, dict[str, Any]] = {}
    planned_active_allocation_ids: set[str] = set()
    planned_terminal_closure_ids: set[str] = set()
    for row in posted_rows:
        if not isinstance(row, dict):
            raise ValueError("posted sale rows contain a non-object row")
        transaction_id = str(row.get("transaction_id") or "")
        key = _posted_delta_mapping_key(row)
        source_identity_id = str(row.get("source_identity_id") or "")
        lineage_id = str(row.get("effective_lineage_id") or "")
        if not transaction_id or not all(key):
            raise ValueError("posted sale row full identity is incomplete")
        lineage = lineage_by_id.get(lineage_id)
        if lineage is None:
            raise ValueError(f"unknown lineage: {lineage_id}")
        mapping = mapping_by_key.get(key)
        if (
            mapping is None
            or str(mapping.get("source_identity_id") or "") != source_identity_id
            or mapping_by_source.get(source_identity_id) is not mapping
            or str(mapping.get("effective_lineage_id") or "") != lineage_id
        ):
            raise ValueError(f"posted sale full identity mismatch: {transaction_id}")
        if source_identity_id not in lineage.get("source_identity_ids", []):
            raise ValueError(f"lineage source membership mismatch: {transaction_id}")
        if str(row.get("side") or "").upper() != "SELL":
            raise ValueError(f"posted sale side is not SELL: {transaction_id}")
        date_only = row.get("trade_timestamp_precision") == "BROKER_DATE_ONLY"
        if row.get("trade_timestamp_precision") not in (None, "EXACT", "BROKER_DATE_ONLY"):
            raise ValueError("posted sale timestamp precision is invalid")
        if date_only:
            if schema_version != 2:
                raise ValueError("date-only sale requires authenticated schema two")
            sale_timestamp, sale_day_end = _posted_sale_date_only_bounds(
                row.get("trade_timestamp"), row.get("date_only_evidence")
            )
            if any(row.get(field) is not None for field in ("sequence", "sale_sequence", "execution_sequence")):
                raise ValueError("date-only sale cannot assert execution sequence")
        else:
            if "date_only_evidence" in row:
                raise ValueError("date-only evidence cannot lose precision")
            sale_timestamp = _posted_delta_aware_timestamp(
                row.get("trade_timestamp"), f"posted sale {transaction_id} trade_timestamp"
            )
            sale_day_end = sale_timestamp
        if sale_day_end > observed_at:
            raise ValueError(f"posted sale chronology is invalid: {transaction_id}")
        sold = _posted_delta_nonnegative_decimal(
            row.get("sold_quantity_exact"), f"posted sale {transaction_id} sold quantity"
        )
        filled = _posted_delta_nonnegative_decimal(
            row.get("qualifying_filled_quantity_exact"),
            f"posted sale {transaction_id} filled quantity",
        )
        active = _posted_delta_nonnegative_decimal(
            row.get("active_recovery_quantity_exact"),
            f"posted sale {transaction_id} active quantity",
        )
        terminal = _posted_delta_nonnegative_decimal(
            row.get("terminal_closure_quantity_exact"),
            f"posted sale {transaction_id} terminal quantity",
        )
        remaining = _posted_delta_nonnegative_decimal(
            row.get("remaining_open_quantity_exact"),
            f"posted sale {transaction_id} remaining quantity",
        )
        factor = _exact_decimal(row.get("quantity_normalization_factor_exact", 1))
        raw_sold = _posted_delta_nonnegative_decimal(
            row.get("raw_sold_quantity_exact", sold),
            f"posted sale {transaction_id} raw sold quantity",
        )
        if sold <= 0 or factor <= 0 or sold != raw_sold * factor:
            raise ValueError(f"normalization parity failed: {transaction_id}")
        if sold != filled + active + terminal + remaining:
            raise ValueError(f"quantity parity failed: {transaction_id}")
        if date_only and (filled != 0 or active != 0 or terminal != 0 or remaining != sold
                          or row.get("terminal_closures", []) != []):
            raise ValueError("date-only sale must remain fully unresolved without credit")
        if filled != 0:
            raise ValueError(
                f"new posted sale fill credit requires an active-to-fill transition: {transaction_id}"
            )
        if schema_version == 2:
            normalization = row.get("corporate_action_normalization_proof")
            resolution_id = (
                str(normalization.get("resolution_id") or "")
                if isinstance(normalization, dict)
                else ""
            )
            proof = corporate_proofs.get((*key, resolution_id, transaction_id))
            overlapping_proofs: list[dict[str, Any]] = []
            for candidate_key, candidate in corporate_proofs.items():
                if candidate_key[:3] != key or candidate_key[4] != transaction_id:
                    continue
                candidate_resolution = str(candidate.get("resolution_id") or "")
                candidate_from = _posted_delta_aware_timestamp(
                    candidate.get("effective_from"),
                    f"normalization proof {candidate_resolution} effective_from",
                )
                candidate_to = _posted_delta_aware_timestamp(
                    candidate.get("effective_to"),
                    f"normalization proof {candidate_resolution} effective_to",
                )
                candidate_at = _posted_delta_aware_timestamp(
                    candidate.get("effective_at"),
                    f"normalization proof {candidate_resolution} effective_at",
                )
                if (candidate_from < sale_day_end and candidate_to >= sale_timestamp
                    if date_only else candidate_from <= sale_timestamp <= candidate_to) and candidate_at <= sale_day_end:
                    overlapping_proofs.append(candidate)
            if (
                corporate_action_resolution is None
                or corporate_action_resolution.get("artifact")
                != "PORTFOLIO_R132_CORPORATE_ACTION_LINEAGE_RESOLUTION"
                or proof is None
                or proof.get("authoritative") is not True
                or str(proof.get("effective_lineage_id") or "") != lineage_id
                or str(proof.get("applicable_transaction_id") or "")
                != transaction_id
                or _exact_decimal(proof.get("quantity_normalization_factor_exact"))
                != factor
                or not overlapping_proofs
                or any(
                    candidate.get("authoritative") is not True
                    or str(candidate.get("effective_lineage_id") or "") != lineage_id
                    or _exact_decimal(
                        candidate.get("quantity_normalization_factor_exact")
                    )
                    != factor
                    for candidate in overlapping_proofs
                )
            ):
                raise ValueError(
                    f"authoritative normalization proof is missing or conflicting: {transaction_id}"
                )
            effective_from = _posted_delta_aware_timestamp(
                proof.get("effective_from"),
                f"normalization proof {resolution_id} effective_from",
            )
            effective_to = _posted_delta_aware_timestamp(
                proof.get("effective_to"),
                f"normalization proof {resolution_id} effective_to",
            )
            effective_at = _posted_delta_aware_timestamp(
                proof.get("effective_at"),
                f"normalization proof {resolution_id} effective_at",
            )
            if not (
                effective_from <= sale_timestamp <= effective_to
                and (not date_only or sale_day_end <= effective_to)
                and effective_at <= sale_timestamp
            ):
                raise ValueError(
                    f"normalization proof is not applicable: {transaction_id}"
                )
        elif factor != 1:
            raise ValueError(
                f"schema-one normalization factor is unsupported: {transaction_id}"
            )

        lot_id = str(row.get("canonical_lot_id") or "")
        if schema_version == 2 and lot_id != deterministic_posted_sale_lot_id(row):
            raise ValueError(f"posted sale lot identity is not deterministic: {transaction_id}")
        if not lot_id or lot_id in planned_lot_ids:
            raise ValueError(f"posted sale lot identity is missing or duplicated: {lot_id}")
        planned_lot_ids.add(lot_id)
        receipt_references = row.get("source_receipt_ids", [])
        if schema_version == 2 and (
            not isinstance(receipt_references, list)
            or not receipt_references
            or not set(map(str, receipt_references)).issubset(receipt_ids)
        ):
            raise ValueError(f"posted sale source receipt binding is invalid: {transaction_id}")
        provisional_identity = str(row.get("replaces_provisional_identity") or "")
        if schema_version == 2 and provisional_identity:
            proof = row.get("provisional_replacement_proof")
            provisional_memberships = sorted(
                {
                    *(value for value in lot_by_id if value == provisional_identity),
                    *(
                        value
                        for value in lot_by_transaction
                        if value == provisional_identity
                    ),
                    *(
                        str(value)
                        for lineage_row in lineages
                        for value in lineage_row.get("sale_lot_ids", [])
                        if str(value) == provisional_identity
                    ),
                }
            )
            if (
                not isinstance(proof, dict)
                or str(proof.get("provisional_identity") or "") != provisional_identity
                or _posted_delta_mapping_key(proof) != key
                or str(proof.get("transaction_id") or "") != transaction_id
                or str(proof.get("evidence_receipt_id") or "") not in receipt_ids
                or proof.get("membership_action") != "ASSERT_ABSENT"
                or str(proof.get("membership_set_sha256") or "")
                != _posted_delta_json_sha256(provisional_memberships)
            ):
                raise ValueError(
                    f"provisional replacement proof is invalid: {transaction_id}"
                )
            if provisional_memberships:
                raise ValueError(
                    f"provisional identity still coexists with canonical membership: {provisional_identity}"
                )

        sale_sequence = None
        active_sequence = None
        active_source_quantity = active
        if schema_version == 2:
            sale_receipt = require_native_receipt(
                row.get("native_sale_receipt_id"),
                "NATIVE_POSTED_SALE",
                {
                    "tenant_session_id": key[0],
                    "account_id": key[1],
                    "orderbook_id": key[2],
                    "transaction_id": transaction_id,
                    "side": "SELL",
                    "status": "POSTED",
                    "quantity_exact": _exact_text(raw_sold),
                    "trade_timestamp": row["trade_timestamp"],
                    **({"trade_timestamp_precision": "BROKER_DATE_ONLY",
                        "date_only_evidence": row["date_only_evidence"],
                        "intraday": False, "cancelled": False} if date_only else {}),
                },
                f"posted sale {transaction_id}",
            )
            sale_sequence = sale_receipt["payload"].get("sequence")
            if date_only:
                if sale_sequence is not None or sale_receipt["payload"].get("execution_sequence") is not None:
                    raise ValueError("date-only native sale cannot assert execution sequence")
            elif not isinstance(sale_sequence, int) or isinstance(sale_sequence, bool):
                raise ValueError(f"posted sale sequence proof is invalid: {transaction_id}")
            if active > 0:
                active_receipt = require_native_receipt(
                    row.get("native_active_parent_receipt_id"),
                    "NATIVE_ACTIVE_PARENT_BEFORE",
                    {
                        "tenant_session_id": key[0],
                        "account_id": key[1],
                        "orderbook_id": key[2],
                        "active_recovery_source_id": row.get(
                            "active_recovery_source_id"
                        ),
                        "side": "BUY",
                    },
                    f"posted sale {transaction_id} active parent",
                )
                active_payload = active_receipt["payload"]
                if active_payload.get("status") not in {"ACTIVE", "PARTIALLY_FILLED"}:
                    raise ValueError(
                        f"posted sale active parent status is invalid: {transaction_id}"
                    )
                active_source_quantity = _posted_delta_nonnegative_decimal(
                    active_payload.get("remaining_quantity_exact"),
                    f"posted sale {transaction_id} active parent remaining quantity",
                )
                order_quantity = _posted_delta_nonnegative_decimal(
                    active_payload.get("order_quantity_exact"),
                    f"posted sale {transaction_id} active parent order quantity",
                )
                if active_source_quantity < active or order_quantity < active_source_quantity:
                    raise ValueError(
                        f"posted sale active parent quantity is invalid: {transaction_id}"
                    )
                valid_until = _posted_delta_aware_timestamp(
                    active_payload.get("valid_until"),
                    f"posted sale {transaction_id} active parent valid_until",
                )
                if valid_until < evaluated_at:
                    raise ValueError(
                        f"posted sale active parent is expired: {transaction_id}"
                    )
                child_order_id = str(row.get("native_child_order_id") or "")
                if (
                    str(active_payload.get("parent_order_id") or "")
                    != str(row.get("active_recovery_source_id") or "")
                    or not child_order_id
                    or child_order_id
                    not in [str(value) for value in active_payload.get("child_order_ids", [])]
                ):
                    raise ValueError(
                        f"posted sale active parent-child proof is invalid: {transaction_id}"
                    )
                active_sequence = active_payload.get("sequence")
                if (
                    not isinstance(active_sequence, int)
                    or isinstance(active_sequence, bool)
                    or active_sequence <= sale_sequence
                ):
                    raise ValueError(
                        f"posted sale active sequence proof is invalid: {transaction_id}"
                    )

        row_terminal_closures = row.get("terminal_closures", [])
        if not isinstance(row_terminal_closures, list):
            raise ValueError(f"terminal closure records are invalid: {transaction_id}")
        existing = lot_by_transaction.get(transaction_id)
        if existing is not None:
            if (
                not _posted_delta_exact_row_replay(existing, row)
                or str(existing.get("sale_lot_id") or "") != lot_id
            ):
                raise ValueError(f"conflicting posted sale replay: {transaction_id}")
            replay_closure_ids = [
                str(closure.get("closure_id") or "")
                for closure in row_terminal_closures
            ]
            if sorted(replay_closure_ids) != sorted(
                str(value) for value in existing.get("terminal_closure_ids", [])
            ):
                raise ValueError(f"conflicting terminal closure replay: {transaction_id}")
            for closure in row_terminal_closures:
                stored = terminal_closure_by_id.get(str(closure.get("closure_id") or ""))
                if stored is None or any(
                    str(stored.get(stored_field) or "") != str(closure.get(source_field) or "")
                    for source_field, stored_field in (
                        ("decision_id", "decision_id"),
                        ("quantity_exact", "terminal_closure_antal_exact"),
                        ("selected_outcome", "selected_outcome"),
                        ("decided_at", "decision_time"),
                        ("expires_at", "expires_at"),
                        ("contradiction_status", "contradiction_status"),
                        ("validator_name", "validator_name"),
                        ("validated_at", "validated_at"),
                        ("evidence_receipt_id", "evidence_receipt_id"),
                    )
                ) or stored.get("validator_complete") is not True:
                    raise ValueError(
                        f"conflicting terminal closure replay: {transaction_id}"
                    )
            already_present_sale_count += 1
            continue
        closure_total = Decimal("0")
        for closure in row_terminal_closures:
            if not isinstance(closure, dict):
                raise ValueError(f"terminal closure record is invalid: {transaction_id}")
            closure_id = str(closure.get("closure_id") or "")
            closure_quantity = _posted_delta_nonnegative_decimal(
                closure.get("quantity_exact"),
                f"terminal closure {closure_id} quantity",
            )
            if (
                not closure_id
                or closure_quantity <= 0
                or closure_id in terminal_closure_by_id
                or closure_id in planned_terminal_closure_ids
            ):
                raise ValueError(f"terminal closure identity is invalid: {closure_id}")
            decision_at = _posted_delta_aware_timestamp(
                closure.get("decided_at"), f"terminal closure {closure_id} decided_at"
            )
            expires_at = _posted_delta_aware_timestamp(
                closure.get("expires_at"), f"terminal closure {closure_id} expires_at"
            )
            validated_at = _posted_delta_aware_timestamp(
                closure.get("validated_at"),
                f"terminal closure {closure_id} validated_at",
            )
            if (
                decision_at < sale_timestamp
                or decision_at > observed_at
                or expires_at <= decision_at
                or expires_at - decision_at > POSTED_SALE_TERMINAL_MAX_VALIDITY
                or expires_at < evaluated_at
                or validated_at < decision_at
                or validated_at > observed_at
                or closure.get("contradiction_status") != "NONE"
                or closure.get("selected_outcome")
                not in POSTED_SALE_TERMINAL_OUTCOMES
                or closure.get("validator_complete") is not True
                or not str(closure.get("validator_name") or "")
            ):
                raise ValueError(f"terminal closure chronology is invalid: {closure_id}")
            if schema_version == 2:
                require_native_receipt(
                    closure.get("evidence_receipt_id"),
                    "TERMINAL_CLOSURE_DECISION",
                    {
                        "tenant_session_id": key[0],
                        "account_id": key[1],
                        "orderbook_id": key[2],
                        "transaction_id": transaction_id,
                        "closure_id": closure_id,
                        "quantity_exact": _exact_text(closure_quantity),
                        "decision_id": closure.get("decision_id"),
                        "decided_at": closure.get("decided_at"),
                        "expires_at": closure.get("expires_at"),
                        "selected_outcome": closure.get("selected_outcome"),
                        "contradiction_status": "NONE",
                        "validator_complete": True,
                        "validator_name": closure.get("validator_name"),
                        "validated_at": closure.get("validated_at"),
                    },
                    f"terminal closure {closure_id}",
                )
            planned_terminal_closure_ids.add(closure_id)
            closure_total += closure_quantity
        if closure_total != terminal:
            raise ValueError(
                f"terminal closure evidence quantity parity failed: {transaction_id}"
            )

        if lot_id in lot_by_id:
            raise ValueError(f"posted sale lot identity is already canonical: {lot_id}")
        active_source_id = str(row.get("active_recovery_source_id") or "")
        active_allocation_id = str(row.get("active_recovery_allocation_id") or "")
        if active > 0:
            if (
                not active_source_id
                or not active_allocation_id
                or active_source_id in active_source_by_id
                or active_allocation_id in active_allocation_by_id
                or active_allocation_id in planned_active_allocation_ids
            ):
                raise ValueError(f"posted sale active recovery identity conflicts: {transaction_id}")
            source_spec = planned_active_sources.get(active_source_id)
            if source_spec is None:
                source_spec = {
                    "key": key,
                    "lineage_id": lineage_id,
                    "source_quantity": active_source_quantity,
                    "allocated_quantity": Decimal("0"),
                    "receipt_id": row.get("native_active_parent_receipt_id"),
                }
                planned_active_sources[active_source_id] = source_spec
            elif (
                source_spec["key"] != key
                or source_spec["lineage_id"] != lineage_id
                or source_spec["source_quantity"] != active_source_quantity
                or source_spec["receipt_id"]
                != row.get("native_active_parent_receipt_id")
            ):
                raise ValueError(
                    f"posted sale active recovery source metadata conflicts: {active_source_id}"
                )
            source_spec["allocated_quantity"] += active
            if source_spec["allocated_quantity"] > active_source_quantity:
                raise ValueError(
                    f"posted sale active recovery source is overallocated: {active_source_id}"
                )
            planned_active_allocation_ids.add(active_allocation_id)
        elif active_source_id or active_allocation_id:
            raise ValueError(f"zero active quantity carries an active identity: {transaction_id}")
        projected = {
            "sale_lot_id": lot_id,
            "sale_transaction_id": transaction_id,
            "effective_lineage_id": lineage_id,
            "source_identity_id": source_identity_id,
            "source_scope": "POSTED_SALE_DELTA_MANIFEST",
            "sale_timestamp": str(row["trade_timestamp"]),
            "raw_sold_quantity_exact": _exact_text(raw_sold),
            "normalized_sold_quantity_exact": _exact_text(sold),
            "qualifying_filled_quantity_exact": "0",
            "active_recovery_quantity_exact": _exact_text(active),
            "terminal_closure_quantity_exact": _exact_text(terminal),
            "remaining_open_quantity_exact": _exact_text(remaining),
            "quantity_normalization_factor_exact": _exact_text(factor),
            "terminal_closure_ids": [
                str(closure["closure_id"]) for closure in row_terminal_closures
            ],
            "parity_delta_exact": "0",
            "posted_delta": True,
            "replaces_provisional_identity": row.get("replaces_provisional_identity"),
            "posted_sale_manifest_row_sha256": _posted_delta_json_sha256(row),
        }
        if date_only:
            projected.update({
                "sale_timestamp_precision": "BROKER_DATE_ONLY",
                "date_only_evidence": copy.deepcopy(row["date_only_evidence"]),
                "economic_unrestored_quantity_exact": _exact_text(sold),
                "explicit_current_target_reduction_quantity_exact": "0",
                "path_governance_state": "PATH_EVIDENCE_INCOMPLETE",
            })
        planned_rows.append(
            {
                "row": row,
                "key": key,
                "projected": projected,
                "active": active,
                "active_source_quantity": active_source_quantity,
                "terminal_closures": copy.deepcopy(row_terminal_closures),
                "sale_sequence": sale_sequence,
                "active_sequence": active_sequence,
            }
        )

    planned_transitions: list[dict[str, Any]] = []
    already_present_transition_count = 0
    seen_transition_keys: set[tuple[str, str, str]] = set()
    planned_buy_groups: dict[str, dict[str, Any]] = {}
    planned_fill_ids: set[str] = set()
    reserved_by_source: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    reserved_by_allocation: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    reserved_by_lot: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    transition_group_counts = Counter(
        (
            str(item.get("active_recovery_source_id") or ""),
            str(item.get("buy_transaction_id") or ""),
        )
        for item in transitions
        if isinstance(item, dict)
    )
    transition_group_filled_totals: dict[tuple[str, str], Decimal] = defaultdict(
        lambda: Decimal("0")
    )
    for item in transitions:
        if isinstance(item, dict):
            transition_group_filled_totals[
                (
                    str(item.get("active_recovery_source_id") or ""),
                    str(item.get("buy_transaction_id") or ""),
                )
            ] += _posted_delta_nonnegative_decimal(
                item.get("filled_quantity_exact"), "native fill group allocation"
            )
    transition_group_seen: Counter[tuple[str, str]] = Counter()
    group_start_reserved: dict[tuple[str, str], Decimal] = {}
    before_receipt_owner: dict[str, str] = {}
    sequence_owner: dict[tuple[str, int], str] = {}
    source_last_after: dict[str, dict[str, Any]] = {}
    native_event_signature: dict[tuple[str, str], dict[str, Any]] = {}

    def claim_source_sequence(source_id: str, sequence: Any, owner: str) -> int:
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            raise ValueError(f"native sequence proof is invalid: {owner}")
        key = (source_id, sequence)
        prior = sequence_owner.get(key)
        if prior is not None and prior != owner:
            raise ValueError(f"native sequence is reused: {source_id}/{sequence}")
        sequence_owner[key] = owner
        return sequence
    all_lots_by_id = {**lot_by_id, **{item["projected"]["sale_lot_id"]: item["projected"] for item in planned_rows}}
    planned_row_by_lot = {
        item["projected"]["sale_lot_id"]: item for item in planned_rows
    }
    planned_active_source_by_id = {
        source_id: {
            "active_recovery_source_id": source_id,
            "tenant_session_id": spec["key"][0],
            "account_id": spec["key"][1],
            "orderbook_id": spec["key"][2],
            "effective_lineage_id": spec["lineage_id"],
            "source_quantity_exact": _exact_text(spec["source_quantity"]),
            "allocated_recovery_quantity_exact": _exact_text(
                spec["allocated_quantity"]
            ),
            "unattributed_quantity_exact": _exact_text(
                spec["source_quantity"] - spec["allocated_quantity"]
            ),
        }
        for source_id, spec in planned_active_sources.items()
    }
    planned_active_allocation_by_id = {
        str(item["row"]["active_recovery_allocation_id"]): {
            "allocation_id": item["row"]["active_recovery_allocation_id"],
            "active_recovery_source_id": item["row"]["active_recovery_source_id"],
            "effective_lineage_id": item["projected"]["effective_lineage_id"],
            "sale_lot_id": item["projected"]["sale_lot_id"],
            "quantity_exact": _exact_text(item["active"]),
        }
        for item in planned_rows
        if item["active"] > 0
    }
    all_active_source_by_id = {
        **active_source_by_id,
        **planned_active_source_by_id,
    }
    all_active_allocation_by_id = {
        **active_allocation_by_id,
        **planned_active_allocation_by_id,
    }
    for transition in transitions:
        if not isinstance(transition, dict):
            raise ValueError("active-to-fill transitions contain a non-object row")
        key = _posted_delta_mapping_key(transition)
        lineage_id = str(transition.get("effective_lineage_id") or "")
        lot_id = str(transition.get("sale_lot_id") or "")
        active_source_id = str(transition.get("active_recovery_source_id") or "")
        active_allocation_id = str(transition.get("active_recovery_allocation_id") or "")
        buy_transaction_id = str(transition.get("buy_transaction_id") or "")
        fill_allocation_id = str(transition.get("fill_allocation_id") or "")
        transition_key = (lot_id, active_allocation_id, fill_allocation_id)
        if not all(key) or not all(transition_key) or not buy_transaction_id:
            raise ValueError("active-to-fill transition full identity is incomplete")
        if transition_key in seen_transition_keys:
            raise ValueError(f"duplicate active-to-fill transition: {fill_allocation_id}")
        seen_transition_keys.add(transition_key)
        mapping = mapping_by_key.get(key)
        lot = all_lots_by_id.get(lot_id)
        if isinstance(lot, dict) and lot.get("sale_timestamp_precision") == "BROKER_DATE_ONLY":
            raise ValueError("date-only sale cannot receive active-to-fill credit")
        if (
            mapping is None
            or str(mapping.get("effective_lineage_id") or "") != lineage_id
            or (
                schema_version == 2
                and str(transition.get("source_identity_id") or "")
                != str(mapping.get("source_identity_id") or "")
            )
        ):
            raise ValueError(f"active-to-fill full identity mismatch: {fill_allocation_id}")
        if lineage_id not in lineage_by_id:
            raise ValueError(f"unknown lineage: {lineage_id}")
        if lot is None or str(lot.get("effective_lineage_id") or "") != lineage_id:
            raise ValueError(f"active-to-fill sale lot is unknown: {lot_id}")
        sale_time = _posted_delta_aware_timestamp(
            lot.get("sale_timestamp"), f"sale lot {lot_id} sale_timestamp"
        )
        buy_time = _posted_delta_aware_timestamp(
            transition.get("buy_timestamp"),
            f"active-to-fill {fill_allocation_id} buy_timestamp",
        )
        if buy_time < sale_time or buy_time > observed_at:
            raise ValueError(f"active-to-fill chronology is invalid: {fill_allocation_id}")
        filled_quantity = _posted_delta_nonnegative_decimal(
            transition.get("filled_quantity_exact"),
            f"active-to-fill {fill_allocation_id} filled quantity",
        )
        source_quantity = _posted_delta_nonnegative_decimal(
            transition.get("source_quantity_exact"),
            f"active-to-fill {fill_allocation_id} source quantity",
        )
        if filled_quantity <= 0 or source_quantity < filled_quantity:
            raise ValueError(f"active-to-fill quantity is invalid: {fill_allocation_id}")
        if schema_version == 2:
            transition_receipts = transition.get("source_receipt_ids", [])
            if (
                not isinstance(transition_receipts, list)
                or not transition_receipts
                or not set(map(str, transition_receipts)).issubset(receipt_ids)
            ):
                raise ValueError(
                    f"active-to-fill source receipt binding is invalid: {fill_allocation_id}"
                )

        transition_digest = _posted_delta_json_sha256(transition)
        existing_fill = fill_allocation_by_id.get(fill_allocation_id)
        existing_buy = buy_source_by_id.get(buy_transaction_id)
        if existing_fill is not None or existing_buy is not None:
            buy_transition_digests = existing_buy.get(
                "posted_sale_transition_sha256s", []
            ) if existing_buy is not None else []
            if (
                existing_fill is None
                or existing_buy is None
                or existing_fill.get("posted_sale_transition_sha256") != transition_digest
                or transition_digest not in buy_transition_digests
            ):
                raise ValueError(f"conflicting active-to-fill replay: {fill_allocation_id}")
            already_present_transition_count += 1
            continue
        if fill_allocation_id in planned_fill_ids:
            raise ValueError(f"active-to-fill target identity is duplicated: {fill_allocation_id}")
        source = all_active_source_by_id.get(active_source_id)
        allocation = all_active_allocation_by_id.get(active_allocation_id)
        if (
            source is None
            or allocation is None
            or str(allocation.get("active_recovery_source_id") or "") != active_source_id
            or str(allocation.get("sale_lot_id") or "") != lot_id
            or str(source.get("effective_lineage_id") or "") != lineage_id
            or str(allocation.get("effective_lineage_id") or "") != lineage_id
            or _posted_delta_mapping_key(source) != key
        ):
            raise ValueError(f"active-to-fill source reference is invalid: {fill_allocation_id}")
        allocation_quantity = _posted_delta_nonnegative_decimal(
            allocation.get("quantity_exact"), "active allocation quantity"
        )
        source_total = _posted_delta_nonnegative_decimal(
            source.get("source_quantity_exact"), "active source quantity"
        )
        source_allocated = _posted_delta_nonnegative_decimal(
            source.get("allocated_recovery_quantity_exact"),
            "active source allocated quantity",
        )
        lot_active = _posted_delta_nonnegative_decimal(
            lot.get("active_recovery_quantity_exact"), "sale lot active quantity"
        )
        group_key = (active_source_id, buy_transaction_id)
        if group_key not in group_start_reserved:
            group_start_reserved[group_key] = reserved_by_source[active_source_id]
        if (
            reserved_by_source[active_source_id] + filled_quantity
            > min(source_total, source_allocated)
            or reserved_by_allocation[active_allocation_id] + filled_quantity
            > allocation_quantity
            or reserved_by_lot[lot_id] + filled_quantity > lot_active
        ):
            raise ValueError(f"active-to-fill overallocation: {fill_allocation_id}")
        reserved_by_source[active_source_id] += filled_quantity
        reserved_by_allocation[active_allocation_id] += filled_quantity
        reserved_by_lot[lot_id] += filled_quantity
        lifecycle_after = None
        fill_receipt_id = None
        if schema_version == 2:
            before_receipt = require_native_receipt(
                transition.get("active_parent_before_receipt_id"),
                "NATIVE_ACTIVE_PARENT_BEFORE",
                {
                    "tenant_session_id": key[0],
                    "account_id": key[1],
                    "orderbook_id": key[2],
                    "active_recovery_source_id": active_source_id,
                    "side": "BUY",
                    "remaining_quantity_exact": _exact_text(
                        source_total - group_start_reserved[group_key]
                    ),
                },
                f"active-to-fill {fill_allocation_id} active parent before",
            )
            before_payload = before_receipt["payload"]
            before_receipt_id = str(before_receipt["receipt_id"])
            prior_before_owner = before_receipt_owner.get(before_receipt_id)
            if prior_before_owner is not None and prior_before_owner != buy_transaction_id:
                raise ValueError(
                    f"active-to-fill parent-before receipt is reused: {fill_allocation_id}"
                )
            before_receipt_owner[before_receipt_id] = buy_transaction_id
            if before_payload.get("status") not in {"ACTIVE", "PARTIALLY_FILLED"}:
                raise ValueError(
                    f"active-to-fill parent-before status is invalid: {fill_allocation_id}"
                )
            before_sequence = claim_source_sequence(
                active_source_id,
                before_payload.get("sequence"),
                f"before:{buy_transaction_id}",
            )
            before_state_time = _posted_delta_aware_timestamp(
                before_payload.get("state_timestamp"),
                f"active-to-fill {fill_allocation_id} parent-before state_timestamp",
            )
            sale_sequence = transition.get("sale_sequence")
            planned_sale = planned_row_by_lot.get(lot_id)
            if planned_sale is not None:
                sale_sequence = planned_sale["sale_sequence"]
                if (
                    group_start_reserved[group_key] == 0
                    and planned_sale["active_sequence"] != before_sequence
                ):
                    raise ValueError(
                        f"active-to-fill planned active sequence mismatch: {fill_allocation_id}"
                    )
            if (
                not isinstance(sale_sequence, int)
                or isinstance(sale_sequence, bool)
                or not isinstance(before_sequence, int)
                or isinstance(before_sequence, bool)
                or before_sequence <= sale_sequence
            ):
                raise ValueError(
                    f"active-to-fill sale/parent sequence proof is invalid: {fill_allocation_id}"
                )
            prior_after = source_last_after.get(active_source_id)
            if prior_after is not None:
                comparable_fields = (
                    "status",
                    "remaining_quantity_exact",
                    "valid_until",
                    "parent_order_id",
                    "child_order_ids",
                )
                if (
                    before_sequence <= prior_after["sequence"]
                    or before_state_time <= prior_after["timestamp"]
                    or any(
                        before_payload.get(field) != prior_after["payload"].get(field)
                        for field in comparable_fields
                    )
                ):
                    raise ValueError(
                        f"active-to-fill chained before snapshot mismatch: {fill_allocation_id}"
                    )
            before_valid_until = _posted_delta_aware_timestamp(
                before_payload.get("valid_until"),
                f"active-to-fill {fill_allocation_id} parent-before valid_until",
            )
            native_child_order_id = str(
                transition.get("native_child_order_id") or ""
            )
            if (
                not sale_time < before_state_time < buy_time
                or before_state_time > observed_at
                or before_valid_until < evaluated_at
                or str(before_payload.get("parent_order_id") or "")
                != active_source_id
                or not native_child_order_id
                or native_child_order_id
                not in [
                    str(value) for value in before_payload.get("child_order_ids", [])
                ]
            ):
                raise ValueError(
                    f"active-to-fill parent-child/validity proof is invalid: {fill_allocation_id}"
                )
            fill_receipt = require_native_receipt(
                transition.get("fill_receipt_id"),
                "NATIVE_FILL",
                {
                    "tenant_session_id": key[0],
                    "account_id": key[1],
                    "orderbook_id": key[2],
                    "buy_transaction_id": buy_transaction_id,
                    "side": "BUY",
                    "buy_timestamp": transition.get("buy_timestamp"),
                    "source_quantity_exact": _exact_text(source_quantity),
                },
                f"active-to-fill {fill_allocation_id} fill",
            )
            fill_payload = fill_receipt["payload"]
            if fill_payload.get("status") not in {"FILLED", "PARTIALLY_FILLED"}:
                raise ValueError(
                    f"active-to-fill native fill status is invalid: {fill_allocation_id}"
                )
            fill_sequence = claim_source_sequence(
                active_source_id,
                fill_payload.get("sequence"),
                f"fill:{buy_transaction_id}",
            )
            if (
                not isinstance(fill_sequence, int)
                or isinstance(fill_sequence, bool)
                or fill_sequence <= before_sequence
                or active_source_id
                not in [
                    str(value) for value in fill_payload.get("parent_order_ids", [])
                ]
                or native_child_order_id
                not in [
                    str(value) for value in fill_payload.get("child_order_ids", [])
                ]
            ):
                raise ValueError(
                    f"active-to-fill native fill sequence/link proof is invalid: {fill_allocation_id}"
                )
            lifecycle_after = transition.get("source_lifecycle_after")
            if not isinstance(lifecycle_after, dict):
                raise ValueError(
                    f"active-to-fill source lifecycle is missing: {fill_allocation_id}"
                )
            expected_source_remaining = source_total - (
                group_start_reserved[group_key]
                + transition_group_filled_totals[group_key]
            )
            expected_allocated_remaining = source_allocated - (
                group_start_reserved[group_key]
                + transition_group_filled_totals[group_key]
            )
            expected_allocation_remaining = allocation_quantity - (
                reserved_by_allocation[active_allocation_id]
            )
            if any(
                _posted_delta_nonnegative_decimal(
                    lifecycle_after.get(field),
                    f"active-to-fill {fill_allocation_id} {field}",
                )
                != expected
                for field, expected in (
                    ("remaining_source_quantity_exact", expected_source_remaining),
                    (
                        "remaining_allocated_quantity_exact",
                        expected_allocated_remaining,
                    ),
                    (
                        "remaining_allocation_quantity_exact",
                        expected_allocation_remaining,
                    ),
                )
            ):
                raise ValueError(
                    f"active-to-fill source lifecycle quantity mismatch: {fill_allocation_id}"
                )
            if expected_source_remaining == 0:
                if (
                    lifecycle_after.get("status") != "RETIRED_FILLED"
                    or fill_payload.get("status") != "FILLED"
                    or lifecycle_after.get("active_parent_after_receipt_id")
                    not in (None, "")
                ):
                    raise ValueError(
                        f"active-to-fill retirement lifecycle is invalid: {fill_allocation_id}"
                    )
            else:
                if lifecycle_after.get("status") != "ACTIVE_REMAINDER":
                    raise ValueError(
                        f"active-to-fill remainder lifecycle is invalid: {fill_allocation_id}"
                    )
                after_receipt = require_native_receipt(
                    lifecycle_after.get("active_parent_after_receipt_id"),
                    "NATIVE_ACTIVE_PARENT_AFTER",
                    {
                        "tenant_session_id": key[0],
                        "account_id": key[1],
                        "orderbook_id": key[2],
                        "active_recovery_source_id": active_source_id,
                        "side": "BUY",
                        "remaining_quantity_exact": _exact_text(
                            expected_source_remaining
                        ),
                        "parent_order_id": active_source_id,
                    },
                    f"active-to-fill {fill_allocation_id} active parent after",
                )
                after_payload = after_receipt["payload"]
                after_sequence = claim_source_sequence(
                    active_source_id,
                    after_payload.get("sequence"),
                    f"after:{buy_transaction_id}",
                )
                after_state_time = _posted_delta_aware_timestamp(
                    after_payload.get("state_timestamp"),
                    f"active-to-fill {fill_allocation_id} parent-after state_timestamp",
                )
                if (
                    after_payload.get("status")
                    not in {"ACTIVE", "PARTIALLY_FILLED"}
                    or not isinstance(after_sequence, int)
                    or isinstance(after_sequence, bool)
                    or after_sequence <= fill_sequence
                    or after_state_time <= buy_time
                    or after_state_time > observed_at
                    or _posted_delta_aware_timestamp(
                        after_payload.get("valid_until"),
                        f"active-to-fill {fill_allocation_id} parent-after valid_until",
                    )
                    < evaluated_at
                ):
                    raise ValueError(
                        f"active-to-fill parent-after lifecycle proof is invalid: {fill_allocation_id}"
                    )
                if native_child_order_id not in [
                    str(value) for value in after_payload.get("child_order_ids", [])
                ]:
                    raise ValueError(
                        f"active-to-fill parent-after child proof is invalid: {fill_allocation_id}"
                    )
            transition_group_seen[group_key] += 1
            if transition_group_seen[group_key] == transition_group_counts[group_key]:
                if expected_source_remaining == 0:
                    source_last_after.pop(active_source_id, None)
                else:
                    source_last_after[active_source_id] = {
                        "sequence": after_sequence,
                        "timestamp": after_state_time,
                        "payload": copy.deepcopy(after_payload),
                    }
            fill_receipt_id = str(fill_receipt["receipt_id"])
            event_signature = {
                "before_receipt_id": before_receipt_id,
                "fill_receipt_id": fill_receipt_id,
                "buy_timestamp": str(transition["buy_timestamp"]),
                "source_quantity_exact": _exact_text(source_quantity),
                "status": lifecycle_after.get("status"),
                "remaining_source_quantity_exact": lifecycle_after.get(
                    "remaining_source_quantity_exact"
                ),
                "remaining_allocated_quantity_exact": lifecycle_after.get(
                    "remaining_allocated_quantity_exact"
                ),
                "active_parent_after_receipt_id": lifecycle_after.get(
                    "active_parent_after_receipt_id"
                ),
            }
            prior_signature = native_event_signature.setdefault(
                group_key, event_signature
            )
            if prior_signature != event_signature:
                raise ValueError(
                    f"native fill event metadata conflicts: {buy_transaction_id}"
                )

        buy_group = planned_buy_groups.get(buy_transaction_id)
        if buy_group is None:
            buy_group = {
                "key": key,
                "lineage_id": lineage_id,
                "buy_timestamp": str(transition["buy_timestamp"]),
                "source_quantity": (
                    source_quantity if schema_version == 2 else Decimal("0")
                ),
                "allocated_quantity": Decimal("0"),
                "digests": [],
                "fill_receipt_id": fill_receipt_id,
            }
            planned_buy_groups[buy_transaction_id] = buy_group
        elif (
            buy_group["key"] != key
            or buy_group["lineage_id"] != lineage_id
            or buy_group["buy_timestamp"] != str(transition["buy_timestamp"])
            or (
                schema_version == 2
                and (
                    buy_group["source_quantity"] != source_quantity
                    or buy_group["fill_receipt_id"] != fill_receipt_id
                )
            )
        ):
            raise ValueError(
                f"active-to-fill shared BUY metadata conflicts: {buy_transaction_id}"
            )
        if schema_version == 1:
            buy_group["source_quantity"] += source_quantity
        buy_group["allocated_quantity"] += filled_quantity
        buy_group["digests"].append(transition_digest)
        if buy_group["allocated_quantity"] > buy_group["source_quantity"]:
            raise ValueError(
                f"active-to-fill shared BUY overallocation: {buy_transaction_id}"
            )
        planned_fill_ids.add(fill_allocation_id)
        planned_transitions.append(
            {
                "transition": transition,
                "digest": transition_digest,
                "filled": filled_quantity,
                "source_quantity": source_quantity,
                "buy_transaction_id": buy_transaction_id,
                "lifecycle_after": copy.deepcopy(lifecycle_after),
            }
        )

    if schema_version == 2:
        for buy_transaction_id, group in planned_buy_groups.items():
            fill_receipt = receipt_by_id[group["fill_receipt_id"]]
            fill_payload = fill_receipt["payload"]
            if _posted_delta_nonnegative_decimal(
                fill_payload.get("filled_quantity_exact"),
                f"shared BUY {buy_transaction_id} filled quantity",
            ) != group["allocated_quantity"]:
                raise ValueError(
                    f"active-to-fill shared BUY fill parity failed: {buy_transaction_id}"
                )
        if (
            _posted_delta_schema_two_referenced_receipt_ids(manifest)
            != receipt_ids
        ):
            raise ValueError("posted sale delta contains orphan source receipts")

    source_hashes_verified = all(
        (
            _posted_delta_json_sha256(posted_rows)
            == declared_hashes["posted_sale_rows_sha256"],
            _posted_delta_json_sha256(transitions)
            == declared_hashes["active_to_fill_transitions_sha256"],
            _posted_delta_json_sha256(base_transaction_ids)
            == declared_hashes["base_sale_transaction_id_set_sha256"],
            *(
                (
                    _posted_delta_json_sha256(source_receipts)
                    == declared_hashes["source_receipts_sha256"],
                    _posted_delta_json_sha256(
                        _posted_delta_manifest_content(manifest)
                    )
                    == declared_hashes["manifest_content_sha256"],
                    observed_base_recovery_hash
                    == declared_hashes["base_recovery_content_sha256"],
                )
                if schema_version == 2
                else ()
            ),
        )
    )
    if not source_hashes_verified:
        raise AssertionError("posted sale delta hash preflight result drifted")

    # All validation completed. Apply the plan to an isolated copy only.
    result = copy.deepcopy(snapshot)
    result_lineage_by_id = {
        str(row["effective_lineage_id"]): row for row in result["effective_lineages"]
    }
    for source_id, spec in planned_active_sources.items():
        key = spec["key"]
        result["active_recovery_sources"].append(
            {
                "active_recovery_source_id": source_id,
                "tenant_session_id": key[0],
                "account_id": key[1],
                "orderbook_id": key[2],
                "effective_lineage_id": spec["lineage_id"],
                "source_quantity_exact": _exact_text(spec["source_quantity"]),
                "allocated_recovery_quantity_exact": _exact_text(
                    spec["allocated_quantity"]
                ),
                "unattributed_quantity_exact": _exact_text(
                    spec["source_quantity"] - spec["allocated_quantity"]
                ),
                "classification": "ATTRIBUTED_ACTIVE_RECOVERY",
                "native_active_parent_receipt_id": spec["receipt_id"],
            }
        )
    for item in planned_rows:
        row = item["row"]
        projected = copy.deepcopy(item["projected"])
        result["immutable_sale_lots"].append(projected)
        result_lineage_by_id[projected["effective_lineage_id"]].setdefault(
            "sale_lot_ids", []
        ).append(projected["sale_lot_id"])
        for closure in item["terminal_closures"]:
            result["terminal_closures"].append(
                {
                    "closure_id": closure["closure_id"],
                    "decision_id": closure["decision_id"],
                    "tenant_session_id": row["tenant_session_id"],
                    "account_id": str(row["account_id"]),
                    "identity_key": f"orderbook-{row['orderbook_id']}",
                    "orderbook_id": str(row["orderbook_id"]),
                    "sale_lot_id": projected["sale_lot_id"],
                    "sale_transaction_id": projected["sale_transaction_id"],
                    "terminal_closure_antal_exact": _exact_text(
                        closure["quantity_exact"]
                    ),
                    "canonical_terminal_closure_antal_exact": _exact_text(
                        closure["quantity_exact"]
                    ),
                    "quantity_unit": "NORMALIZED_ANTAL_EXACT",
                    "closure_type": "POSTED_SALE_MANIFEST_TERMINAL_DECISION",
                        "selected_outcome": closure.get("selected_outcome"),
                        "decision_time": closure["decided_at"],
                        "expires_at": closure["expires_at"],
                        "contradiction_status": closure["contradiction_status"],
                        "validator_complete": closure["validator_complete"],
                        "validator_name": closure["validator_name"],
                        "validated_at": closure["validated_at"],
                    "evidence_receipt_id": closure["evidence_receipt_id"],
                    "canonical_application": True,
                }
            )
        active = item["active"]
        if active > 0:
            result["active_recovery_allocations"].append(
                {
                    "allocation_id": row["active_recovery_allocation_id"],
                    "active_recovery_source_id": row["active_recovery_source_id"],
                    "effective_lineage_id": row["effective_lineage_id"],
                    "sale_lot_id": projected["sale_lot_id"],
                    "quantity_exact": _exact_text(active),
                    "allocation_type": "POSTED_SALE_ACTIVE_RECOVERY",
                    "posted_sale_manifest_row_sha256": projected[
                        "posted_sale_manifest_row_sha256"
                    ],
                }
            )

    for buy_transaction_id, group in planned_buy_groups.items():
        key = group["key"]
        result["buy_sources"].append(
            {
                "buy_transaction_id": buy_transaction_id,
                "tenant_session_id": key[0],
                "account_id": key[1],
                "orderbook_id": key[2],
                "effective_lineage_id": group["lineage_id"],
                "buy_timestamp": group["buy_timestamp"],
                "source_quantity_exact": _exact_text(group["source_quantity"]),
                "allocated_recovery_quantity_exact": _exact_text(
                    group["allocated_quantity"]
                ),
                "non_recovery_quantity_exact": _exact_text(
                    group["source_quantity"] - group["allocated_quantity"]
                ),
                "unattributed_quantity_exact": "0",
                "classifications": ["QUALIFYING_FILLED_RECOVERY"],
                "native_fill_receipt_id": group["fill_receipt_id"],
                "posted_sale_transition_sha256s": sorted(group["digests"]),
            }
        )

    for item in planned_transitions:
        transition = item["transition"]
        quantity = item["filled"]
        digest = item["digest"]
        active_source_id = str(transition["active_recovery_source_id"])
        active_allocation_id = str(transition["active_recovery_allocation_id"])
        lot_id = str(transition["sale_lot_id"])
        result_source = next(
            row
            for row in result["active_recovery_sources"]
            if str(row.get("active_recovery_source_id") or "") == active_source_id
        )
        result_allocation = next(
            row
            for row in result["active_recovery_allocations"]
            if str(row.get("allocation_id") or "") == active_allocation_id
        )
        result_lot = next(
            row
            for row in result["immutable_sale_lots"]
            if str(row.get("sale_lot_id") or "") == lot_id
        )
        remaining_source = _exact_decimal(result_source["source_quantity_exact"]) - quantity
        remaining_allocated = (
            _exact_decimal(result_source["allocated_recovery_quantity_exact"]) - quantity
        )
        remaining_allocation = _exact_decimal(result_allocation["quantity_exact"]) - quantity
        if remaining_source == 0:
            result["active_recovery_sources"].remove(result_source)
        else:
            result_source["source_quantity_exact"] = _exact_text(remaining_source)
            result_source["allocated_recovery_quantity_exact"] = _exact_text(
                remaining_allocated
            )
        if remaining_allocation == 0:
            result["active_recovery_allocations"].remove(result_allocation)
        else:
            result_allocation["quantity_exact"] = _exact_text(remaining_allocation)
        result_lot["active_recovery_quantity_exact"] = _exact_text(
            _exact_decimal(result_lot["active_recovery_quantity_exact"]) - quantity
        )
        result_lot["qualifying_filled_quantity_exact"] = _exact_text(
            _exact_decimal(result_lot["qualifying_filled_quantity_exact"]) + quantity
        )
        parity = _exact_decimal(result_lot["normalized_sold_quantity_exact"]) - sum(
            (
                _exact_decimal(result_lot["qualifying_filled_quantity_exact"]),
                _exact_decimal(result_lot["active_recovery_quantity_exact"]),
                _exact_decimal(result_lot["terminal_closure_quantity_exact"]),
                _exact_decimal(result_lot["remaining_open_quantity_exact"]),
            ),
            Decimal("0"),
        )
        if parity != 0:
            raise AssertionError("validated active-to-fill transition broke lot parity")
        result_lot["parity_delta_exact"] = "0"
        result["qualifying_fill_allocations"].append(
            {
                "allocation_id": transition["fill_allocation_id"],
                "buy_transaction_id": transition["buy_transaction_id"],
                "effective_lineage_id": transition["effective_lineage_id"],
                "sale_lot_id": lot_id,
                "quantity_exact": _exact_text(quantity),
                "allocation_type": "POSTED_SALE_ACTIVE_TO_FILLED",
                "posted_sale_transition_sha256": digest,
            }
        )

    result_content_sha256 = _posted_delta_json_sha256(
        _posted_delta_recovery_content(
            result, include_terminal_closures=schema_version == 2
        )
    )
    result["posted_sale_delta_verification"] = {
        "schema_version": schema_version,
        "inserted_sale_count": len(planned_rows),
        "already_present_sale_count": already_present_sale_count,
        "applied_transition_count": len(planned_transitions),
        "already_present_transition_count": already_present_transition_count,
        "source_hashes_verified": source_hashes_verified,
        "source_hashes": copy.deepcopy(declared_hashes),
        "base_recovery_content_sha256": declared_hashes.get(
            "base_recovery_content_sha256"
        ),
        "manifest_content_sha256": declared_hashes.get(
            "manifest_content_sha256"
        ),
        "result_content_sha256": result_content_sha256,
    }
    return result


def build_full_history_canonical(
    base: dict[str, Any],
    posted_sales: dict[str, Any],
    raw_boundary: dict[str, Any],
    remediation: dict[str, Any],
    corporate_action_resolution: dict[str, Any],
    readiness: dict[str, Any],
    *,
    generated_at: str,
    source_paths: dict[str, Path] | None = None,
    source_sha256: dict[str, str] | None = None,
    posted_sale_delta_manifest: dict[str, Any] | None = None,
    verified_receipt_source_artifacts: dict[str, dict[str, Any]] | None = None,
    evaluation_time: str | None = None,
) -> dict[str, Any]:
    """Build the current complete sold-lot boundary without a fixed row count."""

    if base.get("artifact") != "PORTFOLIO_R208_R137_STRUCTURAL_CANONICAL_INPUT":
        raise ValueError("full-history base artifact is invalid")
    if posted_sales.get("artifact") != "PORTFOLIO_R385_SEP2_ETH_POSTED_SETTLEMENT_IDENTITIES":
        raise ValueError("posted-sale delta artifact is invalid")
    if raw_boundary.get("artifact") != "PORTFOLIO_R386_FULL_RAW_BOUNDARY_AFTER_ETH_SETTLEMENT":
        raise ValueError("raw-boundary artifact is invalid")
    if remediation.get("artifact") != "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE":
        raise ValueError("current remediation artifact is invalid")
    if (
        corporate_action_resolution.get("artifact")
        != "PORTFOLIO_R132_CORPORATE_ACTION_LINEAGE_RESOLUTION"
    ):
        raise ValueError("corporate-action resolution artifact is invalid")
    if readiness.get("artifact") != "PORTFOLIO_R389_FULL_GOVERNANCE_ENFORCEMENT_READINESS":
        raise ValueError("R390 readiness artifact is invalid")

    mappings = copy.deepcopy(base.get("source_identity_to_lineage_map", []))
    lineages = copy.deepcopy(base.get("effective_lineages", []))
    lots = copy.deepcopy(base.get("immutable_sale_lots", []))
    buy_sources = copy.deepcopy(base.get("buy_sources", []))
    fill_allocations = copy.deepcopy(base.get("qualifying_fill_allocations", []))
    terminal_closures = copy.deepcopy(base.get("terminal_closures", []))
    projection = copy.deepcopy(base.get("dynamic_mirror_projection", []))
    if not all(isinstance(value, list) for value in (
        mappings,
        lineages,
        lots,
        buy_sources,
        fill_allocations,
        terminal_closures,
        projection,
    )):
        raise ValueError("full-history base arrays are incomplete")

    mapping_by_key = {
        (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
            str(row.get("orderbook_id") or ""),
        ): row
        for row in mappings
        if isinstance(row, dict)
    }
    lineage_by_id = {
        str(row.get("effective_lineage_id") or ""): row
        for row in lineages
        if isinstance(row, dict)
    }
    lot_by_id = {
        str(row.get("sale_lot_id") or ""): row
        for row in lots
        if isinstance(row, dict)
    }

    # The structural input preserves original closure quantities. Promote a
    # separate canonical quantity so post-split lineages reconcile in their
    # normalized unit without rewriting the source evidence.
    for closure in terminal_closures:
        if not isinstance(closure, dict):
            continue
        canonical_quantity = closure.get(
            "post_split_equivalent_terminal_closure_antal_exact",
            closure.get("terminal_closure_antal_exact"),
        )
        closure["canonical_terminal_closure_antal_exact"] = _exact_text(
            canonical_quantity
        )
        closure["canonical_application"] = True

    # Refresh inner-lot allocations from the newest authoritative remediation.
    remediation_rows = [row for row in remediation.get("rows", []) if isinstance(row, dict)]
    for remediation_row in remediation_rows:
        for current_lot in remediation_row.get("sale_lots", []):
            if not isinstance(current_lot, dict):
                continue
            lot_id = str(current_lot.get("sale_lot_id") or "")
            canonical_lot = lot_by_id.get(lot_id)
            if canonical_lot is None:
                raise ValueError(f"current remediation lot is absent from canonical base: {lot_id}")
            canonical_lot.update(
                {
                    "raw_sold_quantity_exact": _exact_text(current_lot.get("raw_sold_quantity")),
                    "normalized_sold_quantity_exact": _exact_text(current_lot.get("sold_quantity")),
                    "qualifying_filled_quantity_exact": _exact_text(
                        current_lot.get("qualifying_filled_quantity", 0)
                    ),
                    "active_recovery_quantity_exact": _exact_text(
                        current_lot.get("active_recovery_quantity", 0)
                    ),
                    "terminal_closure_quantity_exact": _exact_text(
                        current_lot.get("closed_no_reentry_quantity", 0)
                    ),
                    "remaining_open_quantity_exact": _exact_text(
                        current_lot.get("remaining_open_quantity", 0)
                    ),
                    "quantity_normalization_factor_exact": _exact_text(
                        current_lot.get("quantity_normalization_factor", 1)
                    ),
                    "parity_delta_exact": "0",
                }
            )

    # Flatten every embedded inner terminal decision; the structural base only
    # carried the outer overlays and could not prove inner closure-source parity.
    terminal_closure_ids = {
        str(row.get("closure_id") or "")
        for row in terminal_closures
        if isinstance(row, dict)
    }
    for remediation_row in remediation_rows:
        resolution = remediation_row.get("economic_resolution")
        selected_outcome = str(
            remediation_row.get("low_exposure_decision")
            or (resolution.get("state") if isinstance(resolution, dict) else "")
            or "TERMINAL_CURRENT_DECISION"
        )
        for current_lot in remediation_row.get("sale_lots", []):
            if not isinstance(current_lot, dict):
                continue
            lot_id = str(current_lot.get("sale_lot_id") or "")
            canonical_lot = lot_by_id[lot_id]
            lot_closures = list(current_lot.get("terminal_closure_decisions", []))
            direct_closure = current_lot.get("no_reentry_decision")
            if isinstance(direct_closure, dict):
                lot_closures.append(direct_closure)
            for closure in lot_closures:
                if not isinstance(closure, dict):
                    continue
                closure_id = str(closure.get("decision_id") or "")
                if not closure_id:
                    raise ValueError(f"inner terminal closure id is missing for {lot_id}")
                if closure_id in terminal_closure_ids:
                    continue
                terminal_closures.append(
                    {
                        "closure_id": closure_id,
                        "decision_id": str(
                            closure.get("parent_decision_id") or closure_id
                        ),
                        "tenant_session_id": str(
                            closure.get("tenant_session_id") or ""
                        ),
                        "account_id": str(closure.get("account_id") or ""),
                        "identity_key": f"orderbook-{closure.get('orderbook_id')}",
                        "orderbook_id": str(closure.get("orderbook_id") or ""),
                        "instrument": remediation_row.get("instrument"),
                        "sale_lot_id": lot_id,
                        "sale_transaction_id": str(
                            closure.get("sale_transaction_id") or ""
                        ),
                        "terminal_closure_antal_exact": _exact_text(
                            closure.get("closed_quantity")
                        ),
                        "canonical_terminal_closure_antal_exact": _exact_text(
                            closure.get("closed_quantity")
                        ),
                        "quantity_unit": "NORMALIZED_ANTAL_EXACT",
                        "remaining_antal_after_closure_exact": _exact_text(
                            closure.get("remaining_after_decision_quantity", 0)
                        ),
                        "closure_type": "INNER_EXACT_LOT_TERMINAL_DECISION",
                        "selected_outcome": selected_outcome,
                        "decision_time": closure.get("decision_at"),
                        "last_revalidation": closure.get("last_revalidated_at"),
                        "expires_at": closure.get("expires_at"),
                        "contradiction_status": closure.get("contradiction_status"),
                        "newer_evidence_reviewed": closure.get(
                            "newer_evidence_reviewed"
                        ),
                        "decision_basis": closure.get("decision_basis"),
                        "thesis_evidence": closure.get("thesis_evidence"),
                        "event_evidence": closure.get("event_evidence"),
                        "technical_evidence": closure.get("technical_evidence"),
                        "path_evidence": closure.get("path_evidence"),
                        "evidence_source": "CURRENT_INNER_REMEDIATION",
                        "canonical_application": True,
                    }
                )
                canonical_lot.setdefault("terminal_closure_ids", []).append(
                    closure_id
                )
                terminal_closure_ids.add(closure_id)

    # The corporate-action source contains four closed non-stop-eligible
    # lineages and the exact later BUY sources for FireEye/Mandiant and
    # Luminar. The older structural artifact retained their lot totals but did
    # not materialize these source-to-lot rows, so promote them explicitly.
    corporate_rows = [
        row
        for row in corporate_action_resolution.get("rows", [])
        if isinstance(row, dict)
    ]
    buy_source_by_id = {
        str(row.get("buy_transaction_id") or ""): row
        for row in buy_sources
        if isinstance(row, dict)
    }
    existing_fill_ids = {
        str(row.get("allocation_id") or "")
        for row in fill_allocations
        if isinstance(row, dict)
    }
    event_by_transaction = {
        str(event.get("transaction_id") or ""): event
        for row in corporate_rows
        for event in row.get("events", [])
        if isinstance(event, dict)
    }
    for row in corporate_rows:
        lineage_id = str(row.get("lineage_id") or "")
        lineage = lineage_by_id.get(lineage_id)
        if lineage is None:
            raise ValueError(
                f"corporate-action lineage is absent from canonical base: {lineage_id}"
            )

        recovery_lots: list[list[Any]] = []
        for source_lot in row.get("sale_lots", []):
            if not isinstance(source_lot, dict):
                continue
            quantity = _exact_decimal(
                source_lot.get("qualifying_filled_quantity", 0)
            )
            if quantity > 0:
                recovery_lots.append(
                    [str(source_lot.get("sale_lot_id") or ""), quantity]
                )

        for source in row.get("buy_sources", []):
            if not isinstance(source, dict):
                continue
            source_id = str(source.get("buy_transaction_id") or "")
            recovery_quantity = _exact_decimal(
                source.get("recovery_allocated_quantity", 0)
            )
            if "normalized_quantity" in source:
                source_quantity = _exact_decimal(source.get("normalized_quantity"))
                non_recovery_quantity = source_quantity
            else:
                non_recovery_quantity = _exact_decimal(
                    source.get("non_recovery_quantity", 0)
                )
                source_quantity = recovery_quantity + non_recovery_quantity
            event = event_by_transaction.get(source_id, {})
            canonical_source = buy_source_by_id.get(source_id)
            if canonical_source is None:
                canonical_source = {
                    "buy_transaction_id": source_id,
                    "tenant_session_id": str(row.get("tenant_session_id") or ""),
                    "account_id": str(row.get("account_id") or ""),
                    "effective_lineage_id": lineage_id,
                }
                buy_sources.append(canonical_source)
                buy_source_by_id[source_id] = canonical_source
            canonical_source.update(
                {
                    "buy_timestamp": (
                        f"{event.get('date')}T00:00:00"
                        if event.get("date")
                        else canonical_source.get("buy_timestamp")
                    ),
                    "source_quantity_exact": _exact_text(source_quantity),
                    "allocated_recovery_quantity_exact": _exact_text(
                        recovery_quantity
                    ),
                    "non_recovery_quantity_exact": _exact_text(
                        non_recovery_quantity
                    ),
                    "unattributed_quantity_exact": "0",
                    "raw_source_quantity_exact": _exact_text(
                        abs(_exact_decimal(event.get("volume")))
                        if event.get("volume") is not None
                        else source_quantity
                    ),
                    "classifications": (
                        ["QUALIFYING_FILLED_RECOVERY"]
                        if recovery_quantity > 0
                        else ["PRE_SALE_OR_CORPORATE_ACTION_CORE_INVENTORY"]
                    ),
                    "evidence_source": "R132_CORPORATE_ACTION_RESOLUTION",
                }
            )

            quantity_to_allocate = recovery_quantity
            for recovery_lot in recovery_lots:
                if quantity_to_allocate <= 0:
                    break
                lot_id = str(recovery_lot[0])
                available = _exact_decimal(recovery_lot[1])
                allocated = min(quantity_to_allocate, available)
                if allocated <= 0:
                    continue
                lot = lot_by_id.get(lot_id)
                if lot is None:
                    raise ValueError(
                        f"corporate-action recovery lot is unknown: {lot_id}"
                    )
                allocation_id = (
                    f"r390-corporate-fill-{source_id}-{lot['sale_transaction_id']}"
                )
                if allocation_id in existing_fill_ids:
                    raise ValueError(
                        "corporate-action recovery allocation is duplicated: "
                        f"{allocation_id}"
                    )
                fill_allocations.append(
                    {
                        "allocation_id": allocation_id,
                        "effective_lineage_id": lineage_id,
                        "buy_transaction_id": source_id,
                        "sale_lot_id": lot_id,
                        "quantity_exact": _exact_text(allocated),
                        "allocation_type": "R132_EXACT_CORPORATE_ACTION_RECOVERY",
                    }
                )
                existing_fill_ids.add(allocation_id)
                recovery_lot[1] = available - allocated
                quantity_to_allocate -= allocated
            if quantity_to_allocate != 0:
                raise ValueError(
                    "corporate-action recovery source cannot be allocated exactly: "
                    f"{source_id}"
                )

        if row.get("verified_non_stop_eligible") is not True:
            continue
        for source_lot in row.get("sale_lots", []):
            if not isinstance(source_lot, dict):
                continue
            quantity = _exact_decimal(
                source_lot.get("verified_non_stop_closure_quantity", 0)
            )
            if quantity <= 0:
                continue
            lot_id = str(source_lot.get("sale_lot_id") or "")
            lot = lot_by_id.get(lot_id)
            if lot is None:
                raise ValueError(f"corporate-action closure lot is unknown: {lot_id}")
            closure_id = f"R390-NON-STOP-CLOSE-{lot['sale_transaction_id']}"
            if closure_id in terminal_closure_ids:
                raise ValueError(
                    f"corporate-action terminal closure is duplicated: {closure_id}"
                )
            terminal_closures.append(
                {
                    "closure_id": closure_id,
                    "decision_id": f"R390-NON-STOP-{lineage_id}",
                    "tenant_session_id": str(row.get("tenant_session_id") or ""),
                    "account_id": str(row.get("account_id") or ""),
                    "identity_key": lineage_id,
                    "orderbook_id": row.get("orderbook_id"),
                    "instrument": row.get("instrument"),
                    "sale_lot_id": lot_id,
                    "sale_transaction_id": str(lot.get("sale_transaction_id") or ""),
                    "terminal_closure_antal_exact": _exact_text(quantity),
                    "canonical_terminal_closure_antal_exact": _exact_text(quantity),
                    "quantity_unit": "NORMALIZED_ANTAL_EXACT",
                    "remaining_antal_after_closure_exact": _exact_text(
                        source_lot.get("remaining_open_quantity", 0)
                    ),
                    "closure_type": "VERIFIED_NON_STOP_ELIGIBLE_CLOSURE",
                    "selected_outcome": "NON_STOP_ELIGIBLE",
                    "classification_time": corporate_action_resolution.get(
                        "generated_at"
                    ),
                    "last_revalidation": corporate_action_resolution.get(
                        "generated_at"
                    ),
                    "contradiction_status": "NONE",
                    "verified_non_stop_eligible": True,
                    "non_stop_basis": row.get("non_stop_basis"),
                    "availability_evidence": copy.deepcopy(
                        row.get("current_avanza_search")
                    ),
                    "corporate_action_resolution": row.get(
                        "corporate_action_resolution"
                    ),
                    "evidence_source": "R132_CORPORATE_ACTION_RESOLUTION",
                    "canonical_application": True,
                }
            )
            terminal_closure_ids.add(closure_id)

    # Canonical lot membership is derived from the promoted closure rows, not
    # trusted from an older checkpoint.
    for lot in lots:
        if not isinstance(lot, dict):
            continue
        lot_id = str(lot.get("sale_lot_id") or "")
        lot["terminal_closure_ids"] = [
            str(closure.get("closure_id") or "")
            for closure in terminal_closures
            if isinstance(closure, dict)
            and str(closure.get("sale_lot_id") or "") == lot_id
        ]

    # A newly booked recovery fill may replace a formerly active source.
    missing_fill_allocations: list[dict[str, Any]] = []
    for remediation_row in remediation_rows:
        key = _row_key(remediation_row)
        mapping = mapping_by_key.get(key)
        if mapping is None:
            raise ValueError(f"remediation identity is absent from the canonical map: {key}")
        lineage_id = str(mapping["effective_lineage_id"])
        for allocation in remediation_row.get("qualifying_fill_allocations", []):
            if not isinstance(allocation, dict):
                continue
            allocation_id = str(allocation.get("allocation_id") or "")
            if not allocation_id or allocation_id in existing_fill_ids:
                continue
            converted = {
                "allocation_id": allocation_id,
                "effective_lineage_id": lineage_id,
                "buy_transaction_id": str(allocation.get("buy_transaction_id") or ""),
                "sale_lot_id": str(allocation.get("sale_lot_id") or ""),
                "quantity_exact": _exact_text(allocation.get("quantity")),
                "allocation_type": str(allocation.get("allocation_method") or "QUALIFYING_FILLED_RECOVERY"),
            }
            fill_allocations.append(converted)
            missing_fill_allocations.append(
                {
                    **converted,
                    "tenant_session_id": key[0],
                    "account_id": key[1],
                    "orderbook_id": key[2],
                    "buy_timestamp": allocation.get("buy_timestamp"),
                    "source_quantity_exact": _exact_text(
                        allocation.get("source_quantity", allocation.get("raw_source_quantity"))
                    ),
                }
            )
            existing_fill_ids.add(allocation_id)

    new_allocations_by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for allocation in missing_fill_allocations:
        new_allocations_by_source[allocation["buy_transaction_id"]].append(allocation)
    for source_id, allocations in new_allocations_by_source.items():
        allocated = sum((_exact_decimal(row["quantity_exact"]) for row in allocations), Decimal("0"))
        source_quantity = _exact_decimal(allocations[0]["source_quantity_exact"])
        if source_id in buy_source_by_id:
            source = buy_source_by_id[source_id]
            source["allocated_recovery_quantity_exact"] = _exact_text(
                _exact_decimal(source.get("allocated_recovery_quantity_exact", 0)) + allocated
            )
            continue
        first = allocations[0]
        buy_source = {
            "buy_transaction_id": source_id,
            "tenant_session_id": first["tenant_session_id"],
            "account_id": first["account_id"],
            "effective_lineage_id": first["effective_lineage_id"],
            "buy_timestamp": first.get("buy_timestamp"),
            "source_quantity_exact": _exact_text(source_quantity),
            "allocated_recovery_quantity_exact": _exact_text(allocated),
            "non_recovery_quantity_exact": _exact_text(source_quantity - allocated),
            "unattributed_quantity_exact": "0",
            "classifications": ["QUALIFYING_FILLED_RECOVERY"],
        }
        buy_sources.append(buy_source)
        buy_source_by_id[source_id] = buy_source

    active_allocations: list[dict[str, Any]] = []
    active_source_groups: dict[str, dict[str, Any]] = {}
    for remediation_row in remediation_rows:
        key = _row_key(remediation_row)
        lineage_id = str(mapping_by_key[key]["effective_lineage_id"])
        for allocation in remediation_row.get("active_recovery_allocations", []):
            if not isinstance(allocation, dict):
                continue
            source_id = str(allocation.get("stop_loss_id") or "")
            converted = {
                "allocation_id": str(allocation.get("allocation_id") or ""),
                "active_recovery_source_id": source_id,
                "effective_lineage_id": lineage_id,
                "sale_lot_id": str(allocation.get("sale_lot_id") or ""),
                "quantity_exact": _exact_text(allocation.get("quantity")),
                "allocation_type": str(allocation.get("allocation_method") or "EXACT_STOP_TO_LOT"),
                "decision_id": allocation.get("decision_id"),
                "strategy_intent": allocation.get("strategy_intent"),
            }
            active_allocations.append(converted)
            source = active_source_groups.setdefault(
                source_id,
                {
                    "active_recovery_source_id": source_id,
                    "tenant_session_id": key[0],
                    "account_id": key[1],
                    "orderbook_id": key[2],
                    "effective_lineage_id": lineage_id,
                    "source_quantity_exact": _exact_text(allocation.get("source_quantity")),
                    "allocated_recovery_quantity_exact": "0",
                    "unattributed_quantity_exact": "0",
                    "classification": "ATTRIBUTED_ACTIVE_RECOVERY",
                },
            )
            source["allocated_recovery_quantity_exact"] = _exact_text(
                _exact_decimal(source["allocated_recovery_quantity_exact"])
                + _exact_decimal(converted["quantity_exact"])
            )

    posted_by_transaction = {
        str(row.get("transaction_id") or ""): row
        for row in posted_sales.get("posted_sale_rows", [])
        if isinstance(row, dict)
    }
    delta_lots = readiness.get("sep2_eth_posted_lots")
    if not isinstance(delta_lots, list) or not delta_lots:
        raise ValueError("R390 readiness does not contain posted lot allocations")
    existing_transaction_ids = {
        str(row.get("sale_transaction_id") or "") for row in lots if isinstance(row, dict)
    }
    for delta in delta_lots:
        if not isinstance(delta, dict):
            raise ValueError("R390 readiness contains a non-object posted lot")
        transaction_id = str(delta.get("transaction_id") or "")
        posted = posted_by_transaction.get(transaction_id)
        if posted is None:
            raise ValueError(f"posted transaction is absent from settlement evidence: {transaction_id}")
        if transaction_id in existing_transaction_ids:
            raise ValueError(f"posted transaction is already present in the canonical base: {transaction_id}")
        key = (
            str(delta.get("tenant") or ""),
            str(delta.get("account_id") or ""),
            str(delta.get("orderbook_id") or ""),
        )
        mapping = mapping_by_key.get(key)
        if mapping is None:
            raise ValueError(f"posted transaction identity is absent from canonical map: {key}")
        lineage_id = str(mapping["effective_lineage_id"])
        lineage = lineage_by_id[lineage_id]
        lot_id = str(delta.get("canonical_lot_id") or "")
        sold_quantity = _exact_decimal(delta.get("sale_antal"))
        active_quantity = _exact_decimal(delta.get("strict_current_sale_active_recovery_antal"))
        remaining_quantity = _exact_decimal(delta.get("current_sale_residual_antal"))
        if sold_quantity != active_quantity + remaining_quantity:
            raise ValueError(f"posted transaction quantity parity failed: {transaction_id}")
        lot = {
            "sale_lot_id": lot_id,
            "sale_transaction_id": transaction_id,
            "effective_lineage_id": lineage_id,
            "source_identity_id": str(mapping["source_identity_id"]),
            "source_scope": "INNER_R17_POSTED_DELTA",
            "sale_timestamp": str(delta.get("trade_timestamp") or ""),
            "raw_sold_quantity_exact": _exact_text(sold_quantity),
            "normalized_sold_quantity_exact": _exact_text(sold_quantity),
            "qualifying_filled_quantity_exact": "0",
            "active_recovery_quantity_exact": _exact_text(active_quantity),
            "terminal_closure_quantity_exact": "0",
            "remaining_open_quantity_exact": _exact_text(remaining_quantity),
            "quantity_normalization_factor_exact": "1",
            "terminal_closure_ids": [],
            "parity_delta_exact": "0",
            "posted_delta": True,
            "replaces_provisional_identity": delta.get("replaces_provisional_identity"),
        }
        lots.append(lot)
        lot_by_id[lot_id] = lot
        lineage.setdefault("sale_lot_ids", []).append(lot_id)
        existing_transaction_ids.add(transaction_id)

        source_id = str(delta.get("qualifying_current_sale_stop_source_id") or "")
        if source_id in active_source_groups:
            raise ValueError(f"posted active recovery source is duplicated: {source_id}")
        active_source_groups[source_id] = {
            "active_recovery_source_id": source_id,
            "tenant_session_id": key[0],
            "account_id": key[1],
            "orderbook_id": key[2],
            "effective_lineage_id": lineage_id,
            "source_quantity_exact": _exact_text(active_quantity),
            "allocated_recovery_quantity_exact": _exact_text(active_quantity),
            "unattributed_quantity_exact": "0",
            "classification": "ATTRIBUTED_ACTIVE_RECOVERY",
            "evidence_transaction_id": transaction_id,
        }
        active_allocations.append(
            {
                "allocation_id": f"r390-active-{key[0]}-{key[1]}-{transaction_id}",
                "active_recovery_source_id": source_id,
                "effective_lineage_id": lineage_id,
                "sale_lot_id": lot_id,
                "quantity_exact": _exact_text(active_quantity),
                "allocation_type": "EXACT_POSTED_SALE_STOP_TO_LOT_R390",
                "decision_id": "ETH-ALL-GAPS-R352-20260902",
                "strategy_intent": "PARTIAL_PARTICIPATION",
            }
        )

    active_sources = sorted(
        active_source_groups.values(),
        key=lambda row: row["active_recovery_source_id"],
    )
    active_allocations.sort(key=lambda row: row["allocation_id"])
    posted_sale_delta_verification = None
    if posted_sale_delta_manifest is not None:
        if posted_sale_delta_manifest.get("schema_version") != 2:
            raise ValueError(
                "full-governance publication requires posted-sale delta schema 2"
            )
        merged = merge_posted_sale_delta_manifest(
            {
                "source_identity_to_lineage_map": mappings,
                "effective_lineages": lineages,
                "immutable_sale_lots": lots,
                "buy_sources": buy_sources,
                "qualifying_fill_allocations": fill_allocations,
                "active_recovery_sources": active_sources,
                "active_recovery_allocations": active_allocations,
                "terminal_closures": terminal_closures,
            },
            posted_sale_delta_manifest,
            corporate_action_resolution=corporate_action_resolution,
            evaluation_time=evaluation_time,
            verified_source_artifacts=verified_receipt_source_artifacts,
        )
        mappings = merged["source_identity_to_lineage_map"]
        lineages = merged["effective_lineages"]
        lots = merged["immutable_sale_lots"]
        buy_sources = merged["buy_sources"]
        fill_allocations = merged["qualifying_fill_allocations"]
        active_sources = merged["active_recovery_sources"]
        active_allocations = merged["active_recovery_allocations"]
        terminal_closures = merged["terminal_closures"]
        posted_sale_delta_verification = merged[
            "posted_sale_delta_verification"
        ]

    source_identity_ids = [str(row.get("source_identity_id") or "") for row in mappings]
    lineage_ids = [str(row.get("effective_lineage_id") or "") for row in lineages]
    lot_ids = [str(row.get("sale_lot_id") or "") for row in lots]
    sale_transaction_ids = [str(row.get("sale_transaction_id") or "") for row in lots]
    current_boundary = raw_boundary.get("current_boundary", {})
    observed_counts = {
        "source_identity_count": len(source_identity_ids),
        "effective_lineage_count": len(lineage_ids),
        "immutable_sale_lot_count": len(lot_ids),
        "unique_sale_transaction_id_count": len(set(sale_transaction_ids)),
        "duplicate_sale_transaction_id_count": len(sale_transaction_ids)
        - len(set(sale_transaction_ids)),
        "missing_sale_transaction_id_count": sum(not value for value in sale_transaction_ids),
    }
    expected_counts = {
        "source_identity_count": current_boundary.get("source_identity_count"),
        "effective_lineage_count": current_boundary.get(
            "effective_lineage_count_from_unchanged_corporate_action_map"
        ),
        "immutable_sale_lot_count": current_boundary.get("immutable_sale_lot_count"),
        "unique_sale_transaction_id_count": current_boundary.get(
            "unique_sale_transaction_id_count"
        ),
        "duplicate_sale_transaction_id_count": current_boundary.get(
            "duplicate_sale_transaction_id_count"
        ),
        "missing_sale_transaction_id_count": current_boundary.get(
            "missing_sale_transaction_id_count"
        ),
    }
    if observed_counts != expected_counts or current_boundary.get("truncation_risk") is not False:
        raise ValueError(
            f"canonical arrays do not match current raw boundary: observed={observed_counts}, expected={expected_counts}"
        )

    raw_contract = {
        **observed_counts,
        "truncation_risk": False,
        "source_identity_set_sha256": _canonical_json_sha256(sorted(source_identity_ids)),
        "source_identity_to_lineage_map_sha256": _canonical_json_sha256(mappings),
        "effective_lineage_set_sha256": _canonical_json_sha256(sorted(lineage_ids)),
        "effective_lineage_content_sha256": _canonical_json_sha256(lineages),
        "sale_transaction_id_set_sha256": _canonical_json_sha256(
            sorted(sale_transaction_ids)
        ),
        "sale_lot_id_set_sha256": _canonical_json_sha256(sorted(lot_ids)),
        "immutable_sale_lot_content_sha256": _canonical_json_sha256(lots),
        "allocation_content_sha256": _canonical_json_sha256(fill_allocations),
        "active_recovery_source_content_sha256": _canonical_json_sha256(active_sources),
        "active_recovery_allocation_content_sha256": _canonical_json_sha256(
            active_allocations
        ),
        "terminal_closure_content_sha256": _canonical_json_sha256(terminal_closures),
        "live_raw_vs_canonical_sale_transaction_id_set_parity": True,
    }
    if posted_sale_delta_verification is not None:
        raw_contract["posted_sale_delta_source_hashes_verified"] = bool(
            posted_sale_delta_verification.get("source_hashes_verified")
        )
        raw_contract["posted_sale_delta_result_content_sha256"] = str(
            posted_sale_delta_verification.get("result_content_sha256") or ""
        )
    open_lots = [
        row for row in lots if _exact_decimal(row.get("remaining_open_quantity_exact", 0)) > 0
    ]
    result = {
        "artifact": "PORTFOLIO_FULL_HISTORY_CANONICAL",
        "schema_version": 2,
        "generated_at": generated_at,
        "timezone": "Europe/Stockholm",
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
            "tracked_repository_mutation": False,
            "authorization_off_both_at_last_readback": True,
        },
        "sources": _source_rows(source_paths, source_sha256),
        "raw_boundary": raw_contract,
        "summary": {
            **observed_counts,
            "buy_source_count": len(buy_sources),
            "qualifying_fill_allocation_count": len(fill_allocations),
            "active_recovery_source_count": len(active_sources),
            "active_recovery_allocation_count": len(active_allocations),
            "terminal_closure_count": len(terminal_closures),
            "open_sale_lot_count": len(open_lots),
            "open_sale_quantity_exact": _exact_text(
                sum(
                    (_exact_decimal(row["remaining_open_quantity_exact"]) for row in open_lots),
                    Decimal("0"),
                )
            ),
            "projected_full_dynamic_row_count": len(projection),
        },
        "source_identity_to_lineage_map": mappings,
        "effective_lineages": lineages,
        "immutable_sale_lots": lots,
        "buy_sources": buy_sources,
        "qualifying_fill_allocations": fill_allocations,
        "active_recovery_sources": active_sources,
        "active_recovery_allocations": active_allocations,
        "terminal_closures": terminal_closures,
        "dynamic_mirror_projection": projection,
        "verification": {
            "raw_boundary_count_parity": True,
            "source_identity_set_complete": True,
            "effective_lineage_set_complete": True,
            "sale_transaction_ids_unique_and_complete": True,
            "posted_delta_inserted_exactly_once": True,
            "active_recovery_sources_fully_attributed": True,
            "older_sale_sources_receive_sep2_credit": False,
            "fixed_checkpoint_counts_used_as_authority": False,
        },
        "governance_result": {
            "full_history_canonical_complete": True,
            "authoritative_dynamic_mirror_complete": False,
            "economic_repair_completion": False,
            "goal_completion_claim": False,
        },
    }
    if posted_sale_delta_verification is not None:
        result["posted_sale_delta_verification"] = copy.deepcopy(
            posted_sale_delta_verification
        )
        manifest_row_count = len(posted_sale_delta_manifest.get("posted_sale_rows", []))
        manifest_transition_count = len(
            posted_sale_delta_manifest.get("active_to_fill_transitions", [])
        )
        result["verification"][
            "posted_sale_delta_manifest_fully_accounted"
        ] = (
            posted_sale_delta_verification["inserted_sale_count"]
            + posted_sale_delta_verification["already_present_sale_count"]
            == manifest_row_count
            and posted_sale_delta_verification["applied_transition_count"]
            + posted_sale_delta_verification["already_present_transition_count"]
            == manifest_transition_count
            and posted_sale_delta_verification["source_hashes_verified"] is True
        )
    return result


def build_full_dynamic_governance_mirror(
    projection: dict[str, Any],
    canonical: dict[str, Any],
    official_close: dict[str, Any],
    eth_plan: dict[str, Any],
    *,
    generated_at: str,
    source_paths: dict[str, Path] | None = None,
    source_sha256: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Bind every effective lineage and close-path row to one dynamic row."""

    if projection.get("artifact") != "PORTFOLIO_R210_R137_FULL_DYNAMIC_MIRROR_PROJECTION":
        raise ValueError("full dynamic projection artifact is invalid")
    if canonical.get("artifact") != "PORTFOLIO_FULL_HISTORY_CANONICAL":
        raise ValueError("full-history canonical artifact is invalid")
    if official_close.get("artifact_id") != "R376_SEP2_ALL_38_OFFICIAL_CLOSE_REACHABILITY":
        raise ValueError("official-close reachability artifact is invalid")
    if eth_plan.get("artifact") != "PORTFOLIO_R352_ETH_ALL_BUYBACK_GAPS_EXACT_PREFLIGHT":
        raise ValueError("ETH governance plan artifact is invalid")

    rows = copy.deepcopy(projection.get("rows", []))
    if not isinstance(rows, list) or not rows:
        raise ValueError("dynamic projection rows are missing")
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
    active_sources_by_lineage: dict[str, list[str]] = defaultdict(list)
    for source in canonical.get("active_recovery_sources", []):
        if isinstance(source, dict):
            active_sources_by_lineage[str(source.get("effective_lineage_id") or "")].append(
                str(source.get("active_recovery_source_id") or "")
            )
    terminal_closures_by_lot: dict[str, list[str]] = defaultdict(list)
    for closure in canonical.get("terminal_closures", []):
        if isinstance(closure, dict):
            terminal_closures_by_lot[str(closure.get("sale_lot_id") or "")].append(
                str(closure.get("closure_id") or "")
            )
    official_rows = [row for row in official_close.get("rows", []) if isinstance(row, dict)]
    official_by_key = {
        (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
            str(row.get("orderbook_id") or ""),
        ): row
        for row in official_rows
    }
    if len(official_by_key) != len(official_rows):
        raise ValueError("official-close reachability identities are duplicated")

    exact_cycle_state = eth_plan.get("exact_cycle_state", {})
    mirrored_lineages: list[str] = []
    mirrored_sources: list[str] = []
    mirrored_lots: list[str] = []
    attached_official: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("dynamic projection contains a non-object row")
        lineage_ids = [
            str(value)
            for value in row.get("r137_canonical_lineage_ids", [])
            if str(value)
        ]
        row["r390_dynamic_row_id"] = (
            "lineage::" + "|".join(lineage_ids)
            if lineage_ids
            else "current::"
            + "/".join(
                (
                    str(row.get("tenant_session_id") or ""),
                    str(row.get("account_id") or ""),
                    f"orderbook-{row.get('orderbook_id')}",
                )
            )
        )
        source_ids: list[str] = []
        lot_ids: list[str] = []
        for lineage_id in lineage_ids:
            lineage = lineage_by_id.get(lineage_id)
            if lineage is None:
                raise ValueError(f"dynamic row references an unknown lineage: {lineage_id}")
            source_ids.extend(str(value) for value in lineage.get("source_identity_ids", []))
            lot_ids.extend(str(value) for value in lineage.get("sale_lot_ids", []))
        lots = [lot_by_id[lot_id] for lot_id in lot_ids]
        open_lot_ids = [
            lot_id
            for lot_id in lot_ids
            if _exact_decimal(lot_by_id[lot_id].get("remaining_open_quantity_exact", 0)) > 0
        ]
        totals = {
            "normalized_sold_quantity_exact": _exact_text(
                sum((_exact_decimal(value["normalized_sold_quantity_exact"]) for value in lots), Decimal("0"))
            ),
            "qualifying_filled_quantity_exact": _exact_text(
                sum((_exact_decimal(value["qualifying_filled_quantity_exact"]) for value in lots), Decimal("0"))
            ),
            "active_recovery_quantity_exact": _exact_text(
                sum((_exact_decimal(value["active_recovery_quantity_exact"]) for value in lots), Decimal("0"))
            ),
            "terminal_closure_quantity_exact": _exact_text(
                sum((_exact_decimal(value["terminal_closure_quantity_exact"]) for value in lots), Decimal("0"))
            ),
            "remaining_open_quantity_exact": _exact_text(
                sum((_exact_decimal(value["remaining_open_quantity_exact"]) for value in lots), Decimal("0"))
            ),
        }
        row["r390_full_history"] = {
            "effective_lineage_ids": lineage_ids,
            "source_identity_ids": source_ids,
            "sale_lot_ids": lot_ids,
            "open_sale_lot_ids": open_lot_ids,
            "active_recovery_source_ids": sorted(
                source_id
                for lineage_id in lineage_ids
                for source_id in active_sources_by_lineage.get(lineage_id, [])
            ),
            "terminal_closure_ids": [
                closure_id
                for lot_id in lot_ids
                for closure_id in terminal_closures_by_lot.get(lot_id, [])
            ],
            **totals,
        }
        mirrored_lineages.extend(lineage_ids)
        mirrored_sources.extend(source_ids)
        mirrored_lots.extend(lot_ids)

        key = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
            str(row.get("orderbook_id") or ""),
        )
        close_row = official_by_key.get(key)
        if close_row is not None:
            row["r390_official_close_reachability"] = copy.deepcopy(close_row)
            attached_official.append(close_row)
            if close_row.get("state") in {
                "CURRENT_STAGE_REACHED_UNSERVED_REPAIR",
                "HISTORICAL_STAGE_REACHED_REBOUNDED_REPAIR",
            }:
                row["buyback_coverage_state"] = "REPAIR_REQUIRED"
                row["low_exposure_decision"] = "REPAIR_REQUIRED"
                row["r390_missed_crossing_preserved"] = True

        if str(row.get("orderbook_id") or "") == "791709" and key[0] in exact_cycle_state:
            cycle = exact_cycle_state[key[0]]
            posted_lots = [lot_id for lot_id in open_lot_ids if lot_by_id[lot_id].get("posted_delta") is True]
            older_lots = [lot_id for lot_id in open_lot_ids if lot_id not in posted_lots]
            components = [
                {
                    "component_id": f"{key[0]}-{key[1]}-791709-pre-sep2-residual",
                    "state": "LADDER_DORMANT",
                    "economic_state": "BUILD_REVIEW",
                    "exact_open_sale_lot_ids": older_lots,
                    "target_rebuild_quantity": int(cycle["older_open_quantity"]),
                    "stages_percent_below_sold_marker": list(
                        cycle["older_dormant_stages_percent"]
                    ),
                    "stage_quantities": list(cycle["older_dormant_quantities"]),
                    "promotion_evidence": "Fresh exact named-instrument quote, reversal, volatility, factor, capacity, churn, spread and full-friction preflight.",
                },
                {
                    "component_id": f"{key[0]}-{key[1]}-791709-sep2-residual",
                    "state": "LADDER_DORMANT",
                    "economic_state": "BUILD_REVIEW",
                    "exact_open_sale_lot_ids": posted_lots,
                    "target_rebuild_quantity": int(cycle["sep2_residual_dormant_quantity"]),
                    "stages_percent_below_sold_marker": list(
                        cycle["sep2_residual_dormant_stages_percent"]
                    ),
                    "stage_quantities": list(cycle["sep2_residual_dormant_quantities"]),
                    "promotion_evidence": "Fresh exact named-instrument quote, reversal, volatility, factor, capacity, churn, spread and full-friction preflight.",
                },
            ]
            component_target = sum(value["target_rebuild_quantity"] for value in components)
            if _exact_decimal(totals["remaining_open_quantity_exact"]) != component_target:
                raise ValueError(f"ETH component residual parity failed for {key}")
            for component in components:
                if sum(component["stage_quantities"]) != component["target_rebuild_quantity"]:
                    raise ValueError(f"ETH component stage parity failed for {component['component_id']}")
            row["latest_recent_sale_date"] = "2026-09-02"
            row["sale_lot_ids"] = lot_ids
            row["open_sale_lot_ids"] = open_lot_ids
            row["sale_attributed_active_buy_quantity"] = int(
                _exact_decimal(totals["active_recovery_quantity_exact"])
            )
            row["target_rebuild_quantity"] = component_target
            row["stages_percent_below_sold_marker"] = "SEE_R390_RECOVERY_COMPONENTS"
            row["stage_quantities"] = None
            row["buyback_coverage_state"] = "LADDER_DORMANT"
            row["coverage_reason"] = (
                "ETH complete account history is split into exact stock-specific recovery components. "
                "Every remaining unit is governed by an individually recorded dormant percentage ladder, "
                "while active recovery sources retain exact sale-lot attribution and older sources receive no September 2 credit."
            )
            row["exact_next_gate"] = (
                "Revalidate named ETH catalyst, support or reversal, volatility, factor capacity, duplicate state, "
                "hard churn, spread and full friction before promoting any dormant component."
            )
            row["r390_recovery_components"] = components

    canonical_lineage_ids = [
        str(row.get("effective_lineage_id") or "")
        for row in canonical.get("effective_lineages", [])
        if isinstance(row, dict)
    ]
    canonical_source_ids = [
        str(row.get("source_identity_id") or "")
        for row in canonical.get("source_identity_to_lineage_map", [])
        if isinstance(row, dict)
    ]
    canonical_lot_ids = [
        str(row.get("sale_lot_id") or "")
        for row in canonical.get("immutable_sale_lots", [])
        if isinstance(row, dict)
    ]
    if Counter(mirrored_lineages) != Counter(canonical_lineage_ids):
        raise ValueError("dynamic mirror does not contain every canonical lineage exactly once")
    if Counter(mirrored_sources) != Counter(canonical_source_ids):
        raise ValueError("dynamic mirror does not contain every source identity exactly once")
    if Counter(mirrored_lots) != Counter(canonical_lot_ids):
        raise ValueError("dynamic mirror does not contain every sale lot exactly once")
    if Counter(_canonical_json_sha256(row) for row in attached_official) != Counter(
        _canonical_json_sha256(row) for row in official_rows
    ):
        raise ValueError("dynamic mirror does not attach every official-close row exactly once")

    close_states = Counter(str(row.get("state") or "") for row in official_rows)
    return {
        "artifact": "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR",
        "schema_version": 2,
        "generated_at": generated_at,
        "timezone": "Europe/Stockholm",
        "status": "ACTIVE_REPAIR_REQUIRED",
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
            "tracked_repository_mutation": False,
            "authoritative_dynamic_ledger": True,
        },
        "sources": _source_rows(source_paths, source_sha256),
        "canonical_contract": {
            "artifact": canonical.get("artifact"),
            "generated_at": canonical.get("generated_at"),
            "payload_sha256": _canonical_json_sha256(canonical),
            "source_identity_count": len(canonical_source_ids),
            "effective_lineage_count": len(canonical_lineage_ids),
            "immutable_sale_lot_count": len(canonical_lot_ids),
        },
        "official_close_contract": {
            "artifact_id": official_close.get("artifact_id"),
            "generated_at": official_close.get("generated_at"),
            "payload_sha256": _canonical_json_sha256(official_close),
            "row_count": len(official_rows),
            "row_identity_set_sha256": _canonical_json_sha256(
                sorted(
                    [
                        [
                            str(row.get("tenant_session_id") or ""),
                            str(row.get("account_id") or ""),
                            str(row.get("orderbook_id") or ""),
                        ]
                        for row in official_rows
                    ]
                )
            ),
            "later_rebound_erases_crossing": False,
        },
        "summary": {
            "dynamic_row_count": len(rows),
            "mirrored_effective_lineage_count": len(mirrored_lineages),
            "mirrored_source_identity_count": len(mirrored_sources),
            "mirrored_immutable_sale_lot_count": len(mirrored_lots),
            "official_close_row_count": len(attached_official),
            "current_unserved_crossing_rows": close_states[
                "CURRENT_STAGE_REACHED_UNSERVED_REPAIR"
            ],
            "historical_rebounded_repair_rows": close_states[
                "HISTORICAL_STAGE_REACHED_REBOUNDED_REPAIR"
            ],
            "buyback_coverage_state_counts": dict(
                Counter(str(row.get("buyback_coverage_state") or "") for row in rows)
            ),
        },
        "rows": rows,
        "verification": {
            "every_effective_lineage_mirrored_once": True,
            "every_source_identity_mirrored_once": True,
            "every_sale_lot_mirrored_once": True,
            "every_official_close_row_attached_once": True,
            "missed_crossings_preserved_after_rebound": True,
            "fixed_checkpoint_counts_used_as_authority": False,
        },
        "blockers": list(
            projection.get("governance_result", {}).get("blockers_retained", [])
        ),
        "objective_complete": False,
    }


def _stage_verified_json(target: Path, payload: dict[str, Any]) -> tuple[Path, str]:
    """Write, fsync, reparse, and hash a JSON payload beside its target."""

    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, staged_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".staged", dir=target.parent
    )
    staged = Path(staged_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        reparsed = _load_json(staged)
        if _canonical_json_sha256(reparsed) != _canonical_json_sha256(payload):
            raise ValueError(f"staged JSON content mismatch: {target}")
        return staged, _file_sha256(staged)
    except Exception:
        staged.unlink(missing_ok=True)
        raise


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publish_verified_json_pair(
    first_target: Path,
    first_staged: Path,
    second_target: Path,
    second_staged: Path,
) -> None:
    """Promote two prevalidated files with rollback if either replace fails."""

    backups: dict[Path, Path] = {}
    published: list[Path] = []
    try:
        for target in (first_target, second_target):
            if target.exists():
                descriptor, backup_name = tempfile.mkstemp(
                    prefix=f".{target.name}.", suffix=".backup", dir=target.parent
                )
                os.close(descriptor)
                backup = Path(backup_name)
                backup.unlink()
                os.replace(target, backup)
                backups[target] = backup
        for target, staged in (
            (first_target, first_staged),
            (second_target, second_staged),
        ):
            os.replace(staged, target)
            published.append(target)
        for parent in {first_target.parent, second_target.parent}:
            _fsync_directory(parent)
    except Exception:
        for target in published:
            target.unlink(missing_ok=True)
        for target, backup in backups.items():
            if backup.exists():
                os.replace(backup, target)
        for parent in {first_target.parent, second_target.parent}:
            _fsync_directory(parent)
        raise
    else:
        for backup in backups.values():
            backup.unlink(missing_ok=True)
        for parent in {first_target.parent, second_target.parent}:
            _fsync_directory(parent)
    finally:
        first_staged.unlink(missing_ok=True)
        second_staged.unlink(missing_ok=True)


def _write_verified_json(path: Path, payload: dict[str, Any]) -> str:
    """Durably write and verify one JSON file inside an unpublished directory."""

    encoded = (
        json.dumps(payload, indent=2, ensure_ascii=True).encode("utf-8") + b"\n"
    )
    with path.open("xb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    raw = path.read_bytes()
    reparsed = json.loads(raw)
    if not isinstance(reparsed, dict) or _canonical_json_sha256(reparsed) != (
        _canonical_json_sha256(payload)
    ):
        raise ValueError(f"staged JSON content mismatch: {path}")
    return hashlib.sha256(raw).hexdigest()


def _five_role_source_id(row: dict[str, Any]) -> str:
    for field in (
        "active_recovery_source_id",
        "buy_source_id",
        "source_id",
        "source_buy_id",
    ):
        value = str(row.get(field) or "")
        if value:
            return value
    return ""


def _five_role_first_exact(
    row: dict[str, Any], fields: tuple[str, ...], default: Decimal | None = None
) -> Decimal | None:
    for field in fields:
        if row.get(field) not in (None, ""):
            value = _exact_decimal(row[field])
            if not value.is_finite() or value < 0:
                raise ValueError(f"{field} must be a nonnegative finite quantity")
            return value
    return default


def _five_role_source_path(value: Any) -> Path:
    path = Path(str(value or ""))
    if not str(path):
        raise ValueError("five-role source path is missing")
    return path if path.is_absolute() else ROOT / path


def _pin_five_role_source_bindings(
    source_bindings: Any,
) -> list[dict[str, Any]]:
    """Read every source once and bind its current raw and payload hashes."""

    if not isinstance(source_bindings, list) or not source_bindings:
        raise ValueError("five-role source_bindings must be a nonempty array")
    normalized: list[dict[str, Any]] = []
    identities: set[tuple[str, str]] = set()
    for index, binding in enumerate(source_bindings):
        if not isinstance(binding, dict):
            raise ValueError(f"five-role source binding {index} is not an object")
        role = str(binding.get("role") or "").strip()
        path = _five_role_source_path(binding.get("path"))
        if not role or path.is_symlink() or not path.is_file():
            raise ValueError(f"five-role source binding {index} is invalid")
        payload, raw_sha256, raw = _load_json_bytes_once_raw(path)
        expected_raw = str(
            binding.get("raw_sha256") or binding.get("sha256") or ""
        )
        payload_sha256 = _canonical_json_sha256(payload)
        expected_payload = str(binding.get("payload_sha256") or "")
        if expected_raw and expected_raw != raw_sha256:
            raise ValueError(f"five-role source raw hash changed: {path}")
        if expected_payload and expected_payload != payload_sha256:
            raise ValueError(f"five-role source payload hash changed: {path}")
        rendered_path = _relative_source(path)
        identity = (role, rendered_path)
        if identity in identities:
            raise ValueError(f"five-role source binding is duplicated: {identity}")
        identities.add(identity)
        row = {
            "role": role,
            "path": rendered_path,
            "raw_sha256": raw_sha256,
            "payload_sha256": payload_sha256,
            "byte_size": len(raw),
        }
        if binding.get("purpose") not in (None, ""):
            row["purpose"] = str(binding["purpose"])
        normalized.append(row)
    return sorted(normalized, key=lambda row: (row["role"], row["path"]))


def _recheck_five_role_source_bindings(
    source_bindings: list[dict[str, Any]],
) -> None:
    """Detect source drift immediately before the current-pointer swap."""

    for binding in source_bindings:
        path = _five_role_source_path(binding.get("path"))
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"five-role source disappeared: {path}")
        payload, raw_sha256 = _load_json_bytes_once(path)
        if (
            raw_sha256 != binding.get("raw_sha256")
            or _canonical_json_sha256(payload) != binding.get("payload_sha256")
        ):
            raise RuntimeError(f"five-role source changed during publication: {path}")


def _five_role_bundle_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    rows = payload.get("sources")
    if rows is None:
        rows = payload.get("calls")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return []
    return rows


def _five_role_native_semantic_role(row: dict[str, Any]) -> str:
    tool = str(row.get("tool") or "")
    if tool == "avanza_capabilities":
        purpose = str(row.get("purpose") or "")
        if purpose == "final_live_authorization_readback":
            return "FINAL_AUTHORIZATION_READBACK"
        if purpose:
            raise ValueError(
                f"native MCP capabilities source has an unknown purpose: {purpose}"
            )
        return "INITIAL_CAPABILITY_STATE"
    return FIVE_ROLE_NATIVE_TOOL_SEMANTICS.get(tool, "")


def _five_role_native_result_surface(result: Any) -> Any:
    """Unwrap the standard MCP success envelope without accepting errors."""

    if isinstance(result, dict) and result.get("ok") is True and "result" in result:
        return result.get("result")
    return result


def _five_role_native_authorization_off(surface: Any, account_id: str) -> bool:
    """Require one capability surface to prove exact account scope and auth OFF."""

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


def _five_role_native_semantic_result_valid(
    semantic_role: str, result: Any, account_id: str
) -> bool:
    """Require each declared native semantic role to prove its actual surface."""

    surface = _five_role_native_result_surface(result)
    if semantic_role == "ACCOUNT_INVENTORY":
        return isinstance(surface, list) and any(
            isinstance(row, dict)
            and str(row.get("ID") or row.get("account_id") or "") == account_id
            for row in surface
        )
    if not isinstance(surface, dict):
        return False
    observed_account = str(
        surface.get("account_id") or surface.get("selected_account_id") or account_id
    )
    if observed_account != account_id:
        return False
    if semantic_role in {
        "INITIAL_CAPABILITY_STATE",
        "FINAL_AUTHORIZATION_READBACK",
    }:
        return _five_role_native_authorization_off(surface, account_id)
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
            and _five_role_native_authorization_off(
                surface.get("capabilities"), account_id
            )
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


def _five_role_native_transaction_boundary_valid(
    row: dict[str, Any], result: Any, account_id: str
) -> bool:
    """Require complete exact-account raw BUY/SELL chronology for one bundle."""

    surface = _five_role_native_result_surface(result)
    args = row.get("args")
    if not isinstance(surface, dict) or not isinstance(args, dict):
        return False
    raw_payload = surface.get("raw_payload")
    raw_scope = surface.get("raw_scope")
    transactions = surface.get("transactions")
    raw_transactions = (
        raw_payload.get("transactions") if isinstance(raw_payload, dict) else None
    )
    return (
        str(surface.get("account_id") or "") == account_id
        and surface.get("executed_only") is True
        and args.get("include_raw") is True
        and args.get("executed_only") is True
        and args.get("max_elements") == 1000
        and args.get("types") == ["BUY", "SELL"]
        and surface.get("max_elements") == 1000
        and surface.get("truncation_risk") is False
        and isinstance(transactions, list)
        and isinstance(raw_transactions, list)
        and all(isinstance(transaction, dict) for transaction in raw_transactions)
        and surface.get("returned_count") == len(transactions)
        and surface.get("fetched_count") == len(raw_transactions)
        and isinstance(raw_scope, dict)
        and raw_scope.get("exact_account_scope") is True
        and str(raw_scope.get("account_id") or "") == account_id
        and raw_scope.get("foreign_rows_filtered") == 0
        and all(str(transaction.get("id") or "") for transaction in raw_transactions)
    )


def _five_role_bundle_paper_mode_consistent(payload: dict[str, Any]) -> bool:
    """Observe paper mode without treating it as read-only publication authority."""

    safety = payload.get("safety_state")
    root = payload.get("live_authorization_state")
    base = safety if isinstance(safety, dict) else root
    if not isinstance(base, dict) or type(base.get("paper_trading_enabled")) is not bool:
        return False
    mode = base["paper_trading_enabled"]
    surfaces = [payload, root, safety]
    roles = set()
    rows = _five_role_bundle_rows(payload)
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict):
            return False
        role = _five_role_native_semantic_role(row)
        if role not in {"INITIAL_CAPABILITY_STATE", "FINAL_AUTHORIZATION_READBACK", "LIVE_PORTFOLIO_SNAPSHOT"}:
            continue
        roles.add(role)
        result = row.get("result")
        if result is None:
            result = row.get("structured_result")
        surface = _five_role_native_result_surface(result)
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


def _five_role_bundle_authorization_off(payload: dict[str, Any]) -> bool:
    authorization_state = payload.get("live_authorization_state")
    if not isinstance(authorization_state, dict):
        return False
    nested = authorization_state.get("live_authorization")
    authorization = nested if isinstance(nested, dict) else authorization_state
    if (
        authorization.get("authorization_state") != "NONE"
        or type(authorization.get("authorized_account_count")) is not int
        or authorization.get("authorized_account_count") != 0
        or authorization.get("authorized_accounts") != []
        or authorization.get("live_trading") is not False
    ):
        return False
    safety = payload.get("safety_state")
    if isinstance(safety, dict):
        return (
            type(safety.get("paper_trading_enabled")) is bool
            and safety.get("can_place_live_orders") is False
            and safety.get("can_cancel_live_orders") is False
        )
    return type(authorization_state.get("paper_trading_enabled")) is bool and all(
        authorization_state.get(field) is False
        for field in (
            "live_trading_allowed_for_this_session",
            "live_trading_allowed_for_account",
            "can_place_live_orders",
            "can_cancel_live_orders",
        )
    )


def _five_role_native_account_bindings(
    source_bindings: list[dict[str, Any]], evaluation_time: datetime
) -> list[dict[str, Any]]:
    """Bind the exact dual-account, thirteen-call native-MCP evidence set."""

    found: dict[tuple[str, str], dict[str, Any]] = {}
    required = set(FIVE_ROLE_REQUIRED_NATIVE_SCOPES)
    for binding in source_bindings:
        path = _five_role_source_path(binding.get("path"))
        payload, raw_sha256 = _load_json_bytes_once(path)
        if raw_sha256 != binding.get("raw_sha256"):
            raise ValueError(f"native MCP account bundle raw hash changed: {path}")
        scope = payload.get("scope")
        if not isinstance(scope, dict):
            continue
        identity = (
            str(scope.get("tenant_session_id") or ""),
            str(scope.get("account_id") or ""),
        )
        if identity not in required:
            continue
        rows = _five_role_bundle_rows(payload)
        if not rows:
            continue
        if identity in found:
            raise ValueError(f"duplicate native MCP account bundle: {identity}")
        if len(rows) != FIVE_ROLE_REQUIRED_NATIVE_SOURCE_COUNT:
            raise ValueError(
                f"native MCP account bundle must contain exactly 13 sources: {identity}"
            )
        if any(
            row.get("ok") is not True
            if "ok" in row
            else row.get("is_error") is not False
            for row in rows
        ):
            raise ValueError(f"native MCP account bundle contains a failed source: {identity}")
        declared_count = payload.get("source_count")
        successful_count = payload.get("successful_source_count")
        failure_count = payload.get("failed_sources", payload.get("source_failures"))
        if declared_count not in (None, len(rows)) or successful_count not in (
            None,
            len(rows),
        ) or failure_count not in (None, 0, []):
            raise ValueError(f"native MCP account bundle count mismatch: {identity}")
        for row in rows:
            args = row.get("args")
            if not isinstance(args, dict):
                raise ValueError(f"native MCP source args are missing: {identity}")
            if str(args.get("tenant_session_id") or "") != identity[0]:
                raise ValueError(f"native MCP source tenant scope mismatch: {identity}")
            account_id = str(args.get("account_id") or "")
            if account_id and account_id != identity[1]:
                raise ValueError(f"native MCP source account scope mismatch: {identity}")
            result = row.get("result")
            if result is None:
                result = row.get("structured_result")
            if not isinstance(result, dict):
                raise ValueError(f"native MCP source payload is missing: {identity}")
            if row.get("transport_is_error") not in (None, False) or row.get(
                "parse_error"
            ) not in (None, ""):
                raise ValueError(f"native MCP source transport is invalid: {identity}")
        generated_at = _posted_delta_aware_timestamp(
            payload.get("generated_at"), f"native MCP bundle generated_at {identity}"
        )
        if (
            generated_at > evaluation_time
            or evaluation_time - generated_at > FIVE_ROLE_NATIVE_MAX_AGE
            or generated_at.astimezone(STOCKHOLM).date()
            != evaluation_time.astimezone(STOCKHOLM).date()
        ):
            raise ValueError(f"native MCP account bundle is not same-day current: {identity}")
        if not _five_role_bundle_authorization_off(payload) or not _five_role_bundle_paper_mode_consistent(payload):
            raise ValueError(f"native MCP account authorization is not off: {identity}")
        semantic_bindings: list[dict[str, Any]] = []
        observed_semantics: set[str] = set()
        for source_index, row in enumerate(rows):
            semantic_role = _five_role_native_semantic_role(row)
            if not semantic_role or semantic_role in observed_semantics:
                raise ValueError(
                    f"native MCP semantic source role is missing or ambiguous: {identity}"
                )
            observed_semantics.add(semantic_role)
            result = row.get("result")
            if result is None:
                result = row.get("structured_result")
            if not _five_role_native_semantic_result_valid(
                semantic_role, result, identity[1]
            ):
                raise ValueError(
                    "native MCP semantic source payload is invalid: "
                    f"{identity}/{semantic_role}"
                )
            if semantic_role == "TRANSACTION_CHRONOLOGY" and not (
                _five_role_native_transaction_boundary_valid(
                    row, result, identity[1]
                )
            ):
                raise ValueError(
                    "native MCP raw transaction boundary is incomplete: "
                    f"{identity}"
                )
            semantic_bindings.append(
                {
                    "semantic_role": semantic_role,
                    "tool": str(row.get("tool") or ""),
                    "source_index": source_index,
                    "args_sha256": _canonical_json_sha256(row["args"]),
                    "payload_sha256": _canonical_json_sha256(result),
                }
            )
        if observed_semantics != set(FIVE_ROLE_REQUIRED_NATIVE_SEMANTIC_ROLES):
            missing = sorted(
                set(FIVE_ROLE_REQUIRED_NATIVE_SEMANTIC_ROLES)
                - observed_semantics
            )
            extra = sorted(
                observed_semantics - set(FIVE_ROLE_REQUIRED_NATIVE_SEMANTIC_ROLES)
            )
            raise ValueError(
                "native MCP semantic source set differs from required roles: "
                f"{identity}; missing={missing}; extra={extra}"
            )
        semantic_bindings.sort(key=lambda row: row["semantic_role"])
        found[identity] = {
            "tenant_session_id": identity[0],
            "account_id": identity[1],
            "source_count": len(rows),
            "successful_source_count": len(rows),
            "authorization_off": True,
            "generated_at": generated_at.isoformat(timespec="seconds"),
            "binding_role": str(binding.get("role") or ""),
            "path": str(binding.get("path") or ""),
            "raw_sha256": str(binding.get("raw_sha256") or ""),
            "payload_sha256": str(binding.get("payload_sha256") or ""),
            "semantic_source_roles": list(FIVE_ROLE_REQUIRED_NATIVE_SEMANTIC_ROLES),
            "semantic_source_bindings": semantic_bindings,
            "semantic_source_binding_set_sha256": _canonical_json_sha256(
                semantic_bindings
            ),
        }
    if set(found) != required:
        missing = sorted(required - set(found))
        raise ValueError(f"native MCP exact account bundle is missing: {missing}")
    return [found[identity] for identity in FIVE_ROLE_REQUIRED_NATIVE_SCOPES]


def _five_role_native_binding(native_mcp_binding: Any) -> dict[str, str]:
    if not isinstance(native_mcp_binding, dict):
        raise ValueError("native_mcp_binding must be an object")
    aliases = {
        "native_mcp_generation_id": ("native_mcp_generation_id", "generation_id"),
        "native_mcp_declared_source_set_sha256": (
            "native_mcp_declared_source_set_sha256",
            "declared_source_set_sha256",
            "source_set_sha256",
        ),
        "native_mcp_consumer_binding_set_sha256": (
            "native_mcp_consumer_binding_set_sha256",
            "consumer_binding_set_sha256",
        ),
    }
    normalized: dict[str, str] = {}
    for target, fields in aliases.items():
        value = next(
            (str(native_mcp_binding.get(field) or "") for field in fields if native_mcp_binding.get(field)),
            "",
        )
        if not value or (target.endswith("sha256") and not _publication_sha256(value)):
            raise ValueError(f"native MCP binding is missing {target}")
        normalized[target] = value
    return normalized


def _five_role_native_active_buy_sources(
    source_bindings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Read exact current BUY stop inventory from both bound native surfaces."""

    observed: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for binding in source_bindings:
        payload, raw_sha256 = _load_json_bytes_once(
            _five_role_source_path(binding.get("path"))
        )
        if raw_sha256 != binding.get("raw_sha256"):
            raise ValueError("native active BUY bound source hash changed")
        scope = payload.get("scope")
        if not isinstance(scope, dict):
            continue
        identity = (
            str(scope.get("tenant_session_id") or ""),
            str(scope.get("account_id") or ""),
        )
        if identity not in FIVE_ROLE_REQUIRED_NATIVE_SCOPES:
            continue
        calls = _five_role_bundle_rows(payload)
        if len(calls) != FIVE_ROLE_REQUIRED_NATIVE_SOURCE_COUNT:
            continue
        if identity in observed:
            raise ValueError(f"duplicate native active BUY account bundle: {identity}")
        surfaces: dict[str, dict[str, dict[str, Any]]] = {}
        for tool, container in (
            ("avanza_live_snapshot", "stoplosses"),
            ("avanza_ongoing_orders", "stoplosses"),
        ):
            matches = [row for row in calls if row.get("tool") == tool]
            if len(matches) != 1:
                raise ValueError(f"native active BUY {tool} source is missing: {identity}")
            result = matches[0].get("result", matches[0].get("structured_result"))
            surface = _five_role_native_result_surface(result)
            if not isinstance(surface, dict):
                raise ValueError(f"native active BUY {tool} surface is invalid: {identity}")
            rows = surface.get(container)
            if tool == "avanza_live_snapshot" and isinstance(rows, dict):
                rows = rows.get("stoplosses")
            if not isinstance(rows, list):
                raise ValueError(f"native active BUY {tool} rows are unavailable: {identity}")
            by_id: dict[str, dict[str, Any]] = {}
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError(f"native active BUY {tool} row is invalid: {identity}")
                if str(row.get("side") or "").upper() != "BUY" or str(
                    row.get("status") or ""
                ).upper() != "ACTIVE":
                    continue
                source_id = str(row.get("stop_loss_id") or "")
                orderbook_id = str(row.get("orderbook_id") or "")
                account_id = str(row.get("account_id") or "")
                quantity = _five_role_first_exact(row, ("volume",))
                if (
                    not source_id
                    or source_id in by_id
                    or not orderbook_id
                    or account_id != identity[1]
                    or quantity is None
                    or quantity <= 0
                ):
                    raise ValueError(f"native active BUY identity/quantity is invalid: {identity}")
                by_id[source_id] = {
                    "source_id": source_id,
                    "tenant_session_id": identity[0],
                    "account_id": identity[1],
                    "orderbook_id": orderbook_id,
                    "quantity_exact": _exact_text(quantity),
                    "side": "BUY",
                    "status": "ACTIVE",
                }
            surfaces[tool] = by_id
        if surfaces["avanza_live_snapshot"] != surfaces["avanza_ongoing_orders"]:
            raise ValueError(f"native active BUY snapshot/ongoing state differs: {identity}")
        observed[identity] = list(surfaces["avanza_live_snapshot"].values())
    if set(observed) != set(FIVE_ROLE_REQUIRED_NATIVE_SCOPES):
        raise ValueError("native active BUY exact dual-account inventory is incomplete")
    return sorted(
        (row for rows in observed.values() for row in rows),
        key=lambda row: (
            row["tenant_session_id"], row["account_id"],
            row["orderbook_id"], row["source_id"],
        ),
    )


ABSENT_BUY_RETIREMENT_ARTIFACT = "PORTFOLIO_ABSENT_ACTIVE_BUY_RESERVATION_RETIREMENTS"
ABSENT_BUY_RETIREMENT_EVENT = "ACTIVE_BUY_SOURCE_ABSENT_RESERVATION_RELEASED"


def _five_role_has_ambiguous_buy_execution(value: Any, orderbook_id: str, *, execution_context: bool = False,
         recent_fill_surface: bool = False) -> bool:
    """Any possible same-book BUY execution blocks absence-based retirement.

    Quantity equality is deliberately irrelevant. Distinct ACTIVE orders are
    not execution evidence; partial fills remain evidence after cancellation.
    """
    if isinstance(value, list):
        return any(_five_role_has_ambiguous_buy_execution(row, orderbook_id, execution_context=execution_context,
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
        if _five_role_has_ambiguous_buy_execution(child, orderbook_id, execution_context=child_context,
                recent_fill_surface=recent_fill_surface):
            return True
    return False


def _five_role_apply_absent_source_retirements(
    preimage: dict[str, Any], source_bindings: list[dict[str, Any]],
    evaluation_time: datetime, conflicting_source_ids: set[str],
) -> list[dict[str, Any]]:
    """Release a complete obsolete reservation, never infer execution from absence."""
    manifests = []
    bound = {}
    for binding in source_bindings:
        payload, raw_hash = _load_json_bytes_once(_five_role_source_path(binding.get("path")))
        if raw_hash != binding.get("raw_sha256"):
            raise ValueError("absent-source bound evidence hash changed")
        bound[str(binding["path"])] = (payload, raw_hash)
        if payload.get("artifact") == ABSENT_BUY_RETIREMENT_ARTIFACT:
            manifests.append(payload)
    if not manifests:
        if preimage.get("source_transition_evidence", {}).get("absent_retirement_events"):
            raise ValueError("absent-source historical receipt is no longer pinned")
        return []
    if len(manifests) != 1:
        raise ValueError("absent-source retirement manifest is duplicated")
    manifest = manifests[0]
    rows = manifest.get("retirements")
    if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1 or not isinstance(rows, list) or not rows:
        raise ValueError("absent-source retirement manifest is invalid")
    # Require a complete fresh dual-account generation, not filtered ACTIVE rows.
    validated_bundles = _five_role_native_account_bindings(source_bindings, evaluation_time)
    validated_paths = {(x["tenant_session_id"], x["account_id"], x["path"], x["raw_sha256"]) for x in validated_bundles}
    state = copy.deepcopy(preimage)
    history = state.setdefault("active_source_lifecycle_history", [])
    if not isinstance(history, list):
        raise ValueError("absent-source lifecycle history is invalid")
    seen_ids: set[str] = set()
    seen_sources: set[str] = set()
    seen_lots: set[str] = set()
    events = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "event_id", "source_id", "tenant_session_id", "account_id", "orderbook_id",
            "quantity_exact", "cause", "original_source", "original_allocations",
            "lot_preimages", "native_bundle_binding",
        }:
            raise ValueError("absent-source retirement row is malformed")
        event_id = str(row.get("event_id") or "")
        source_id = str(row.get("source_id") or "")
        scope = {key: str(row.get(key) or "") for key in ("tenant_session_id", "account_id", "orderbook_id")}
        quantity = _five_role_first_exact(row, ("quantity_exact",))
        if not event_id or not source_id or event_id in seen_ids or source_id in seen_sources or source_id in conflicting_source_ids or not all(scope.values()) or row.get("cause") != "UNKNOWN" or quantity is None or quantity <= 0:
            raise ValueError("absent-source retirement identity, cause, quantity or conflict is invalid")
        seen_ids.add(event_id); seen_sources.add(source_id)
        evidence = row.get("native_bundle_binding")
        if not isinstance(evidence, dict) or set(evidence) != {"path", "raw_sha256"}:
            raise ValueError("absent-source native binding is invalid")
        bundle, digest = bound.get(str(evidence.get("path")), ({}, None))
        if (scope["tenant_session_id"], scope["account_id"], str(evidence.get("path")), evidence.get("raw_sha256")) not in validated_paths or digest != evidence.get("raw_sha256") or bundle.get("scope") != {key: scope[key] for key in ("tenant_session_id", "account_id")}:
            raise ValueError("absent-source native binding has wrong account or hash")
        def verify_unfiltered(value: Any) -> None:
            if isinstance(value, dict):
                if any(value.get(key) is not False for key in ("truncated", "truncation_risk", "has_more") if key in value) or any(value.get(key) not in (None, "", [], {}) for key in ("error", "errors")):
                    raise ValueError("absent-source native inventory is incomplete")
                if ("account_id" in value and str(value["account_id"]) != scope["account_id"]) or (isinstance(value.get("account"),dict) and "id" in value["account"] and str(value["account"]["id"]) != scope["account_id"]):
                    raise ValueError("absent-source native inventory is incomplete")
                for item in value.values(): verify_unfiltered(item)
            elif isinstance(value, list):
                for item in value: verify_unfiltered(item)
            elif isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value) == source_id:
                raise ValueError("absent-source still appears in unfiltered native evidence")
        for call in _five_role_bundle_rows(bundle):
            if _five_role_native_semantic_role(call) in {
                "LIVE_PORTFOLIO_SNAPSHOT", "ONGOING_ORDER_STATE", "RAW_OPEN_ORDER_STATE",
                "RAW_FAILED_ORDER_VERIFICATION", "RECENT_FILL_PROTECTION", "TRANSACTION_CHRONOLOGY",
            }:
                result = call.get("result")
                surface = _five_role_native_result_surface(result if result is not None else call.get("structured_result"))
                verify_unfiltered(surface)
                if _five_role_has_ambiguous_buy_execution(
                    surface, scope["orderbook_id"],
                    recent_fill_surface=_five_role_native_semantic_role(call) == "RECENT_FILL_PROTECTION",
                ):
                    raise ValueError("absent-source same-account/book BUY execution is ambiguous; use a validated fill/replacement transition")
        source = row["original_source"]; allocations = row["original_allocations"]; before_lots = row["lot_preimages"]
        if not isinstance(source, dict) or _five_role_source_id(source) != source_id or any(str(source.get(key) or "") != value for key,value in scope.items()) or _five_role_first_exact(source,("source_quantity_exact",)) != quantity or _five_role_first_exact(source,("allocated_recovery_quantity_exact",)) != quantity or _five_role_first_exact(source,("unattributed_quantity_exact",)) != 0:
            raise ValueError("absent-source original source quantity or scope differs")
        if any(_five_role_first_exact(source,(field,),Decimal(0)) != 0 for field in ("economic_restoration_credit_quantity_exact","executed_recovery_credit_quantity_exact")):
            raise ValueError("absent-source original reservation already claims execution credit")
        if not isinstance(allocations,list) or not allocations or not all(isinstance(a,dict) for a in allocations) or not isinstance(before_lots,list) or not all(isinstance(l,dict) for l in before_lots):
            raise ValueError("absent-source original allocations or lots are invalid")
        if any(_five_role_first_exact(a,(field,),Decimal(0)) != 0 for a in allocations for field in ("economic_restoration_credit_quantity_exact","executed_recovery_credit_quantity_exact")):
            raise ValueError("absent-source original allocation already claims execution credit")
        allocation_ids = [str(a.get("allocation_id") or "") for a in allocations]
        quantities = [_five_role_first_exact(a,("quantity_exact",)) for a in allocations]
        if not all(allocation_ids) or len(set(allocation_ids)) != len(allocation_ids) or any(_five_role_source_id(a)!=source_id for a in allocations) or any(q is None or q <= 0 for q in quantities) or sum(quantities,Decimal(0)) != quantity:
            raise ValueError("absent-source requires full unique source allocation parity")
        by_lot = {str(l.get("sale_lot_id") or ""):l for l in before_lots}
        if len(by_lot)!=len(before_lots) or set(by_lot)!={str(a.get("sale_lot_id") or "") for a in allocations}:
            raise ValueError("absent-source lot preimage set differs from allocations")
        if seen_lots.intersection(by_lot):
            raise ValueError("absent-source overlapping-lot retirement batch requires explicit cumulative transition")
        seen_lots.update(by_lot)
        after_lots = []
        for lot_id, before in sorted(by_lot.items()):
            if any(str(before.get(k) or "")!=v for k,v in scope.items()) or any(a.get("effective_lineage_id")!=before.get("effective_lineage_id") for a in allocations if a.get("sale_lot_id")==lot_id):
                raise ValueError("absent-source allocation lot scope or lineage differs")
            released=sum((_five_role_first_exact(a,("quantity_exact",)) for a in allocations if a.get("sale_lot_id")==lot_id),Decimal(0))
            active=_five_role_first_exact(before,("active_recovery_quantity_exact",)); remaining=_five_role_first_exact(before,("remaining_open_quantity_exact",))
            if active is None or remaining is None or active < released or remaining < 0:
                raise ValueError("absent-source lot quantity underflow")
            after=copy.deepcopy(before); after["active_recovery_quantity_exact"]=_exact_text(active-released); after["remaining_open_quantity_exact"]=_exact_text(remaining+released)
            if _five_role_first_exact(after,("normalized_sold_quantity_exact",)) != sum((_five_role_first_exact(after,(field,)) or Decimal(0) for field in ("qualifying_filled_quantity_exact","active_recovery_quantity_exact","terminal_closure_quantity_exact","remaining_open_quantity_exact")),Decimal(0)):
                raise ValueError("absent-source lot parity differs")
            after_lots.append(after)
        event={"event_type":ABSENT_BUY_RETIREMENT_EVENT,"retirement":copy.deepcopy(row),"lot_postimages":after_lots,"execution_state":"UNKNOWN","executed_recovery_credit_quantity_exact":"0","economic_restoration_credit_quantity_exact":"0"}
        prior=[h for h in history if isinstance(h,dict) and h.get("event_type")==ABSENT_BUY_RETIREMENT_EVENT and (h.get("retirement",{}).get("source_id")==source_id or h.get("retirement",{}).get("event_id")==event_id)]
        current_sources=[x for x in state.get("active_recovery_sources",[]) if _five_role_source_id(x)==source_id]
        current_allocations=[x for x in state.get("active_recovery_allocations",[]) if _five_role_source_id(x)==source_id]
        current_lots={str(x.get("sale_lot_id")):x for x in state.get("immutable_sale_lots",[])}
        if prior:
            if prior != [event] or current_sources or current_allocations or any(current_lots.get(x["sale_lot_id"])!=x for x in after_lots):
                raise ValueError("absent-source replay or historical event conflicts")
        else:
            if current_sources != [source] or sorted(current_allocations,key=lambda x:x["allocation_id"]) != sorted(allocations,key=lambda x:x["allocation_id"]) or any(current_lots.get(k)!=v for k,v in by_lot.items()):
                raise ValueError("absent-source retirement preimage differs or is partial")
            state["active_recovery_sources"]=[x for x in state["active_recovery_sources"] if _five_role_source_id(x)!=source_id]
            state["active_recovery_allocations"]=[x for x in state["active_recovery_allocations"] if _five_role_source_id(x)!=source_id]
            for after in after_lots: current_lots[after["sale_lot_id"]].update(after)
            history.append(copy.deepcopy(event))
        events.append(event)
    preimage.clear(); preimage.update(state)
    return sorted(events,key=lambda e:e["retirement"]["event_id"])


def _five_role_apply_native_source_transitions(
    preimage: dict[str, Any],
    source_bindings: list[dict[str, Any]],
    evaluation_time: datetime,
) -> dict[str, Any]:
    """Apply bound stop replacements and durable fills against native current state."""

    native_rows = _five_role_native_active_buy_sources(source_bindings)
    native_by_id = {row["source_id"]: row for row in native_rows}
    if len(native_by_id) != len(native_rows):
        raise ValueError("native active BUY source identity is duplicated across accounts")
    replacements: list[dict[str, Any]] = []
    durable_fills: list[dict[str, Any]] = []
    durable_native_transactions: dict[str, dict[str, Any]] = {}
    saw_replacement_receipt = False
    saw_fill_receipt = False
    for binding in source_bindings:
        payload, raw_sha256 = _load_json_bytes_once(
            _five_role_source_path(binding.get("path"))
        )
        if raw_sha256 != binding.get("raw_sha256"):
            raise ValueError("source transition bound source hash changed")
        artifact = payload.get("artifact")
        if artifact == governance_expectation("source_transition_receipts")["replacement_artifact"]:
            if saw_replacement_receipt:
                raise ValueError("source replacement receipt is duplicated")
            saw_replacement_receipt = True
            if payload.get("schema_version") != 1 or not isinstance(
                payload.get("source_replacements"), list
            ):
                raise ValueError("source replacement receipt schema is invalid")
            for row in payload["source_replacements"]:
                if not isinstance(row, dict):
                    raise ValueError("source replacement row is invalid")
                replacements.append(row)
        elif artifact == governance_expectation("source_transition_receipts")["durable_fill_artifact"]:
            if saw_fill_receipt:
                raise ValueError("durable fill transition receipt is duplicated")
            saw_fill_receipt = True
            if payload.get("schema_version") != 1 or not isinstance(
                payload.get("transitions"), list
            ):
                raise ValueError("durable fill transition receipt schema is invalid")
            evidence = payload.get("evidence")
            if not isinstance(evidence, dict):
                raise ValueError("durable fill transition native evidence is missing")
            evidence_payload, evidence_sha = _load_json_bytes_once(
                _five_role_source_path(evidence.get("path"))
            )
            if evidence_sha != evidence.get("raw_sha256"):
                raise ValueError("durable fill transition native evidence hash changed")
            for row in payload["transitions"]:
                if not isinstance(row, dict):
                    raise ValueError("durable fill transition row is invalid")
                account_key = str(row.get("tenant_session_id") or "")
                account_id = str(row.get("account_id") or "")
                orderbook_id = str(row.get("orderbook_id") or "")
                source_id = str(row.get("durable_source_id") or "")
                account_evidence = evidence_payload.get(account_key)
                result = account_evidence.get("result") if isinstance(account_evidence, dict) else None
                raw = result.get("raw_payload") if isinstance(result, dict) else None
                transactions = raw.get("transactions") if isinstance(raw, dict) else None
                matching = [
                    transaction for transaction in transactions or []
                    if isinstance(transaction, dict)
                    and str(transaction.get("id") or "") == source_id
                    and str((transaction.get("account") or {}).get("id") or "") == account_id
                    and str((transaction.get("orderbook") or {}).get("id") or "") == orderbook_id
                    and str(transaction.get("type") or "").upper() == "BUY"
                    and transaction.get("cancelled") is False
                    and transaction.get("intraday") is False
                    and bool(transaction.get("date"))
                ]
                volume = (
                    _five_role_first_exact(matching[0]["volume"], ("value",))
                    if len(matching) == 1 and isinstance(matching[0].get("volume"), dict)
                    else None
                )
                if len(matching) != 1 or volume != _five_role_first_exact(row, ("quantity",)):
                    raise ValueError("durable fill transition lacks exact native BUY")
                durable_native_transactions[source_id] = matching[0]
                durable_fills.append(row)

    replacement_events: list[dict[str, Any]] = []
    replacement_old: set[str] = set()
    replacement_new: set[str] = set()
    for row in replacements:
        old_id = str(row.get("old_source_id") or "")
        new_id = str(row.get("replacement_source_id") or "")
        scope = {
            "tenant_session_id": str(row.get("tenant_session_id") or ""),
            "account_id": str(row.get("account_id") or ""),
            "orderbook_id": str(row.get("orderbook_id") or ""),
        }
        quantity = _five_role_first_exact(row, ("quantity_exact",))
        source_class = str(row.get("source_class") or "")
        native = native_by_id.get(new_id)
        if (
            not old_id or not new_id or old_id == new_id
            or old_id in replacement_old or new_id in replacement_new
            or old_id in native_by_id or native is None
            or source_class not in {"RECOVERY", "INDEPENDENT_TARGET_BUILD"}
            or row.get("side") != "BUY"
            or row.get("old_source_absent_current") is not True
            or row.get("replacement_source_active") is not True
            or row.get("tuple_except_source_id_and_strategy_reason_unchanged") is not True
            or quantity is None or quantity <= 0
            or any(native.get(field) != value for field, value in scope.items())
            or native["quantity_exact"] != _exact_text(quantity)
        ):
            raise ValueError("source replacement identity or current native state is invalid")
        replacement_old.add(old_id)
        replacement_new.add(new_id)
        matches = [
            (field, candidate)
            for field in ("active_recovery_sources", "independent_target_build_sources")
            for candidate in preimage.get(field, []) or []
            if isinstance(candidate, dict) and _five_role_source_id(candidate) == old_id
        ]
        already_new = [
            candidate
            for field in ("active_recovery_sources", "independent_target_build_sources")
            for candidate in preimage.get(field, []) or []
            if isinstance(candidate, dict) and _five_role_source_id(candidate) == new_id
        ]
        if len(matches) == 1 and not already_new:
            field, candidate = matches[0]
            if (
                str(candidate.get("tenant_session_id") or scope["tenant_session_id"])
                != scope["tenant_session_id"]
                or str(candidate.get("account_id") or "") != scope["account_id"]
                or str(candidate.get("orderbook_id") or "") != scope["orderbook_id"]
                or _five_role_first_exact(
                    candidate, ("source_quantity_exact", "quantity_antal", "quantity_exact")
                ) != quantity
                or (field == "independent_target_build_sources")
                != (source_class == "INDEPENDENT_TARGET_BUILD")
            ):
                raise ValueError("source replacement predecessor does not match receipt")
            history = preimage.setdefault("active_source_lifecycle_history", [])
            if not isinstance(history, list):
                raise ValueError("source replacement history is invalid")
            history.append({
                "event_type": "ACTIVE_BUY_SOURCE_REPLACED",
                "old_source_id": old_id,
                "replacement_source_id": new_id,
                "original_source": copy.deepcopy(candidate),
            })
            original_target_allocations = sorted(
                [
                    {"sale_lot_id": str(allocation.get("sale_lot_id") or ""),
                     "quantity_exact": _exact_text(
                         _five_role_first_exact(allocation, ("quantity_exact",)) or Decimal("0")
                     )}
                    for allocation in preimage.get("active_recovery_allocations", []) or []
                    if isinstance(allocation, dict) and _five_role_source_id(allocation) == old_id
                ],
                key=lambda allocation: (allocation["sale_lot_id"], allocation["quantity_exact"]),
            )
            if source_class == "RECOVERY" and (
                not original_target_allocations
                or sum(Decimal(item["quantity_exact"]) for item in original_target_allocations)
                != quantity
            ):
                raise ValueError("source replacement original lot allocation is incomplete")
            if source_class == "INDEPENDENT_TARGET_BUILD" and original_target_allocations:
                raise ValueError("independent source replacement has sale-lot allocation")
            for alias in ("active_recovery_source_id", "source_id", "source_buy_id"):
                if candidate.get(alias) == old_id:
                    candidate[alias] = new_id
            candidate["source_id"] = new_id
            for allocation in preimage.get("active_recovery_allocations", []) or []:
                if isinstance(allocation, dict) and _five_role_source_id(allocation) == old_id:
                    allocation["active_recovery_source_id"] = new_id
                    allocation["allocation_id"] = str(allocation.get("allocation_id") or "").replace(old_id, new_id)
        elif not matches and len(already_new) == 1:
            candidate = already_new[0]
            if (
                str(candidate.get("account_id") or "") != scope["account_id"]
                or str(candidate.get("orderbook_id") or "") != scope["orderbook_id"]
                or _five_role_first_exact(
                    candidate, ("source_quantity_exact", "quantity_antal", "quantity_exact")
                ) != quantity
            ):
                raise ValueError("source replacement successor differs from receipt")
            original_target_allocations = sorted(
                [
                    {"sale_lot_id": str(allocation.get("sale_lot_id") or ""),
                     "quantity_exact": _exact_text(
                         _five_role_first_exact(allocation, ("quantity_exact",)) or Decimal("0")
                     )}
                    for allocation in preimage.get("active_recovery_allocations", []) or []
                    if isinstance(allocation, dict) and _five_role_source_id(allocation) == new_id
                ],
                key=lambda allocation: (allocation["sale_lot_id"], allocation["quantity_exact"]),
            )
        else:
            raise ValueError("source replacement predecessor/successor parity is invalid")
        replacement_events.append({
            **scope, "old_source_id": old_id, "replacement_source_id": new_id,
            "source_class": source_class, "quantity_exact": _exact_text(quantity),
            "original_target_allocations": original_target_allocations,
        })

    durable_fill_events: list[dict[str, Any]] = []
    filled_parents: set[str] = set()
    filled_sources: set[str] = set()
    for row in durable_fills:
        parent_id = str(row.get("parent_source_id") or "")
        durable_id = str(row.get("durable_source_id") or "")
        lot_id = str(row.get("target_sale_lot_id") or "")
        scope = {
            "tenant_session_id": str(row.get("tenant_session_id") or ""),
            "account_id": str(row.get("account_id") or ""),
            "orderbook_id": str(row.get("orderbook_id") or ""),
        }
        quantity = _five_role_first_exact(row, ("quantity",))
        if (
            not parent_id or not durable_id or not lot_id
            or parent_id in filled_parents or durable_id in filled_sources
            or parent_id in native_by_id
            or quantity is None or quantity <= 0
            or row.get("side") != "BUY"
        ):
            raise ValueError("durable fill transition identity is invalid")
        filled_parents.add(parent_id)
        filled_sources.add(durable_id)
        lots = [lot for lot in preimage.get("immutable_sale_lots", []) or []
                if isinstance(lot, dict) and str(lot.get("sale_lot_id") or "") == lot_id]
        if len(lots) != 1 or any(str(lots[0].get(field) or "") != value
                                 for field, value in scope.items()):
            raise ValueError("durable fill transition sale lot scope is invalid")
        lot = lots[0]
        if str(lot.get("sale_transaction_id") or "") != str(row.get("target_sale_transaction_id") or ""):
            raise ValueError("durable fill transition sale transaction differs")
        declared_sold = _five_role_first_exact(row, ("sale_quantity",))
        declared_prior = _five_role_first_exact(row, ("prior_filled_quantity",))
        declared_new = _five_role_first_exact(row, ("new_filled_quantity",))
        declared_active_after = _five_role_first_exact(row, ("active_recovery_quantity_after",))
        declared_terminal_after = _five_role_first_exact(row, ("terminal_closure_quantity_after",))
        declared_remaining_after = _five_role_first_exact(row, ("remaining_quantity_after",))
        if (
            None in (declared_sold, declared_prior, declared_new,
                     declared_active_after, declared_terminal_after,
                     declared_remaining_after)
            or declared_new != quantity
            or declared_sold != declared_prior + declared_new + declared_active_after
               + declared_terminal_after + declared_remaining_after
            or declared_sold != _five_role_first_exact(lot, ("normalized_sold_quantity_exact",))
        ):
            raise ValueError("durable fill transition receipt lot parity differs")
        parents = [source for source in preimage.get("active_recovery_sources", []) or []
                   if isinstance(source, dict) and _five_role_source_id(source) == parent_id]
        existing_fill = [source for source in preimage.get("buy_sources", []) or []
                         if isinstance(source, dict) and str(source.get("buy_transaction_id") or "") == durable_id]
        if len(parents) == 1 and not existing_fill:
            source = parents[0]
            allocations = [allocation for allocation in preimage.get("active_recovery_allocations", []) or []
                           if isinstance(allocation, dict) and _five_role_source_id(allocation) == parent_id]
            if (
                len(allocations) != 1
                or str(allocations[0].get("sale_lot_id") or "") != lot_id
                or _five_role_first_exact(source, ("source_quantity_exact",)) != quantity
                or _five_role_first_exact(allocations[0], ("quantity_exact",)) != quantity
                or any(str(source.get(field) or "") != value for field, value in scope.items())
                or _five_role_first_exact(lot, ("qualifying_filled_quantity_exact",)) != declared_prior
                or _five_role_first_exact(lot, ("active_recovery_quantity_exact",))
                   != declared_active_after + quantity
                or _five_role_first_exact(lot, ("terminal_closure_quantity_exact",))
                   != declared_terminal_after
                or _five_role_first_exact(lot, ("remaining_open_quantity_exact",))
                   != declared_remaining_after
            ):
                raise ValueError("durable fill transition parent allocation differs")
            history = preimage.setdefault("active_source_lifecycle_history", [])
            if not isinstance(history, list):
                raise ValueError("durable fill transition history is invalid")
            history.append({
                "event_type": "ACTIVE_BUY_SOURCE_FILLED",
                "parent_source_id": parent_id,
                "durable_source_id": durable_id,
                "original_source": copy.deepcopy(source),
                "original_allocation": copy.deepcopy(allocations[0]),
            })
            preimage["active_recovery_sources"] = [
                candidate for candidate in preimage["active_recovery_sources"]
                if candidate is not source
            ]
            preimage["active_recovery_allocations"] = [
                candidate for candidate in preimage["active_recovery_allocations"]
                if candidate is not allocations[0]
            ]
            lineage_id = str(lot.get("effective_lineage_id") or "")
            preimage.setdefault("buy_sources", []).append({
                "buy_transaction_id": durable_id,
                **scope,
                "effective_lineage_id": lineage_id,
                "buy_timestamp": str(durable_native_transactions[durable_id].get("date") or ""),
                "buy_timestamp_precision": "BROKER_DATE_ONLY",
                "source_quantity_exact": _exact_text(quantity),
                "allocated_recovery_quantity_exact": _exact_text(quantity),
                "non_recovery_quantity_exact": "0",
                "unattributed_quantity_exact": "0",
                "classifications": ["QUALIFYING_FILLED_RECOVERY_EXACT_NATIVE"],
                "planning_credit_quantity_exact": "0",
                "economic_restoration_credit_quantity_exact": _exact_text(quantity),
            })
            preimage.setdefault("qualifying_fill_allocations", []).append({
                "allocation_id": f"alloc-{durable_id}-to-{lot_id}",
                "effective_lineage_id": lineage_id,
                "buy_transaction_id": durable_id,
                "sale_lot_id": lot_id,
                "quantity_exact": _exact_text(quantity),
                "allocation_type": "QUALIFYING_FILLED_RECOVERY_EXACT_NATIVE",
                "allocation_source": "DURABLE_NATIVE_BUY_TRANSITION",
            })
            for field, delta in (
                ("qualifying_filled_quantity_exact", quantity),
                ("active_recovery_quantity_exact", -quantity),
                ("economic_unrestored_quantity_exact", -quantity),
            ):
                before = _five_role_first_exact(lot, (field,), Decimal("0")) or Decimal("0")
                if before + delta < 0:
                    raise ValueError("durable fill transition lot quantity underflows")
                lot[field] = _exact_text(before + delta)
        elif not parents and len(existing_fill) == 1:
            existing_alloc = [allocation for allocation in preimage.get("qualifying_fill_allocations", []) or []
                              if isinstance(allocation, dict)
                              and str(allocation.get("buy_transaction_id") or "") == durable_id]
            if len(existing_alloc) != 1 or str(existing_alloc[0].get("sale_lot_id") or "") != lot_id:
                raise ValueError("durable fill transition existing allocation differs")
        else:
            raise ValueError("durable fill transition parent/fill parity is invalid")
        trade_date = str(durable_native_transactions[durable_id].get("tradeDate") or "")
        try:
            if datetime.strptime(trade_date, "%Y-%m-%d").date().isoformat() != trade_date:
                raise ValueError("invalid canonical date")
        except ValueError as exc:
            raise ValueError("durable fill transition lacks exact broker trade date") from exc
        if any(
            _five_role_first_exact(lot, (field,)) != expected
            for field, expected in (
                ("qualifying_filled_quantity_exact", declared_prior + quantity),
                ("active_recovery_quantity_exact", declared_active_after),
                ("terminal_closure_quantity_exact", declared_terminal_after),
                ("remaining_open_quantity_exact", declared_remaining_after),
            )
        ):
            raise ValueError("durable fill transition updated lot differs from receipt")
        durable_fill_events.append({
            **scope, "parent_source_id": parent_id, "durable_source_id": durable_id,
            "target_sale_lot_id": lot_id, "quantity_exact": _exact_text(quantity),
            "trade_date": trade_date,
        })

    retirement_events = _five_role_apply_absent_source_retirements(
        preimage, source_bindings, evaluation_time,
        replacement_old | replacement_new | {str(row.get("parent_source_id") or "") for row in durable_fill_events},
    )
    actual: dict[str, dict[str, Any]] = {}
    for field in ("active_recovery_sources", "independent_target_build_sources"):
        for row in preimage.get(field, []) or []:
            if not isinstance(row, dict):
                raise ValueError("active source parity contains a non-object")
            source_id = _five_role_source_id(row)
            quantity = _five_role_first_exact(
                row, ("source_quantity_exact", "quantity_antal", "quantity_exact")
            )
            if not source_id or source_id in actual or quantity is None or quantity <= 0:
                raise ValueError("active source parity has duplicate/invalid source")
            actual[source_id] = {
                "source_id": source_id,
                "tenant_session_id": str(row.get("tenant_session_id") or ""),
                "account_id": str(row.get("account_id") or ""),
                "orderbook_id": str(row.get("orderbook_id") or ""),
                "quantity_exact": _exact_text(quantity),
                "side": "BUY", "status": "ACTIVE",
            }
    if actual != native_by_id:
        raise ValueError("active source parity differs from native active BUY inventory")
    replacement_events.sort(key=lambda row: (
        row["tenant_session_id"], row["account_id"], row["orderbook_id"],
        row["old_source_id"], row["replacement_source_id"],
    ))
    durable_fill_events.sort(key=lambda row: (
        row["tenant_session_id"], row["account_id"], row["orderbook_id"],
        row["parent_source_id"], row["durable_source_id"],
    ))
    evidence = {
        "schema_version": 1,
        "replacement_events": replacement_events,
        "durable_fill_events": durable_fill_events,
        "native_active_buy_sources": native_rows,
        "replacement_set_sha256": _canonical_json_sha256(replacement_events),
        "durable_fill_set_sha256": _canonical_json_sha256(durable_fill_events),
        "native_active_buy_set_sha256": _canonical_json_sha256(native_rows),
    }
    if retirement_events:
        evidence["absent_retirement_events"] = retirement_events
        evidence["absent_retirement_set_sha256"] = _canonical_json_sha256(retirement_events)
    preimage["source_transition_evidence"] = evidence
    return evidence


def _five_role_apply_independent_target_build(preimage: dict[str, Any]) -> list[dict[str, Any]]:
    """Type every explicitly independent active BUY as zero-credit target build."""

    independent = preimage.setdefault("independent_target_build_sources", [])
    recovery = preimage.setdefault("active_recovery_sources", [])
    if not isinstance(independent, list) or not isinstance(recovery, list):
        raise ValueError("independent target-build and recovery sources must be arrays")
    promoted = [
        row for row in recovery
        if isinstance(row, dict) and row.get("classification") == INDEPENDENT_TARGET_BUILD_CLASSIFICATION
    ]
    recovery[:] = [row for row in recovery if row not in promoted]
    independent.extend(promoted)
    seen: set[str] = set()
    summaries: list[dict[str, Any]] = []
    for row in independent:
        if not isinstance(row, dict):
            raise ValueError("independent target-build source is not an object")
        source_id = _five_role_source_id(row)
        quantity = _five_role_first_exact(
            row, ("source_quantity_exact", "quantity_antal", "quantity_exact", "quantity")
        )
        if (
            not source_id or source_id in seen or quantity is None or quantity <= 0
            or not all(str(row.get(field) or "") for field in
                       ("tenant_session_id", "account_id", "orderbook_id"))
            or row.get("target_allocations", []) not in (None, [])
            or any(
                _five_role_first_exact(row, (field,), Decimal("0")) != 0
                for field in (
                    "allocated_recovery_quantity_exact", "sold_lot_allocation_antal",
                    "planning_credit_antal", "economic_restoration_credit_antal",
                    "economic_restoration_credit_quantity_exact",
                    "executed_recovery_credit_antal",
                    "executed_recovery_credit_quantity_exact",
                )
            )
        ):
            raise ValueError("independent target-build identity or quantity is invalid")
        seen.add(source_id)
        for field in ("active_recovery_allocations", "qualifying_fill_allocations"):
            for allocation in preimage.get(field, []) or []:
                if isinstance(allocation, dict) and _five_role_source_id(allocation) == source_id:
                    raise ValueError("independent target-build cannot allocate to a sold lot")
        row.update({
            "source_id": source_id,
            "classification": INDEPENDENT_TARGET_BUILD_CLASSIFICATION,
            "source_quantity_exact": _exact_text(quantity),
            "quantity_antal": int(quantity) if quantity == int(quantity) else _exact_text(quantity),
            "target_build_quantity_exact": _exact_text(quantity),
            "allocated_recovery_quantity_exact": "0",
            "sold_lot_allocation_antal": 0,
            "active_accounting_reservation_antal": 0,
            "planning_accounting_reservation_quantity_exact": "0",
            "planning_credit_antal": 0,
            "economic_restoration_credit_quantity_exact": "0",
            "economic_restoration_credit_antal": 0,
            "executed_recovery_credit_quantity_exact": "0",
            "executed_recovery_credit_antal": 0,
            "counts_for_factor_capacity_duplicate_risk": True,
            "target_allocations": [],
        })
        summaries.append(row)
    return summaries


def _five_role_refresh_current_summary(preimage: dict[str, Any]) -> None:
    """Derive live summary fields from the same current graph arrays as parity."""

    summary = preimage.setdefault("summary", {})
    if not isinstance(summary, dict):
        raise ValueError("normalized graph summary must be an object")
    lots = preimage.get("immutable_sale_lots", []) or []
    buys = preimage.get("buy_sources", []) or []
    fills = preimage.get("qualifying_fill_allocations", []) or []
    active = preimage.get("active_recovery_sources", []) or []
    active_allocations = preimage.get("active_recovery_allocations", []) or []
    terminal = preimage.get("current_terminal_closures", []) or []
    withdrawals = preimage.get("terminal_withdrawal_events", []) or []
    if any(not isinstance(rows, list) for rows in
           (lots, buys, fills, active, active_allocations, terminal, withdrawals)):
        raise ValueError("normalized graph summary source arrays are invalid")
    if any(not isinstance(row, dict) for rows in
           (lots, buys, fills, active, active_allocations, terminal, withdrawals)
           for row in rows):
        raise ValueError("normalized graph summary source contains a non-object")
    open_quantities = [
        _five_role_first_exact(lot, ("remaining_open_quantity_exact",))
        for lot in lots
    ]
    economic_quantities = [
        _five_role_first_exact(lot, ("economic_unrestored_quantity_exact",))
        for lot in lots
    ]
    active_quantities = [
        _five_role_first_exact(source, ("source_quantity_exact", "quantity_exact", "quantity_antal"))
        for source in active
    ]
    active_credit = [
        _five_role_first_exact(source, ("economic_restoration_credit_quantity_exact",))
        for source in active
    ]
    if any(value is None or value < 0 for values in
           (open_quantities, economic_quantities, active_quantities, active_credit)
           for value in values):
        raise ValueError("normalized graph summary exact quantity is missing or negative")
    summary.update({
        "buy_source_count": len(buys),
        "qualifying_fill_allocation_count": len(fills),
        "active_recovery_source_count": len(active),
        "active_recovery_allocation_count": len(active_allocations),
        "terminal_closure_count": len(terminal),
        "open_sale_lot_count": sum(quantity > 0 for quantity in open_quantities),
        "open_sale_quantity_exact": _exact_text(sum(open_quantities, Decimal("0"))),
        "economically_unrestored_sale_lot_count": sum(
            quantity > 0 for quantity in economic_quantities
        ),
        "economically_unrestored_quantity_exact": _exact_text(
            sum(economic_quantities, Decimal("0"))
        ),
        "current_unfilled_active_source_quantity_exact": _exact_text(
            sum(active_quantities, Decimal("0"))
        ),
        "current_unfilled_active_source_economic_credit_exact": _exact_text(
            sum(active_credit, Decimal("0"))
        ),
        "withdrawn_expired_terminal_event_count": len(withdrawals),
    })
    history = preimage.get("post_base_transaction_history", []) or []
    if not isinstance(history, list) or any(not isinstance(row, dict) for row in history):
        raise ValueError("post-base seed history must be an object array")
    seed_metric_keys = {
        key for key in summary
        if key.startswith("post_base_") and key != "post_base_metrics_scope"
    }
    if history or seed_metric_keys:
        if not history:
            raise ValueError("post-base seed metrics have no bounded history")
        dates: list[str] = []
        side_counts: Counter[str] = Counter()
        for row in history:
            trade_date = str(row.get("trade_date") or "")
            try:
                if datetime.strptime(trade_date, "%Y-%m-%d").date().isoformat() != trade_date:
                    raise ValueError("invalid canonical date")
            except ValueError as exc:
                raise ValueError("post-base seed history trade date is invalid") from exc
            side = str(row.get("side") or "").upper()
            if side not in {"BUY", "SELL"}:
                raise ValueError("post-base seed history side is invalid")
            dates.append(trade_date)
            side_counts[side] += 1
        for field, side in (
            ("post_base_buy_source_count", "BUY"),
            ("post_base_sale_lot_count", "SELL"),
        ):
            if field in summary and summary[field] != side_counts[side]:
                raise ValueError(f"post-base seed {field} differs from bounded history")
        transition = preimage.get("source_transition_evidence") or {}
        events = transition.get("durable_fill_events", []) if isinstance(transition, dict) else []
        if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
            raise ValueError("post-base later durable-fill events are invalid")
        cutoff = max(dates)
        later = 0
        for event in events:
            trade_date = str(event.get("trade_date") or "")
            try:
                if datetime.strptime(trade_date, "%Y-%m-%d").date().isoformat() != trade_date:
                    raise ValueError("invalid canonical date")
            except ValueError as exc:
                raise ValueError("post-base durable-fill trade date is invalid") from exc
            if trade_date > cutoff:
                later += 1
        summary["post_base_metrics_scope"] = {
            "classification": "HISTORICAL_SEED_WINDOW_ONLY",
            "first_trade_date": min(dates),
            "through_trade_date": cutoff,
            "source_row_count": len(history),
            "source_set_sha256": _canonical_json_sha256(history),
            "later_durable_fill_transition_count": later,
        }


def _five_role_enforce_active_unfilled_zero_credit(
    preimage: dict[str, Any],
) -> dict[str, Any]:
    """Make every still-unfilled recovery source explicit zero economic execution."""

    sources = preimage.setdefault("active_recovery_sources", [])
    allocations = preimage.setdefault("active_recovery_allocations", [])
    if not isinstance(sources, list) or not isinstance(allocations, list):
        raise ValueError("active recovery source/allocation arrays are invalid")
    total = Decimal("0")
    source_ids: set[str] = set()
    for row in sources:
        if not isinstance(row, dict):
            raise ValueError("active recovery source is not an object")
        source_id = _five_role_source_id(row)
        if not source_id or source_id in source_ids:
            raise ValueError("active recovery source identity is missing or duplicated")
        source_ids.add(source_id)
        if row.get("classification") == INDEPENDENT_TARGET_BUILD_CLASSIFICATION:
            raise ValueError("independent target build remains in active recovery sources")
        quantity = _five_role_first_exact(
            row,
            ("source_quantity_exact", "quantity_exact", "quantity_antal", "quantity"),
        )
        if quantity is None or quantity <= 0:
            raise ValueError(f"active recovery source quantity is invalid: {source_id}")
        for field in (
            "executed_recovery_credit_quantity_exact",
            "economic_restoration_credit_quantity_exact",
        ):
            observed = _five_role_first_exact(row, (field,), Decimal("0"))
            if observed != 0:
                raise ValueError(f"active unfilled recovery source grants {field}: {source_id}")
            row[field] = "0"
        allocated = _five_role_first_exact(
            row, ("allocated_recovery_quantity_exact",), Decimal("0")
        ) or Decimal("0")
        planning = _five_role_first_exact(
            row,
            ("planning_accounting_reservation_quantity_exact",),
            allocated,
        )
        if planning != allocated:
            raise ValueError(f"active recovery planning credit mismatch: {source_id}")
        row["planning_accounting_reservation_quantity_exact"] = _exact_text(allocated)
        total += quantity
    for row in allocations:
        if not isinstance(row, dict):
            raise ValueError("active recovery allocation is not an object")
        source_id = _five_role_source_id(row)
        if source_id not in source_ids:
            raise ValueError(f"active recovery allocation source is not current: {source_id}")
        for field in (
            "executed_recovery_credit_quantity_exact",
            "economic_restoration_credit_quantity_exact",
        ):
            observed = _five_role_first_exact(row, (field,), Decimal("0"))
            if observed != 0:
                raise ValueError(f"active unfilled allocation grants {field}: {source_id}")
            row[field] = "0"
    return {
        "source_count": len(sources),
        "source_quantity_antal": _exact_text(total),
        "executed_recovery_credit_antal": "0",
        "economic_restoration_credit_antal": "0",
        "all_sources_explicit_zero_credit": True,
        "source_set_sha256": _canonical_json_sha256(sources),
        "allocation_set_sha256": _canonical_json_sha256(allocations),
    }


def _five_role_apply_terminal_withdrawals(
    preimage: dict[str, Any],
    terminal_withdrawal_manifest: dict[str, Any] | None,
    evaluated_at: datetime,
) -> list[dict[str, Any]]:
    existing = preimage.get("terminal_withdrawal_events", []) or []
    if not isinstance(existing, list) or any(not isinstance(row, dict) for row in existing):
        raise ValueError("normalized graph terminal_withdrawal_events is invalid")
    by_event_id: dict[str, dict[str, Any]] = {}
    for event in existing:
        event_id = str(event.get("event_id") or "")
        if not event_id or event_id in by_event_id:
            raise ValueError("normalized graph terminal withdrawal event IDs are invalid")
        by_event_id[event_id] = copy.deepcopy(event)
    incoming = [] if terminal_withdrawal_manifest is None else terminal_withdrawal_manifest.get("events")
    if incoming is None:
        incoming = []
    if not isinstance(incoming, list) or any(not isinstance(row, dict) for row in incoming):
        raise ValueError("terminal withdrawal manifest events must be an array")
    current = preimage.get("current_terminal_closures", []) or []
    historical = preimage.get("historical_terminal_closures", []) or []
    immutable_history = preimage.get("immutable_terminal_withdrawal_history", []) or []
    if not all(isinstance(rows, list) for rows in (current, historical, immutable_history)):
        raise ValueError("terminal closure history arrays are invalid")
    historical_keys: set[tuple[str, str]] = set()
    for row in historical:
        if not isinstance(row, dict):
            continue
        original = row.get("original_terminal_closure")
        record = original if isinstance(original, dict) else row
        historical_keys.add(
            (
                str(record.get("decision_id") or ""),
                str(record.get("sale_lot_id") or ""),
            )
        )
    immutable_by_event = {
        str(row.get("event_id") or ""): row
        for row in immutable_history
        if isinstance(row, dict) and row.get("event_id")
    }

    def validated_event(
        event: dict[str, Any],
    ) -> tuple[str, str, str, Decimal]:
        event_id = str(event.get("event_id") or "")
        decision_id = str(event.get("decision_id") or "")
        sale_lot_id = str(event.get("sale_lot_id") or "")
        if (
            not event_id
            or not decision_id
            or not sale_lot_id
            or event.get("event_type") != "EXPIRED_TERMINAL_DECISION_WITHDRAWAL"
            or event.get("historical_record_action")
            not in {"PRESERVE_IMMUTABLY", "PRESERVE_ORIGINAL_OBJECT_IMMUTABLY"}
            or event.get("current_projection_action") != "REMOVE_CREDIT"
        ):
            raise ValueError("terminal withdrawal event envelope is invalid")
        expires_at = _posted_delta_aware_timestamp(
            event.get("expires_at"), f"terminal withdrawal {event_id} expires_at"
        )
        if expires_at > evaluated_at:
            raise ValueError(f"terminal withdrawal is not elapsed: {event_id}")
        withdrawal = _five_role_first_exact(
            event, ("withdrawal_antal",), Decimal("0")
        )
        prior = _five_role_first_exact(
            event, ("prior_current_credit_antal",), Decimal("0")
        )
        post = _five_role_first_exact(
            event, ("post_event_current_credit_antal",), Decimal("0")
        )
        if withdrawal is None or withdrawal <= 0 or prior != withdrawal or post != 0:
            raise ValueError(f"terminal withdrawal credit is invalid: {event_id}")
        return event_id, decision_id, sale_lot_id, withdrawal

    for event in existing:
        event_id, decision_id, sale_lot_id, _ = validated_event(event)
        key = (decision_id, sale_lot_id)
        if key not in historical_keys:
            historical.append(
                {
                    "event_id": event_id,
                    "withdrawal_event_id": event_id,
                    "current_closure_credit": False,
                    "original_terminal_closure": {
                        "decision_id": decision_id,
                        "sale_lot_id": sale_lot_id,
                        "source_raw_sha256": event.get("source_raw_sha256"),
                        "source_json_pointer": event.get("source_json_pointer"),
                        "source_decision_payload_sha256": event.get(
                            "source_decision_payload_sha256"
                        ),
                    },
                }
            )
            historical_keys.add(key)
        immutable = copy.deepcopy(event)
        immutable["current_credit_antal"] = "0"
        prior_immutable = immutable_by_event.get(event_id)
        if prior_immutable not in (None, immutable):
            raise ValueError(f"terminal withdrawal history conflicts: {event_id}")
        if prior_immutable is None:
            immutable_history.append(immutable)
            immutable_by_event[event_id] = immutable

    for event in incoming:
        event_id, decision_id, sale_lot_id, withdrawal = validated_event(event)
        prior_event = by_event_id.get(event_id)
        if prior_event is not None:
            if prior_event != event:
                raise ValueError(f"terminal withdrawal event ID conflicts: {event_id}")
            continue
        matched: list[dict[str, Any]] = []
        retained: list[dict[str, Any]] = []
        for closure in current:
            if not isinstance(closure, dict):
                raise ValueError("current terminal closure is not an object")
            if (
                str(closure.get("decision_id") or "") == decision_id
                and str(closure.get("sale_lot_id") or "") == sale_lot_id
            ):
                matched.append(closure)
            else:
                retained.append(closure)
        for closure in matched:
            quantity = _five_role_first_exact(
                closure,
                (
                    "terminal_closure_antal_exact",
                    "current_credit_antal",
                    "closure_antal",
                    "quantity_exact",
                ),
                withdrawal,
            )
            if quantity != withdrawal:
                raise ValueError(f"terminal withdrawal quantity mismatch: {event_id}")
            history_row = copy.deepcopy(closure)
            history_row["current_closure_credit"] = False
            history_row["withdrawal_event_id"] = event_id
            key = (decision_id, sale_lot_id)
            if key not in historical_keys:
                historical.append(history_row)
                historical_keys.add(key)
        current = retained
        immutable = copy.deepcopy(event)
        immutable["current_credit_antal"] = "0"
        if event_id in immutable_by_event and immutable_by_event[event_id] != immutable:
            raise ValueError(f"terminal withdrawal history conflicts: {event_id}")
        if event_id not in immutable_by_event:
            immutable_history.append(immutable)
            immutable_by_event[event_id] = immutable
        lots = preimage.get("immutable_sale_lots", []) or []
        if not isinstance(lots, list):
            raise ValueError("normalized graph immutable_sale_lots is invalid")
        lot_matches = [
            lot
            for lot in lots
            if isinstance(lot, dict)
            and str(lot.get("sale_lot_id") or "") == sale_lot_id
        ]
        if len(lot_matches) != 1:
            raise ValueError(
                f"terminal withdrawal must resolve one immutable sale lot: {event_id}"
            )
        lot = lot_matches[0]
        for field in (
            "tenant_session_id",
            "account_id",
            "orderbook_id",
            "recovery_cycle_id",
            "sale_transaction_id",
            "sale_timestamp",
        ):
            if event.get(field) not in (None, "") and lot.get(field) not in (
                None,
                "",
                event.get(field),
            ):
                raise ValueError(
                    f"terminal withdrawal lot identity mismatch: {event_id}/{field}"
                )
        terminal_field = next(
            (
                field
                for field in (
                    "terminal_closure_quantity_exact",
                    "current_terminal_closure_antal_exact",
                )
                if lot.get(field) not in (None, "")
            ),
            "terminal_closure_quantity_exact",
        )
        remainder_field = next(
            (
                field
                for field in (
                    "remaining_open_quantity_exact",
                    "accounting_unreserved_remainder_antal_exact",
                )
                if lot.get(field) not in (None, "")
            ),
            "remaining_open_quantity_exact",
        )
        economic_field = next(
            (
                field
                for field in (
                    "economic_unrestored_quantity_exact",
                    "economic_unrestored_antal_exact",
                )
                if lot.get(field) not in (None, "")
            ),
            "economic_unrestored_quantity_exact",
        )
        prior_terminal = _five_role_first_exact(
            lot, (terminal_field,), Decimal("0")
        ) or Decimal("0")
        prior_remainder = _five_role_first_exact(
            lot, (remainder_field,), Decimal("0")
        ) or Decimal("0")
        prior_economic = _five_role_first_exact(
            lot, (economic_field,), Decimal("0")
        ) or Decimal("0")
        if prior_terminal < withdrawal:
            raise ValueError(f"terminal withdrawal overcloses current lot credit: {event_id}")
        lot_history = preimage.setdefault("terminal_withdrawal_lot_history", [])
        if not isinstance(lot_history, list):
            raise ValueError("terminal withdrawal lot history is invalid")
        lot_history.append(
            {
                "event_id": event_id,
                "sale_lot_id": sale_lot_id,
                "pre_withdrawal_lot_projection": copy.deepcopy(lot),
            }
        )
        lot[terminal_field] = _exact_text(prior_terminal - withdrawal)
        lot[remainder_field] = _exact_text(prior_remainder + withdrawal)
        lot[economic_field] = _exact_text(prior_economic + withdrawal)
        by_event_id[event_id] = copy.deepcopy(event)
    events = sorted(by_event_id.values(), key=lambda row: str(row["event_id"]))
    current_decisions = {
        (str(row.get("decision_id") or ""), str(row.get("sale_lot_id") or ""))
        for row in current
        if isinstance(row, dict)
    }
    for event in events:
        if (str(event.get("decision_id") or ""), str(event.get("sale_lot_id") or "")) in current_decisions:
            raise ValueError("elapsed terminal decision still receives current credit")
    preimage["current_terminal_closures"] = current
    preimage["historical_terminal_closures"] = historical
    preimage["immutable_terminal_withdrawal_history"] = immutable_history
    preimage["terminal_withdrawal_events"] = events
    return events


def _five_role_blocker_codes(preimage: dict[str, Any]) -> list[str]:
    values: list[Any] = []
    for field in ("completion_blocker_codes", "blockers"):
        candidate = preimage.get(field, [])
        if isinstance(candidate, list):
            values.extend(candidate)
    governance = preimage.get("governance_result")
    if isinstance(governance, dict):
        for field in ("blockers", "blockers_retained", "completion_blocker_codes"):
            if isinstance(governance.get(field), list):
                values.extend(governance[field])
    codes: set[str] = set()
    for value in values:
        if isinstance(value, dict):
            code = str(value.get("code") or value.get("blocker_code") or "")
        else:
            code = str(value or "")
        if code:
            codes.add(code)
    return sorted(codes)


def _five_role_current_parity(preimage: dict[str, Any]) -> dict[str, Any]:
    lots = preimage.get("immutable_sale_lots", []) or []
    sources = preimage.get("active_recovery_sources", []) or []
    independent_sources = preimage.get("independent_target_build_sources", []) or []
    allocations = preimage.get("active_recovery_allocations", []) or []
    if any(
        not isinstance(rows, list)
        for rows in (lots, sources, independent_sources, allocations)
    ):
        raise ValueError("normalized graph parity arrays are invalid")
    source_rows: dict[str, dict[str, Any]] = {}
    duplicate_source_count = 0
    for row in sources:
        if not isinstance(row, dict):
            raise ValueError("active recovery source is not an object")
        source_id = _five_role_source_id(row)
        if not source_id:
            raise ValueError("active recovery source identity is missing")
        if source_id in source_rows:
            duplicate_source_count += 1
        else:
            source_rows[source_id] = row
    independent_rows: dict[str, dict[str, Any]] = {}
    for row in independent_sources:
        if not isinstance(row, dict):
            raise ValueError("independent target-build source is not an object")
        source_id = _five_role_source_id(row)
        if not source_id or source_id in independent_rows or source_id in source_rows:
            duplicate_source_count += 1
        else:
            independent_rows[source_id] = row
    allocated_by_source: defaultdict[str, Decimal] = defaultdict(Decimal)
    allocated_by_lot: defaultdict[str, Decimal] = defaultdict(Decimal)
    allocation_ids: set[str] = set()
    duplicate_allocation_count = 0
    omitted_allocation_source_count = 0
    allocation_lot_mismatch_count = 0
    immutable_lot_rows = {
        str(row.get("sale_lot_id") or ""): row
        for row in lots
        if isinstance(row, dict) and row.get("sale_lot_id")
    }
    for row in allocations:
        if not isinstance(row, dict):
            raise ValueError("active recovery allocation is not an object")
        allocation_id = str(row.get("allocation_id") or "")
        if not allocation_id or allocation_id in allocation_ids:
            duplicate_allocation_count += 1
        allocation_ids.add(allocation_id)
        source_id = _five_role_source_id(row)
        if source_id not in source_rows:
            omitted_allocation_source_count += 1
            continue
        quantity = _five_role_first_exact(
            row,
            ("quantity_exact", "allocated_quantity_exact", "quantity_antal"),
            Decimal("0"),
        )
        allocation_quantity = quantity or Decimal("0")
        allocated_by_source[source_id] += allocation_quantity
        sale_lot_id = str(row.get("sale_lot_id") or "")
        lot = immutable_lot_rows.get(sale_lot_id)
        if lot is None or allocation_quantity <= 0:
            allocation_lot_mismatch_count += 1
            continue
        expected_lineage_id = str(lot.get("effective_lineage_id") or "")
        if str(row.get("effective_lineage_id") or "") != expected_lineage_id:
            allocation_lot_mismatch_count += 1
        allocated_by_lot[sale_lot_id] += allocation_quantity
    source_mismatch_count = 0
    overallocation_count = 0
    omitted_source_count = 0
    active_unfilled_credit_mismatch_count = 0
    for source_id, row in source_rows.items():
        source_quantity = _five_role_first_exact(
            row,
            ("source_quantity_exact", "quantity_exact", "quantity_antal", "quantity"),
            Decimal("0"),
        ) or Decimal("0")
        allocated = allocated_by_source[source_id]
        declared_allocated = _five_role_first_exact(
            row, ("allocated_recovery_quantity_exact",), allocated
        ) or Decimal("0")
        unattributed = _five_role_first_exact(
            row, ("unattributed_quantity_exact",), Decimal("0")
        ) or Decimal("0")
        if allocated > source_quantity or declared_allocated > source_quantity:
            overallocation_count += 1
        if declared_allocated > 0 and source_id not in allocated_by_source:
            omitted_source_count += 1
        if allocated != declared_allocated or declared_allocated + unattributed != source_quantity:
            source_mismatch_count += 1
        if any(
            _five_role_first_exact(row, (field,), None) != 0
            for field in (
                "executed_recovery_credit_quantity_exact",
                "economic_restoration_credit_quantity_exact",
            )
        ):
            active_unfilled_credit_mismatch_count += 1
    for source_id, row in independent_rows.items():
        source_quantity = _five_role_first_exact(
            row,
            ("source_quantity_exact", "quantity_exact", "quantity_antal", "quantity"),
            Decimal("0"),
        ) or Decimal("0")
        if (
            source_quantity <= 0
            or not all(str(row.get(field) or "") for field in
                       ("tenant_session_id", "account_id", "orderbook_id"))
            or row.get("classification") != INDEPENDENT_TARGET_BUILD_CLASSIFICATION
            or row.get("counts_for_factor_capacity_duplicate_risk") is not True
            or row.get("target_allocations") != []
            or any(
                _five_role_first_exact(row, (field,), Decimal("0")) != 0
                for field in (
                    "allocated_recovery_quantity_exact",
                    "sold_lot_allocation_antal",
                    "planning_credit_antal",
                    "economic_restoration_credit_antal",
                    "executed_recovery_credit_antal",
                )
            )
        ):
            source_mismatch_count += 1
    recovery_source_quantity = sum(
        (
            _five_role_first_exact(
                row,
                (
                    "source_quantity_exact",
                    "quantity_exact",
                    "quantity_antal",
                    "quantity",
                ),
                Decimal("0"),
            )
            or Decimal("0")
            for row in source_rows.values()
        ),
        Decimal("0"),
    )
    independent_source_quantity = sum(
        (
            _five_role_first_exact(
                row,
                (
                    "source_quantity_exact",
                    "quantity_exact",
                    "quantity_antal",
                    "quantity",
                ),
                Decimal("0"),
            )
            or Decimal("0")
            for row in independent_rows.values()
        ),
        Decimal("0"),
    )
    lot_ids: set[str] = set()
    duplicate_lot_count = 0
    lot_mismatch_count = 0
    economic_mismatch_count = 0
    evaluated_lot_count = 0
    for lot in lots:
        if not isinstance(lot, dict):
            raise ValueError("immutable sale lot is not an object")
        lot_id = str(lot.get("sale_lot_id") or "")
        if not lot_id or lot_id in lot_ids:
            duplicate_lot_count += 1
        lot_ids.add(lot_id)
        sold = _five_role_first_exact(
            lot,
            (
                "normalized_sold_quantity_exact",
                "raw_sold_quantity_exact",
                "sold_quantity_exact",
                "sold_antal_exact",
            ),
        )
        if sold is None:
            continue
        filled = _five_role_first_exact(
            lot,
            ("qualifying_filled_quantity_exact", "attributed_fill_antal_exact"),
            Decimal("0"),
        ) or Decimal("0")
        active = _five_role_first_exact(
            lot,
            ("active_recovery_quantity_exact", "current_active_reservation_antal_exact"),
            Decimal("0"),
        ) or Decimal("0")
        terminal = _five_role_first_exact(
            lot,
            ("terminal_closure_quantity_exact", "current_terminal_closure_antal_exact"),
            Decimal("0"),
        ) or Decimal("0")
        remainder = _five_role_first_exact(
            lot,
            ("remaining_open_quantity_exact", "accounting_unreserved_remainder_antal_exact"),
            Decimal("0"),
        ) or Decimal("0")
        target_reduction = _five_role_first_exact(
            lot, ("explicit_current_target_reduction_quantity_exact",), Decimal("0")
        ) or Decimal("0")
        economic = _five_role_first_exact(
            lot,
            ("economic_unrestored_quantity_exact", "economic_unrestored_antal_exact"),
            sold - filled - target_reduction - terminal,
        )
        evaluated_lot_count += 1
        if sold != filled + active + terminal + remainder:
            lot_mismatch_count += 1
        if active != allocated_by_lot[lot_id]:
            allocation_lot_mismatch_count += 1
        if economic != sold - filled - target_reduction - terminal:
            economic_mismatch_count += 1
    events = preimage.get("terminal_withdrawal_events", []) or []
    withdrawal_antal = sum(
        (
            _five_role_first_exact(row, ("withdrawal_antal",), Decimal("0"))
            or Decimal("0")
            for row in events
            if isinstance(row, dict)
        ),
        Decimal("0"),
    )
    independent_summary = sorted(
        [
            {
                "source_id": source_id,
                "tenant_session_id": str(row.get("tenant_session_id") or ""),
                "account_id": str(row.get("account_id") or ""),
                "orderbook_id": str(row.get("orderbook_id") or ""),
                "classification": row.get("classification"),
                "quantity_antal": _exact_text(
                    _five_role_first_exact(
                        row, ("source_quantity_exact", "quantity_antal", "quantity_exact")
                    ) or Decimal("0")
                ),
                "sold_lot_allocation_antal": 0,
                "planning_credit_antal": 0,
                "economic_restoration_credit_antal": 0,
                "executed_recovery_credit_antal": 0,
                "counts_for_factor_capacity_duplicate_risk": bool(
                    row.get("counts_for_factor_capacity_duplicate_risk")
                ),
                "target_allocations": copy.deepcopy(row.get("target_allocations", [])),
            }
            for source_id, row in independent_rows.items()
        ],
        key=lambda row: (row["tenant_session_id"], row["account_id"],
                         row["orderbook_id"], row["source_id"]),
    )
    transition = preimage.get("source_transition_evidence") or {}
    if not isinstance(transition, dict):
        raise ValueError("source transition evidence is invalid")
    withdrawal_history_event_ids = {
        str(row.get("event_id") or "")
        for row in preimage.get("immutable_terminal_withdrawal_history", []) or []
        if isinstance(row, dict) and row.get("event_id")
    }
    withdrawal_event_ids = {
        str(row.get("event_id") or "")
        for row in events
        if isinstance(row, dict) and row.get("event_id")
    }
    component_rows = {
        "immutable_sale_lots": lots,
        "active_recovery_sources": sources,
        "independent_target_build_sources": independent_sources,
        "active_recovery_allocations": allocations,
        "terminal_withdrawal_events": events,
        "current_terminal_closures": preimage.get("current_terminal_closures", []) or [],
    }
    return {
        "sold_lot_parity": (
            duplicate_lot_count == 0
            and lot_mismatch_count == 0
            and economic_mismatch_count == 0
        ),
        "current_source_parity": (
            duplicate_source_count == 0
            and duplicate_allocation_count == 0
            and omitted_allocation_source_count == 0
            and omitted_source_count == 0
            and overallocation_count == 0
            and source_mismatch_count == 0
            and active_unfilled_credit_mismatch_count == 0
            and allocation_lot_mismatch_count == 0
        ),
        "sold_lot_count": len(lots),
        "parity_evaluated_lot_count": evaluated_lot_count,
        "current_source_count": len(source_rows) + len(independent_rows),
        "current_source_quantity_antal": _exact_text(
            recovery_source_quantity + independent_source_quantity
        ),
        "sold_lot_recovery_source_count": len(source_rows),
        "sold_lot_recovery_source_quantity_antal": _exact_text(
            recovery_source_quantity
        ),
        "independent_target_build_source_count": len(independent_rows),
        "independent_target_build_source_quantity_antal": _exact_text(
            independent_source_quantity
        ),
        "duplicate_source_count": duplicate_source_count,
        "duplicate_allocation_count": duplicate_allocation_count,
        "duplicate_lot_count": duplicate_lot_count,
        "omitted_source_count": omitted_source_count,
        "orphan_allocation_source_count": omitted_allocation_source_count,
        "overallocation_count": overallocation_count,
        "active_unfilled_credit_mismatch_count": (
            active_unfilled_credit_mismatch_count
        ),
        "allocation_lot_mismatch_count": allocation_lot_mismatch_count,
        "mismatch_count": (
            source_mismatch_count
            + lot_mismatch_count
            + economic_mismatch_count
            + allocation_lot_mismatch_count
        ),
        "lot_accounting_mismatch_count": lot_mismatch_count,
        "lot_economic_mismatch_count": economic_mismatch_count,
        "component_sha256": {
            field: _canonical_json_sha256(rows)
            for field, rows in sorted(component_rows.items())
        },
        "independent_target_build_sources": independent_summary,
        "independent_target_build": (
            independent_summary[0] if len(independent_summary) == 1 else None
        ),
        "source_transition": {
            **({"absent_retirement_event_count": len(transition["absent_retirement_events"]),
                "absent_retirement_set_sha256": transition.get("absent_retirement_set_sha256")}
               if transition.get("absent_retirement_events") else {}),
            "replacement_event_count": len(transition.get("replacement_events", [])),
            "replacement_set_sha256": transition.get("replacement_set_sha256"),
            "durable_fill_event_count": len(transition.get("durable_fill_events", [])),
            "durable_fill_set_sha256": transition.get("durable_fill_set_sha256"),
            "native_active_buy_source_count": len(transition.get("native_active_buy_sources", [])),
            "native_active_buy_set_sha256": transition.get("native_active_buy_set_sha256"),
        },
        "active_unfilled_credit": {
            "source_count": len(source_rows),
            "source_quantity_antal": _exact_text(recovery_source_quantity),
            "executed_recovery_credit_antal": "0",
            "economic_restoration_credit_antal": "0",
            "all_sources_explicit_zero_credit": (
                active_unfilled_credit_mismatch_count == 0
            ),
            "source_set_sha256": _canonical_json_sha256(sources),
            "allocation_set_sha256": _canonical_json_sha256(allocations),
        },
        "terminal_withdrawal": {
            "event_count": len(events),
            "sale_lot_count": len(
                {
                    str(row.get("sale_lot_id") or "")
                    for row in events
                    if isinstance(row, dict)
                }
            ),
            "withdrawal_antal": _exact_text(withdrawal_antal),
            "current_credit_antal": "0",
            "event_set_sha256": _canonical_json_sha256(events),
            "history_preserved": withdrawal_event_ids.issubset(
                withdrawal_history_event_ids
            ),
            "expired_credit_removed": all(
                not any(
                    str(current.get("decision_id") or "")
                    == str(event.get("decision_id") or "")
                    and str(current.get("sale_lot_id") or "")
                    == str(event.get("sale_lot_id") or "")
                    for current in preimage.get("current_terminal_closures", []) or []
                    if isinstance(current, dict)
                )
                for event in events
                if isinstance(event, dict)
            ),
        },
    }


def _five_role_open_lot_sets(preimage: dict[str, Any]) -> tuple[list[str], list[str]]:
    accounting: list[str] = []
    economic: list[str] = []
    for lot in preimage.get("immutable_sale_lots", []) or []:
        if not isinstance(lot, dict):
            raise ValueError("immutable sale lot is not an object")
        lot_id = str(lot.get("sale_lot_id") or "")
        if not lot_id:
            raise ValueError("immutable sale lot identity is missing")
        remaining = _five_role_first_exact(
            lot,
            ("remaining_open_quantity_exact", "accounting_unreserved_quantity_exact"),
            Decimal("0"),
        ) or Decimal("0")
        unrestored = _five_role_first_exact(
            lot,
            ("economic_unrestored_quantity_exact", "economic_unrestored_antal_exact"),
            Decimal("0"),
        ) or Decimal("0")
        if remaining > 0:
            accounting.append(lot_id)
        if unrestored > 0:
            economic.append(lot_id)
    return sorted(accounting), sorted(economic)


def _five_role_projection_set(
    preimage: dict[str, Any], normalized_graph_sha256: str
) -> dict[str, dict[str, Any]]:
    accounting_ids, economic_ids = _five_role_open_lot_sets(preimage)
    open_ids = set(accounting_ids) | set(economic_ids)
    projections: dict[str, dict[str, Any]] = {}
    for role in FIVE_ROLE_SPECS:
        if role == "path":
            fields: dict[str, Any] = {
                "current_accounting_open_lot_ids": accounting_ids,
                "current_economically_unrestored_lot_ids": economic_ids,
                "open_lot_projection": [
                    copy.deepcopy(lot)
                    for lot in preimage.get("immutable_sale_lots", []) or []
                    if str(lot.get("sale_lot_id") or "") in open_ids
                ],
            }
        else:
            fields = {
                field: copy.deepcopy(preimage.get(field, []) or [])
                for field in FIVE_ROLE_PROJECTION_FIELDS[role]
            }
            if role in {"remediation", "dynamic", "mirror"}:
                fields["current_accounting_open_lot_ids"] = accounting_ids
                fields["current_economically_unrestored_lot_ids"] = economic_ids
        projection: dict[str, Any] = {
            "schema_version": 1,
            "role": role,
            "normalized_graph_sha256": normalized_graph_sha256,
            "fields": fields,
        }
        projection_sha256 = _canonical_json_sha256(projection)
        projection["projection_sha256"] = projection_sha256
        projections[role] = projection
    return projections


def _validate_five_role_projection_set(
    normalized_graph: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    preimage = normalized_graph["normalized_graph_preimage"]
    expected = _five_role_projection_set(
        preimage, normalized_graph["normalized_graph_sha256"]
    )
    observed = normalized_graph.get("role_projections")
    if observed != expected:
        raise ValueError("five-role normalized graph role projections are stale")
    if normalized_graph.get("role_projection_set_sha256") != _canonical_json_sha256(
        expected
    ):
        raise ValueError("five-role role projection set hash is invalid")
    return expected


def _five_role_lineage_maps(
    preimage: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    lots: dict[str, dict[str, Any]] = {}
    for lot in preimage.get("immutable_sale_lots", []) or []:
        if not isinstance(lot, dict):
            raise ValueError("immutable sale lot is not an object")
        lot_id = str(lot.get("sale_lot_id") or "")
        if not lot_id or lot_id in lots:
            raise ValueError("immutable sale lot identity is missing or duplicated")
        lots[lot_id] = lot
    lineages: dict[str, dict[str, Any]] = {}
    for lineage in preimage.get("effective_lineages", []) or []:
        if not isinstance(lineage, dict):
            raise ValueError("effective lineage is not an object")
        lineage_id = str(lineage.get("effective_lineage_id") or "")
        sale_lot_ids = lineage.get("sale_lot_ids")
        if (
            not lineage_id
            or lineage_id in lineages
            or not isinstance(sale_lot_ids, list)
            or any(str(lot_id) not in lots for lot_id in sale_lot_ids)
        ):
            raise ValueError("effective lineage identity or sale-lot set is invalid")
        lineages[lineage_id] = lineage
    for lot_id, lot in lots.items():
        lineage_id = str(lot.get("effective_lineage_id") or "")
        lineage = lineages.get(lineage_id)
        if lineage is None or lot_id not in [str(value) for value in lineage["sale_lot_ids"]]:
            raise ValueError(f"sale lot is missing from its effective lineage: {lot_id}")
    return lots, lineages


def _five_role_exact_sum(
    lots: list[dict[str, Any]], fields: tuple[str, ...]
) -> Decimal:
    return sum(
        (
            _five_role_first_exact(lot, fields, Decimal("0")) or Decimal("0")
            for lot in lots
        ),
        Decimal("0"),
    )


def _five_role_require_row_quantity(
    row: dict[str, Any], fields: tuple[str, ...], expected: Decimal, role: str
) -> None:
    for field in fields:
        if field not in row:
            continue
        observed = _five_role_first_exact(row, (field,))
        if observed != expected:
            raise ValueError(f"five-role {role} row {field} differs from graph")


def _five_role_generated_rows(
    role: str, preimage: dict[str, Any]
) -> list[dict[str, Any]]:
    lots, lineages = _five_role_lineage_maps(preimage)
    rows: list[dict[str, Any]] = []
    for lineage_id in sorted(lineages):
        lineage = lineages[lineage_id]
        lot_ids = [str(value) for value in lineage["sale_lot_ids"]]
        lineage_lots = [lots[lot_id] for lot_id in lot_ids]
        if not lineage_lots:
            continue
        first = lineage_lots[0]
        scope = {
            "tenant_session_id": str(
                lineage.get("tenant_session_id")
                or first.get("tenant_session_id")
                or ""
            ),
            "account_id": str(lineage.get("account_id") or first.get("account_id") or ""),
            "orderbook_id": str(
                lineage.get("orderbook_id") or first.get("orderbook_id") or ""
            ),
            "recovery_cycle_id": str(
                lineage.get("recovery_cycle_id")
                or first.get("recovery_cycle_id")
                or lineage_id
            ),
            "effective_lineage_id": lineage_id,
        }
        sold = _five_role_exact_sum(
            lineage_lots, ("normalized_sold_quantity_exact", "sold_quantity_exact")
        )
        filled = _five_role_exact_sum(
            lineage_lots, ("qualifying_filled_quantity_exact",)
        )
        active = _five_role_exact_sum(
            lineage_lots, ("active_recovery_quantity_exact",)
        )
        terminal = _five_role_exact_sum(
            lineage_lots, ("terminal_closure_quantity_exact",)
        )
        remaining = _five_role_exact_sum(
            lineage_lots, ("remaining_open_quantity_exact",)
        )
        economic = _five_role_exact_sum(
            lineage_lots, ("economic_unrestored_quantity_exact",)
        )
        accounting_ids = sorted(
            lot_id
            for lot_id, lot in zip(lot_ids, lineage_lots)
            if (_five_role_first_exact(lot, ("remaining_open_quantity_exact",), Decimal("0")) or Decimal("0")) > 0
        )
        economic_ids = sorted(
            lot_id
            for lot_id, lot in zip(lot_ids, lineage_lots)
            if (_five_role_first_exact(lot, ("economic_unrestored_quantity_exact",), Decimal("0")) or Decimal("0")) > 0
        )
        if role == "remediation":
            row = {
                **scope,
                "sale_lots": [
                    {
                        "sale_lot_id": lot_id,
                        "sale_transaction_id": lot.get("sale_transaction_id"),
                        "sale_timestamp": lot.get("sale_timestamp"),
                        "sold_quantity": _exact_text(
                            _five_role_first_exact(
                                lot, ("normalized_sold_quantity_exact",), Decimal("0")
                            )
                            or Decimal("0")
                        ),
                        "qualifying_filled_quantity": _exact_text(
                            _five_role_first_exact(
                                lot, ("qualifying_filled_quantity_exact",), Decimal("0")
                            )
                            or Decimal("0")
                        ),
                        "active_recovery_quantity": _exact_text(
                            _five_role_first_exact(
                                lot, ("active_recovery_quantity_exact",), Decimal("0")
                            )
                            or Decimal("0")
                        ),
                        "closed_no_reentry_quantity": _exact_text(
                            _five_role_first_exact(
                                lot, ("terminal_closure_quantity_exact",), Decimal("0")
                            )
                            or Decimal("0")
                        ),
                        "remaining_open_quantity": _exact_text(
                            _five_role_first_exact(
                                lot, ("remaining_open_quantity_exact",), Decimal("0")
                            )
                            or Decimal("0")
                        ),
                        "economic_unrestored_quantity_exact": _exact_text(
                            _five_role_first_exact(
                                lot, ("economic_unrestored_quantity_exact",), Decimal("0")
                            )
                            or Decimal("0")
                        ),
                    }
                    for lot_id, lot in zip(lot_ids, lineage_lots)
                ],
                "normalized_sale_quantity_total": _exact_text(sold),
                "later_filled_quantity": _exact_text(filled),
                "sale_attributed_active_buy_quantity": _exact_text(active),
                "closed_no_reentry_quantity": _exact_text(terminal),
                "remaining_open_quantity": _exact_text(remaining),
                "economic_unrestored_quantity_exact": _exact_text(economic),
                "current_planning_credit_quantity": "0",
                "current_economic_restoration_credit_quantity": "0",
            }
        else:
            row = {
                **scope,
                "sale_lot_ids": lot_ids,
                "open_sale_lot_ids": accounting_ids,
                "accounting_open_sale_lot_ids": accounting_ids,
                "economically_unrestored_sale_lot_ids": economic_ids,
                "sale_attributed_active_buy_quantity": _exact_text(active),
                "accounting_unreserved_quantity_exact": _exact_text(remaining),
                "economic_unrestored_quantity_exact": _exact_text(economic),
                "current_planning_credit_quantity": "0",
                "current_economic_restoration_credit_quantity": "0",
                "unfilled_active_reservation_economic_credit_quantity": "0",
            }
            if role == "mirror":
                row.update(
                    {
                        "r137_sale_lot_ids": lot_ids,
                        "r137_normalized_sold_quantity_exact": _exact_text(sold),
                        "r137_qualifying_filled_quantity_exact": _exact_text(filled),
                        "r137_active_recovery_quantity_exact": _exact_text(active),
                        "r137_terminal_closure_quantity_exact": _exact_text(terminal),
                        "r137_remaining_open_quantity_exact": _exact_text(remaining),
                        "remaining_open_quantity_exact": _exact_text(remaining),
                        "terminal_closure_quantity_exact": _exact_text(terminal),
                    }
                )
        rows.append(row)
    return rows


def _five_role_row_lot_ids(role: str, row: dict[str, Any]) -> list[str]:
    if role == "remediation" and isinstance(row.get("sale_lots"), list):
        if any(not isinstance(lot, dict) for lot in row["sale_lots"]):
            raise ValueError("five-role remediation row contains a non-object sale lot")
        return [str(lot.get("sale_lot_id") or "") for lot in row["sale_lots"]]
    values = row.get("sale_lot_ids", [])
    if values is None:
        values = []
    if not isinstance(values, list):
        raise ValueError(f"five-role {role} sale_lot_ids must be an array")
    return [str(value) for value in values]


def _five_role_validate_role_rows(
    role: str, preimage: dict[str, Any], payload: dict[str, Any]
) -> dict[str, Any]:
    lots, lineages = _five_role_lineage_maps(preimage)
    rows_value = payload.get("rows")
    if rows_value == []:
        rows_value = _five_role_generated_rows(role, preimage)
        payload["rows"] = rows_value
    if not isinstance(rows_value, list) or any(not isinstance(row, dict) for row in rows_value):
        raise ValueError(f"five-role {role} rows must be an object array")
    referenced: set[str] = set()
    semantic_row_count = 0
    for row in rows_value:
        row_ids = _five_role_row_lot_ids(role, row)
        if not row_ids:
            raise ValueError(f"five-role {role} row has no normalized sale-lot scope")
        semantic_row_count += 1
        if any(not lot_id for lot_id in row_ids) or len(row_ids) != len(set(row_ids)):
            raise ValueError(f"five-role {role} row has missing or duplicate lot IDs")
        if referenced.intersection(row_ids):
            raise ValueError(f"five-role {role} assigns a sale lot more than once")
        if any(lot_id not in lots for lot_id in row_ids):
            raise ValueError(f"five-role {role} row references an unknown sale lot")
        referenced.update(row_ids)
        lineage_ids = {str(lots[lot_id].get("effective_lineage_id") or "") for lot_id in row_ids}
        if len(lineage_ids) != 1:
            raise ValueError(f"five-role {role} row mixes effective lineages")
        lineage_id = next(iter(lineage_ids))
        lineage = lineages.get(lineage_id)
        if lineage is None or row_ids != [str(value) for value in lineage["sale_lot_ids"]]:
            raise ValueError(f"five-role {role} row sale-lot set differs from graph lineage")
        lineage_lots = [lots[lot_id] for lot_id in row_ids]
        first = lineage_lots[0]
        for field in ("tenant_session_id", "account_id", "orderbook_id"):
            expected = str(lineage.get(field) or first.get(field) or "")
            if expected and str(row.get(field) or "") != expected:
                raise ValueError(f"five-role {role} row {field} differs from graph")
        if row.get("effective_lineage_id") not in (None, "", lineage_id):
            raise ValueError(f"five-role {role} row effective lineage differs from graph")
        sold = _five_role_exact_sum(
            lineage_lots, ("normalized_sold_quantity_exact", "sold_quantity_exact")
        )
        filled = _five_role_exact_sum(lineage_lots, ("qualifying_filled_quantity_exact",))
        active = _five_role_exact_sum(lineage_lots, ("active_recovery_quantity_exact",))
        terminal = _five_role_exact_sum(lineage_lots, ("terminal_closure_quantity_exact",))
        remaining = _five_role_exact_sum(lineage_lots, ("remaining_open_quantity_exact",))
        economic = _five_role_exact_sum(lineage_lots, ("economic_unrestored_quantity_exact",))
        required_fields = {
            "remediation": (
                "normalized_sale_quantity_total",
                "later_filled_quantity",
                "sale_attributed_active_buy_quantity",
                "closed_no_reentry_quantity",
                "remaining_open_quantity",
                "economic_unrestored_quantity_exact",
                "current_planning_credit_quantity",
                "current_economic_restoration_credit_quantity",
            ),
            "dynamic": (
                "sale_lot_ids",
                "open_sale_lot_ids",
                "accounting_open_sale_lot_ids",
                "economically_unrestored_sale_lot_ids",
                "sale_attributed_active_buy_quantity",
                "accounting_unreserved_quantity_exact",
                "economic_unrestored_quantity_exact",
                "current_planning_credit_quantity",
                "current_economic_restoration_credit_quantity",
                "unfilled_active_reservation_economic_credit_quantity",
            ),
            "mirror": (
                "sale_lot_ids",
                "open_sale_lot_ids",
                "accounting_open_sale_lot_ids",
                "economically_unrestored_sale_lot_ids",
                "r137_sale_lot_ids",
                "r137_normalized_sold_quantity_exact",
                "r137_qualifying_filled_quantity_exact",
                "r137_active_recovery_quantity_exact",
                "r137_terminal_closure_quantity_exact",
                "r137_remaining_open_quantity_exact",
                "economic_unrestored_quantity_exact",
                "current_planning_credit_quantity",
                "current_economic_restoration_credit_quantity",
                "unfilled_active_reservation_economic_credit_quantity",
            ),
        }[role]
        if any(field not in row for field in required_fields):
            raise ValueError(f"five-role {role} row semantic quantities are incomplete")
        _five_role_require_row_quantity(
            row,
            ("normalized_sale_quantity_total", "sold_quantity", "r137_normalized_sold_quantity_exact"),
            sold,
            role,
        )
        _five_role_require_row_quantity(
            row,
            ("later_filled_quantity", "r137_qualifying_filled_quantity_exact"),
            filled,
            role,
        )
        _five_role_require_row_quantity(
            row,
            ("sale_attributed_active_buy_quantity", "r137_active_recovery_quantity_exact"),
            active,
            role,
        )
        _five_role_require_row_quantity(
            row,
            ("closed_no_reentry_quantity", "terminal_closure_quantity_exact", "r137_terminal_closure_quantity_exact"),
            terminal,
            role,
        )
        _five_role_require_row_quantity(
            row,
            ("remaining_open_quantity", "accounting_unreserved_quantity_exact", "remaining_open_quantity_exact", "r137_remaining_open_quantity_exact"),
            remaining,
            role,
        )
        _five_role_require_row_quantity(
            row, ("economic_unrestored_quantity_exact",), economic, role
        )
        for field in (
            "current_planning_credit_quantity",
            "current_economic_restoration_credit_quantity",
            "unfilled_active_reservation_economic_credit_quantity",
        ):
            if field in row and _five_role_first_exact(row, (field,)) != 0:
                raise ValueError(f"five-role {role} row grants unfilled {field}")
        accounting_ids = sorted(
            lot_id
            for lot_id in row_ids
            if (_five_role_first_exact(lots[lot_id], ("remaining_open_quantity_exact",), Decimal("0")) or Decimal("0")) > 0
        )
        economic_ids = sorted(
            lot_id
            for lot_id in row_ids
            if (_five_role_first_exact(lots[lot_id], ("economic_unrestored_quantity_exact",), Decimal("0")) or Decimal("0")) > 0
        )
        for field, expected_ids in (
            ("open_sale_lot_ids", accounting_ids),
            ("accounting_open_sale_lot_ids", accounting_ids),
            ("economically_unrestored_sale_lot_ids", economic_ids),
            ("r137_sale_lot_ids", row_ids),
        ):
            if field in row and [str(value) for value in row[field]] != expected_ids:
                raise ValueError(f"five-role {role} row {field} differs from graph")
        if role == "remediation" and isinstance(row.get("sale_lots"), list):
            for projected, lot_id in zip(row["sale_lots"], row_ids):
                canonical = lots[lot_id]
                if (
                    str(projected.get("sale_transaction_id") or "")
                    != str(canonical.get("sale_transaction_id") or "")
                    or str(projected.get("sale_timestamp") or "")
                    != str(canonical.get("sale_timestamp") or "")
                ):
                    raise ValueError("five-role remediation nested sale identity differs from graph")
                for fields, canonical_field in (
                    (("sold_quantity", "normalized_sold_quantity_exact"), "normalized_sold_quantity_exact"),
                    (("qualifying_filled_quantity",), "qualifying_filled_quantity_exact"),
                    (("active_recovery_quantity",), "active_recovery_quantity_exact"),
                    (("closed_no_reentry_quantity",), "terminal_closure_quantity_exact"),
                    (("remaining_open_quantity",), "remaining_open_quantity_exact"),
                    (("economic_unrestored_quantity_exact",), "economic_unrestored_quantity_exact"),
                ):
                    _five_role_require_row_quantity(
                        projected,
                        fields,
                        _five_role_first_exact(canonical, (canonical_field,), Decimal("0"))
                        or Decimal("0"),
                        role,
                    )
    if referenced != set(lots):
        raise ValueError(f"five-role {role} rows do not cover the full normalized lot set")
    return {
        "status": "PASSED",
        "native_row_count": len(rows_value),
        "semantic_row_count": semantic_row_count,
        "referenced_sale_lot_count": len(referenced),
        "complete_sale_lot_parity": True,
        "native_rows_sha256": _canonical_json_sha256(rows_value),
    }


def _five_role_validate_path_payload(
    preimage: dict[str, Any], payload: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    lots, lineages = _five_role_lineage_maps(preimage)
    accounting_ids, economic_ids = _five_role_open_lot_sets(preimage)
    required_ids = set(accounting_ids) | set(economic_ids)
    path_lots = payload.get("lots")
    if not isinstance(path_lots, list) or any(not isinstance(row, dict) for row in path_lots):
        raise ValueError("five-role path lots must be a schema-2 object array")
    path_by_id = {str(row.get("sale_lot_id") or ""): row for row in path_lots}
    if any(not lot_id for lot_id in path_by_id) or len(path_by_id) != len(path_lots):
        raise ValueError("five-role path lot identity is missing or duplicated")
    if set(path_by_id) != required_ids:
        raise ValueError("five-role path lot set differs from normalized open-lot set")
    if [str(value) for value in payload.get("current_accounting_open_lot_ids", [])] != accounting_ids:
        raise ValueError("five-role path accounting-open lot set differs from graph")
    if [str(value) for value in payload.get("current_economically_unrestored_lot_ids", [])] != economic_ids:
        raise ValueError("five-role path economic-open lot set differs from graph")
    blocker_codes: set[str] = set()
    required_evidence_fields = (
        "exclusive_post_sale_start",
        "first_completed_session",
        "last_completed_session",
        "expected_session_dates",
        "observed_session_dates",
        "minimum_low",
        "minimum_low_date",
        "maximum_positive_drop_percent",
        "latest_completed_close",
        "current_quote_separate",
        "first_8pct_review_alarm",
        "rebound_from_trailing_low",
        "recorded_stages",
        "session_set_status",
        "strict_schema2_status",
        "path_governance_state",
        "blocker_codes",
        "unfilled_reservation_economic_credit_quantity_exact",
    )
    for lot_id in sorted(required_ids):
        row = path_by_id[lot_id]
        canonical = lots[lot_id]
        lineage_id = str(canonical.get("effective_lineage_id") or "")
        lineage = lineages.get(lineage_id)
        if lineage is None or lot_id not in [str(value) for value in lineage["sale_lot_ids"]]:
            raise ValueError(f"five-role path lineage differs from graph: {lot_id}")
        for field in (
            "tenant_session_id",
            "account_id",
            "orderbook_id",
            "recovery_cycle_id",
            "sale_transaction_id",
            "sale_timestamp",
        ):
            expected = canonical.get(field)
            if expected in (None, ""):
                expected = lineage.get(field)
            if expected not in (None, "") and str(row.get(field) or "") != str(expected):
                raise ValueError(f"five-role path {field} differs from graph: {lot_id}")
        if row.get("effective_lineage_id") not in (None, "", lineage_id):
            raise ValueError(f"five-role path lineage ID differs from graph: {lot_id}")
        for path_field, canonical_field in (
            ("normalized_sold_quantity_exact", "normalized_sold_quantity_exact"),
            ("qualifying_filled_quantity_exact", "qualifying_filled_quantity_exact"),
            ("active_unfilled_reservation_quantity_exact", "active_recovery_quantity_exact"),
            ("terminal_current_credit_quantity_exact", "terminal_closure_quantity_exact"),
            ("accounting_unreserved_quantity_exact", "remaining_open_quantity_exact"),
            ("economic_unrestored_quantity_exact", "economic_unrestored_quantity_exact"),
        ):
            expected = _five_role_first_exact(canonical, (canonical_field,), Decimal("0")) or Decimal("0")
            if _five_role_first_exact(row, (path_field,)) != expected:
                raise ValueError(f"five-role path {path_field} differs from graph: {lot_id}")
        if any(field not in row for field in required_evidence_fields):
            raise ValueError(f"five-role path evidence surface is incomplete: {lot_id}")
        if _five_role_first_exact(
            row, ("unfilled_reservation_economic_credit_quantity_exact",)
        ) != 0:
            raise ValueError(f"five-role path grants active unfilled economic credit: {lot_id}")
        strict_status = str(row.get("strict_schema2_status") or "")
        if canonical.get("sale_timestamp_precision") == "BROKER_DATE_ONLY" and (
            strict_status != "PATH_EVIDENCE_INCOMPLETE"
            or row.get("path_governance_state") != "PATH_EVIDENCE_INCOMPLETE"
            or row.get("date_only_evidence") != canonical.get("date_only_evidence")
            or row.get("sale_timestamp_precision") != "BROKER_DATE_ONLY"
            or row.get("exclusive_post_sale_start") not in (None, "")
            or (isinstance(row.get("path_boundary"), dict)
                and row["path_boundary"].get("start_exclusive") not in (None, ""))
        ):
            raise ValueError("date-only sale path must preserve precision and remain incomplete")
        path_state = str(row.get("path_governance_state") or "")
        row_blockers = row.get("blocker_codes")
        if not isinstance(row_blockers, list) or any(not str(code) for code in row_blockers):
            raise ValueError(f"five-role path blocker list is invalid: {lot_id}")
        expected_sessions = row.get("expected_session_dates")
        observed_sessions = row.get("observed_session_dates")
        alarm = row.get("first_8pct_review_alarm")
        stages = row.get("recorded_stages")
        if not isinstance(alarm, dict) or not isinstance(stages, list):
            raise ValueError(f"five-role path alarm/stage evidence is invalid: {lot_id}")
        if strict_status == "COMPLETE":
            if (
                row_blockers
                or not isinstance(expected_sessions, list)
                or not isinstance(observed_sessions, list)
                or expected_sessions != observed_sessions
                or not row.get("exclusive_post_sale_start")
                or not row.get("first_completed_session")
                or not row.get("last_completed_session")
                or row.get("minimum_low") is None
                or not row.get("minimum_low_date")
                or row.get("maximum_positive_drop_percent") is None
                or row.get("latest_completed_close") is None
            ):
                raise ValueError(f"five-role complete path evidence is incomplete: {lot_id}")
            if alarm.get("crossed") is True and not (
                alarm.get("first_crossing_date") or alarm.get("first_crossing_at")
            ):
                raise ValueError(f"five-role path first crossing is unverified: {lot_id}")
        else:
            if not row_blockers:
                raise ValueError(f"five-role blocked path has no blocker codes: {lot_id}")
            blocker_codes.update(str(code) for code in row_blockers)
            if path_state in FIVE_ROLE_FAIL_CLOSED_PATH_STATES:
                blocker_codes.add(path_state)
            else:
                blocker_codes.add("PATH_EVIDENCE_INCOMPLETE")
        if row.get("eight_percent_alarm_creates_stage") not in (None, False):
            raise ValueError(f"five-role path forges the 8 percent alarm into a stage: {lot_id}")
        for stage in stages:
            if not isinstance(stage, dict):
                raise ValueError(f"five-role path stage is not an object: {lot_id}")
            if not stage.get("stage_decision_id") or not isinstance(
                stage.get("exact_applicable_lot_ids"), list
            ):
                raise ValueError(f"five-role path stage identity/scope is invalid: {lot_id}")
            if stage.get("applies_to_this_exact_lot") is True and lot_id not in [
                str(value) for value in stage["exact_applicable_lot_ids"]
            ]:
                raise ValueError(f"five-role path stage exact scope is invalid: {lot_id}")
    summary = {
        "status": "PASSED",
        "native_row_count": len(path_lots),
        "referenced_sale_lot_count": len(path_by_id),
        "complete_sale_lot_parity": True,
        "native_rows_sha256": _canonical_json_sha256(path_lots),
        "path_blocker_count": len(blocker_codes),
        "path_blocker_codes": sorted(blocker_codes),
    }
    return summary, sorted(blocker_codes)


def normalize_five_role_governance_graph(
    graph: dict[str, Any],
    *,
    generation_id: str,
    evaluated_at: str,
    source_bindings: list[dict[str, Any]],
    native_mcp_binding: dict[str, Any],
    terminal_withdrawal_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one deterministic lifecycle graph used by all five renderers."""

    if not isinstance(graph, dict) or not generation_id:
        raise ValueError("normalized governance graph input is invalid")
    evaluation_time = _posted_delta_aware_timestamp(
        evaluated_at, "five-role evaluated_at"
    )
    if graph.get("artifact") == FIVE_ROLE_NORMALIZED_GRAPH_ARTIFACT:
        source = graph.get("normalized_graph_preimage")
        if not isinstance(source, dict):
            raise ValueError("normalized graph envelope has no preimage")
        preimage = copy.deepcopy(source)
    else:
        preimage = copy.deepcopy(graph)
    preimage["artifact"] = "PORTFOLIO_GOVERNANCE_NORMALIZED_GRAPH_PREIMAGE"
    preimage["schema_version"] = 1
    preimage["generation_id"] = generation_id
    preimage["lifecycle_order"] = list(FIVE_ROLE_LIFECYCLE_ORDER)
    pinned_sources = _pin_five_role_source_bindings(source_bindings)
    _five_role_apply_independent_target_build(preimage)
    _five_role_apply_native_source_transitions(
        preimage, pinned_sources, evaluation_time
    )
    _five_role_enforce_active_unfilled_zero_credit(preimage)
    events = _five_role_apply_terminal_withdrawals(
        preimage, terminal_withdrawal_manifest, evaluation_time
    )
    _five_role_refresh_current_summary(preimage)
    if isinstance(preimage.get("summary"), dict) and isinstance(
        preimage["summary"].get("post_base_metrics_scope"), dict
    ):
        preimage["post_base_scope_contract_version"] = 1
    native_account_bindings = _five_role_native_account_bindings(
        pinned_sources, evaluation_time
    )
    native = _five_role_native_binding(native_mcp_binding)
    parity = _five_role_current_parity(preimage)
    terminal_parity = parity["terminal_withdrawal"]
    if (
        not parity["sold_lot_parity"]
        or not parity["current_source_parity"]
        or not terminal_parity["history_preserved"]
        or not terminal_parity["expired_credit_removed"]
    ):
        raise ValueError("normalized graph current accounting/economic parity failed")
    graph_sha256 = _canonical_json_sha256(preimage)
    role_projections = _five_role_projection_set(preimage, graph_sha256)
    envelope = {
        "artifact": FIVE_ROLE_NORMALIZED_GRAPH_ARTIFACT,
        "schema_version": 1,
        "generated_at": evaluation_time.isoformat(timespec="seconds"),
        "evaluated_at": evaluation_time.isoformat(timespec="seconds"),
        "generation_id": generation_id,
        "normalized_graph_sha256": graph_sha256,
        "pinned_input_set_sha256": _canonical_json_sha256(pinned_sources),
        "lifecycle_event_set_sha256": _canonical_json_sha256(events),
        "native_mcp_account_bindings_sha256": _canonical_json_sha256(
            native_account_bindings
        ),
        "role_projection_set_sha256": _canonical_json_sha256(role_projections),
        **native,
        "source_bindings": pinned_sources,
        "native_mcp_account_bindings": native_account_bindings,
        "role_projections": role_projections,
        "current_parity": parity,
        "completion_blocker_codes": _five_role_blocker_codes(preimage),
        "normalized_graph_preimage": preimage,
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
            "tracked_repository_mutation": False,
        },
    }
    return envelope


def _validate_five_role_normalized_graph(
    normalized_graph: Any,
) -> dict[str, Any]:
    if (
        not isinstance(normalized_graph, dict)
        or normalized_graph.get("artifact") != FIVE_ROLE_NORMALIZED_GRAPH_ARTIFACT
        or normalized_graph.get("schema_version") != 1
        or not isinstance(normalized_graph.get("normalized_graph_preimage"), dict)
        or not isinstance(normalized_graph.get("source_bindings"), list)
        or not normalized_graph.get("source_bindings")
        or not isinstance(normalized_graph.get("native_mcp_account_bindings"), list)
        or not isinstance(normalized_graph.get("role_projections"), dict)
    ):
        raise ValueError("five-role normalized graph envelope is invalid")
    for field in FIVE_ROLE_BINDING_FIELDS:
        value = normalized_graph.get(field)
        if not value or (field.endswith("sha256") and not _publication_sha256(value)):
            raise ValueError(f"five-role normalized graph is missing {field}")
    preimage = normalized_graph["normalized_graph_preimage"]
    if (
        normalized_graph["normalized_graph_sha256"]
        != _canonical_json_sha256(preimage)
        or normalized_graph["pinned_input_set_sha256"]
        != _canonical_json_sha256(normalized_graph["source_bindings"])
        or normalized_graph["lifecycle_event_set_sha256"]
        != _canonical_json_sha256(preimage.get("terminal_withdrawal_events", []) or [])
        or normalized_graph["native_mcp_account_bindings_sha256"]
        != _canonical_json_sha256(normalized_graph["native_mcp_account_bindings"])
        or preimage.get("lifecycle_order") != list(FIVE_ROLE_LIFECYCLE_ORDER)
    ):
        raise ValueError("five-role normalized graph hashes are invalid")
    scopes = [
        (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        for row in normalized_graph["native_mcp_account_bindings"]
        if isinstance(row, dict)
    ]
    if (
        scopes != list(FIVE_ROLE_REQUIRED_NATIVE_SCOPES)
        or any(
            row.get("source_count") != FIVE_ROLE_REQUIRED_NATIVE_SOURCE_COUNT
            or row.get("successful_source_count")
            != FIVE_ROLE_REQUIRED_NATIVE_SOURCE_COUNT
            or row.get("authorization_off") is not True
            or row.get("semantic_source_roles")
            != list(FIVE_ROLE_REQUIRED_NATIVE_SEMANTIC_ROLES)
            or not isinstance(row.get("semantic_source_bindings"), list)
            or len(row["semantic_source_bindings"])
            != FIVE_ROLE_REQUIRED_NATIVE_SOURCE_COUNT
            or row.get("semantic_source_binding_set_sha256")
            != _canonical_json_sha256(row["semantic_source_bindings"])
            for row in normalized_graph["native_mcp_account_bindings"]
        )
    ):
        raise ValueError("five-role native MCP exact account binding is invalid")
    _validate_five_role_projection_set(normalized_graph)
    parity = _five_role_current_parity(preimage)
    if parity != normalized_graph.get("current_parity"):
        raise ValueError("five-role normalized graph parity summary is stale")
    terminal_parity = parity["terminal_withdrawal"]
    if (
        not parity["sold_lot_parity"]
        or not parity["current_source_parity"]
        or not terminal_parity["history_preserved"]
        or not terminal_parity["expired_credit_removed"]
    ):
        raise ValueError("five-role normalized graph parity failed")
    return normalized_graph


def _run_five_role_validator(
    role: str, payload: dict[str, Any], validators: dict[str, Any] | None
) -> None:
    if not validators or role not in validators:
        return
    validator = validators[role]
    if not callable(validator):
        raise ValueError(f"five-role validator is not callable: {role}")
    result = validator(payload)
    if result is False:
        raise ValueError(f"five-role independent validation failed: {role}")
    if isinstance(result, str) and result:
        raise ValueError(f"five-role independent validation failed: {role}: {result}")
    if isinstance(result, (list, tuple)) and result:
        raise ValueError(
            f"five-role independent validation failed: {role}: "
            + "; ".join(str(item) for item in result)
        )


def _validate_staged_five_role_publication(
    pinned: dict[str, Any], release_id: str
) -> None:
    """Run the independent cross-role validator before any pointer swap."""

    try:
        from scripts.verify_buyback_ladder_artifact import (
            validate_five_role_governance_publication,
        )
    except ModuleNotFoundError as exc:
        if exc.name != "scripts":
            raise
        from verify_buyback_ladder_artifact import (  # type: ignore[no-redef]
            validate_five_role_governance_publication,
        )

    errors = validate_five_role_governance_publication(
        pinned,
        expected_release_id=release_id,
    )
    if errors:
        raise ValueError(
            "five-role staged publication failed independent semantic validation: "
            + "; ".join(errors)
        )


def render_five_role_governance_roles(
    normalized_graph: dict[str, Any],
    role_payloads: dict[str, dict[str, Any]],
    *,
    validators: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Render all role documents from one validated normalized graph binding."""

    graph = copy.deepcopy(_validate_five_role_normalized_graph(normalized_graph))
    if not isinstance(role_payloads, dict) or set(role_payloads) != set(FIVE_ROLE_SPECS):
        raise ValueError("five-role payload set must contain exactly five roles")
    prepared: dict[str, dict[str, Any]] = {}
    semantic_parity: dict[str, dict[str, Any]] = {}
    path_blockers: list[str] = []
    for role, (artifact, schema_version, _) in FIVE_ROLE_SPECS.items():
        source = role_payloads.get(role)
        if not isinstance(source, dict):
            raise ValueError(f"five-role payload is not an object: {role}")
        if source.get("artifact") != artifact or source.get("schema_version") != schema_version:
            raise ValueError(f"five-role identity mismatch: {role}")
        payload = copy.deepcopy(source)
        if role in {"remediation", "dynamic", "mirror"}:
            semantic_parity[role] = _five_role_validate_role_rows(
                role, graph["normalized_graph_preimage"], payload
            )
        elif role == "path":
            semantic_parity[role], path_blockers = _five_role_validate_path_payload(
                graph["normalized_graph_preimage"], payload
            )
        else:
            semantic_parity[role] = {
                "status": "PASSED",
                "referenced_sale_lot_count": len(
                    graph["normalized_graph_preimage"].get("immutable_sale_lots", [])
                    or []
                ),
                "complete_sale_lot_parity": True,
            }
        prepared[role] = payload
    graph["completion_blocker_codes"] = sorted(
        set(graph.get("completion_blocker_codes", [])) | set(path_blockers)
    )
    for role, summary in semantic_parity.items():
        summary["semantic_projection_sha256"] = graph["role_projections"][role][
            "projection_sha256"
        ]
    graph["role_semantic_parity"] = copy.deepcopy(semantic_parity)
    binding = {field: graph[field] for field in FIVE_ROLE_BINDING_FIELDS}
    rendered: dict[str, dict[str, Any]] = {}
    for role, (artifact, schema_version, _) in FIVE_ROLE_SPECS.items():
        payload = prepared[role]
        prior_binding = payload.get("governance_binding")
        if prior_binding not in (None, binding):
            raise ValueError(f"five-role payload has a mixed graph binding: {role}")
        payload["governance_binding"] = copy.deepcopy(binding)
        for field, value in binding.items():
            if payload.get(field) not in (None, value):
                raise ValueError(f"five-role payload has mixed {field}: {role}")
            payload[field] = value
        projection = graph["role_projections"][role]
        prior_projection = payload.get("normalized_graph_projection")
        if prior_projection not in (None, projection):
            raise ValueError(f"five-role payload has a mixed semantic projection: {role}")
        prior_projection_hash = payload.get("normalized_graph_projection_sha256")
        if prior_projection_hash not in (None, projection["projection_sha256"]):
            raise ValueError(f"five-role payload has a mixed projection digest: {role}")
        payload["normalized_graph_projection"] = copy.deepcopy(projection)
        payload["normalized_graph_projection_sha256"] = projection[
            "projection_sha256"
        ]
        payload["normalized_graph_semantic_parity"] = copy.deepcopy(
            semantic_parity[role]
        )
        if role == "canonical":
            preimage = graph["normalized_graph_preimage"]
            payload["summary"] = copy.deepcopy(preimage["summary"])
            for graph_field, canonical_field in {
                "source_identity_to_lineage_map": "source_identity_to_lineage_map",
                "effective_lineages": "effective_lineages",
                "immutable_sale_lots": "immutable_sale_lots",
                "buy_sources": "buy_sources",
                "qualifying_fill_allocations": "qualifying_fill_allocations",
                "active_recovery_sources": "active_recovery_sources",
                "independent_target_build_sources": "independent_target_build_sources",
                "active_recovery_allocations": "active_recovery_allocations",
                "current_terminal_closures": "terminal_closures",
                "terminal_withdrawal_events": "terminal_withdrawal_events",
                "historical_terminal_closures": "historical_terminal_closures",
                "immutable_terminal_withdrawal_history": (
                    "immutable_terminal_withdrawal_history"
                ),
            }.items():
                if graph_field in preimage:
                    payload[canonical_field] = copy.deepcopy(preimage[graph_field])
            prior_graph = payload.get("normalized_governance_graph")
            if prior_graph not in (None, graph):
                raise ValueError("canonical has a different normalized governance graph")
            payload["normalized_governance_graph"] = copy.deepcopy(graph)
        _run_five_role_validator(role, payload, validators)
        rendered[role] = payload
    return rendered


def _five_role_release_id(
    role_raw_sha256: dict[str, str],
    source_bindings: list[dict[str, Any]],
    publication_evidence_sha256: str,
) -> str:
    source_raw_sha256 = {
        f"{row['role']}:{row['path']}": row["raw_sha256"]
        for row in source_bindings
    }
    return _canonical_json_sha256(
        {
            "schema_version": 2,
            "role_raw_sha256": dict(sorted(role_raw_sha256.items())),
            "source_raw_sha256": dict(sorted(source_raw_sha256.items())),
            "publication_evidence_sha256": publication_evidence_sha256,
        }
    )


def _five_role_current_release_id(publication_root: Path) -> str | None:
    pointer = publication_root / "current"
    try:
        stat_result = pointer.lstat()
    except FileNotFoundError:
        return None
    if not pointer.is_symlink():
        raise ValueError("five-role current pointer is not a symlink")
    target_text = os.readlink(pointer)
    target = Path(target_text)
    if (
        target.is_absolute()
        or target.parts != ("releases", target.name)
        or not _publication_sha256(target.name)
        or target.name.lower() != target.name
    ):
        raise ValueError("five-role current pointer target is invalid")
    del stat_result
    return target.name


def _five_role_receipt_roles(
    rendered: dict[str, dict[str, Any]],
    role_filenames: dict[str, str],
    role_raw_sha256: dict[str, str],
) -> dict[str, dict[str, Any]]:
    roles: dict[str, dict[str, Any]] = {}
    for role, (artifact, schema_version, _) in FIVE_ROLE_SPECS.items():
        roles[role] = {
            "filename": role_filenames[role],
            "artifact": artifact,
            "schema_version": schema_version,
            "raw_sha256": role_raw_sha256[role],
            "payload_sha256": _canonical_json_sha256(rendered[role]),
            "semantic_projection_sha256": rendered[role][
                "normalized_graph_projection_sha256"
            ],
        }
    return roles


def _validate_five_role_names(role_filenames: dict[str, str] | None) -> dict[str, str]:
    names = {
        role: (
            str(role_filenames[role])
            if role_filenames is not None and role in role_filenames
            else default_name
        )
        for role, (_, _, default_name) in FIVE_ROLE_SPECS.items()
    }
    if set(names) != set(FIVE_ROLE_SPECS) or len(set(names.values())) != len(names):
        raise ValueError("five-role filenames are missing or duplicated")
    if any(Path(name).name != name or name in {"", "publication.json"} for name in names.values()):
        raise ValueError("five-role filenames must be distinct plain file names")
    return names


def _five_role_receipt(
    normalized_graph: dict[str, Any],
    rendered: dict[str, dict[str, Any]],
    role_filenames: dict[str, str],
    role_raw_sha256: dict[str, str],
    publication_evidence: dict[str, Any],
) -> dict[str, Any]:
    evidence_sha256 = _canonical_json_sha256(publication_evidence)
    release_id = _five_role_release_id(
        role_raw_sha256,
        normalized_graph["source_bindings"],
        evidence_sha256,
    )
    return {
        "artifact": FIVE_ROLE_PUBLICATION_ARTIFACT,
        "schema_version": 2,
        "release_id": release_id,
        **{field: normalized_graph[field] for field in FIVE_ROLE_BINDING_FIELDS},
        "evaluated_at": normalized_graph["evaluated_at"],
        "structural_status": "PASSED",
        "completion_blocker_codes": copy.deepcopy(
            normalized_graph.get("completion_blocker_codes", [])
        ),
        "roles": _five_role_receipt_roles(
            rendered, role_filenames, role_raw_sha256
        ),
        "source_bindings": copy.deepcopy(normalized_graph["source_bindings"]),
        "source_binding_sha256": _canonical_json_sha256(
            normalized_graph["source_bindings"]
        ),
        "native_mcp_account_bindings": copy.deepcopy(
            normalized_graph["native_mcp_account_bindings"]
        ),
        "role_semantic_parity": copy.deepcopy(
            normalized_graph["role_semantic_parity"]
        ),
        "current_parity": copy.deepcopy(normalized_graph["current_parity"]),
        "publication_evidence": copy.deepcopy(publication_evidence),
        "publication_evidence_sha256": evidence_sha256,
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
            "tracked_repository_mutation": False,
        },
    }


def _read_five_role_release_directory(
    release_dir: Path,
    release_id: str,
    *,
    validators: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not _publication_sha256(release_id) or release_id.lower() != release_id:
        raise ValueError("five-role release ID is not canonical")
    if release_dir.is_symlink() or not release_dir.is_dir():
        raise ValueError("five-role release directory is invalid")
    receipt_path = release_dir / "publication.json"
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise ValueError("five-role publication receipt is missing or linked")
    receipt, receipt_raw_sha256 = _load_json_bytes_once(receipt_path)
    authority = receipt.get("authority")
    if (
        receipt.get("artifact") != FIVE_ROLE_PUBLICATION_ARTIFACT
        or receipt.get("schema_version") != 2
        or receipt.get("release_id") != release_id
        or receipt.get("structural_status") != "PASSED"
        or not isinstance(receipt.get("completion_blocker_codes"), list)
        or not isinstance(receipt.get("roles"), dict)
        or set(receipt["roles"]) != set(FIVE_ROLE_SPECS)
        or not isinstance(receipt.get("source_bindings"), list)
        or not isinstance(receipt.get("native_mcp_account_bindings"), list)
        or not isinstance(receipt.get("role_semantic_parity"), dict)
        or set(receipt["role_semantic_parity"]) != set(FIVE_ROLE_SPECS)
        or not isinstance(receipt.get("current_parity"), dict)
        or not isinstance(receipt.get("publication_evidence"), dict)
        or not isinstance(authority, dict)
        or set(authority)
        != {
            "trade_authority",
            "broker_mutation",
            "paper_mutation",
            "tracked_repository_mutation",
        }
        or any(value is not False for value in authority.values())
    ):
        raise ValueError("five-role publication receipt envelope is invalid")
    for field in FIVE_ROLE_BINDING_FIELDS:
        value = receipt.get(field)
        if not value or (field.endswith("sha256") and not _publication_sha256(value)):
            raise ValueError(f"five-role receipt is missing {field}")
    _posted_delta_aware_timestamp(receipt.get("evaluated_at"), "receipt evaluated_at")
    if (
        receipt.get("source_binding_sha256")
        != _canonical_json_sha256(receipt["source_bindings"])
        or receipt.get("pinned_input_set_sha256")
        != receipt.get("source_binding_sha256")
        or receipt.get("native_mcp_account_bindings_sha256")
        != _canonical_json_sha256(receipt["native_mcp_account_bindings"])
        or receipt.get("publication_evidence_sha256")
        != _canonical_json_sha256(receipt["publication_evidence"])
    ):
        raise ValueError("five-role receipt source/evidence hashes are invalid")
    filenames: dict[str, str] = {}
    for role, (artifact, schema_version, _) in FIVE_ROLE_SPECS.items():
        row = receipt["roles"].get(role)
        if not isinstance(row, dict):
            raise ValueError(f"five-role receipt role is invalid: {role}")
        filename = str(row.get("filename") or "")
        if (
            Path(filename).name != filename
            or filename in {"", "publication.json"}
            or row.get("artifact") != artifact
            or row.get("schema_version") != schema_version
            or not _publication_sha256(row.get("raw_sha256"))
            or not _publication_sha256(row.get("payload_sha256"))
            or not _publication_sha256(row.get("semantic_projection_sha256"))
        ):
            raise ValueError(f"five-role receipt identity is invalid: {role}")
        filenames[role] = filename
    if len(set(filenames.values())) != len(filenames):
        raise ValueError("five-role receipt filenames are duplicated")
    observed_names = {entry.name for entry in os.scandir(release_dir)}
    expected_names = {"publication.json", *filenames.values()}
    if observed_names != expected_names:
        raise ValueError("five-role release contains missing or extra files")
    binding = {field: receipt[field] for field in FIVE_ROLE_BINDING_FIELDS}
    roles: dict[str, dict[str, Any]] = {}
    role_raw_sha256: dict[str, str] = {}
    for role, filename in filenames.items():
        role_path = release_dir / filename
        if role_path.is_symlink() or not role_path.is_file():
            raise ValueError(f"five-role publication file is linked or missing: {role}")
        payload, raw_sha256 = _load_json_bytes_once(role_path)
        row = receipt["roles"][role]
        if (
            raw_sha256 != row["raw_sha256"]
            or _canonical_json_sha256(payload) != row["payload_sha256"]
            or payload.get("artifact") != row["artifact"]
            or payload.get("schema_version") != row["schema_version"]
            or payload.get("governance_binding") != binding
            or any(payload.get(field) != value for field, value in binding.items())
        ):
            raise ValueError(f"five-role publication payload is invalid: {role}")
        _run_five_role_validator(role, payload, validators)
        roles[role] = payload
        role_raw_sha256[role] = raw_sha256
    normalized_graph = roles["canonical"].get("normalized_governance_graph")
    _validate_five_role_normalized_graph(normalized_graph)
    expected_role_parity: dict[str, dict[str, Any]] = {}
    for role, payload in roles.items():
        projection = normalized_graph["role_projections"][role]
        if (
            payload.get("normalized_graph_projection") != projection
            or payload.get("normalized_graph_projection_sha256")
            != projection["projection_sha256"]
            or receipt["roles"][role]["semantic_projection_sha256"]
            != projection["projection_sha256"]
        ):
            raise ValueError(
                f"five-role publication semantic projection is invalid: {role}"
            )
        if role in {"remediation", "dynamic", "mirror"}:
            role_parity = _five_role_validate_role_rows(
                role, normalized_graph["normalized_graph_preimage"], payload
            )
        elif role == "path":
            role_parity, path_blockers = _five_role_validate_path_payload(
                normalized_graph["normalized_graph_preimage"], payload
            )
            expected_blockers = sorted(
                set(
                    _five_role_blocker_codes(
                        normalized_graph["normalized_graph_preimage"]
                    )
                )
                | set(path_blockers)
            )
            if expected_blockers != sorted(
                normalized_graph.get("completion_blocker_codes", [])
            ):
                raise ValueError(
                    "five-role path blocker derivation differs from normalized graph"
                )
        else:
            role_parity = {
                "status": "PASSED",
                "referenced_sale_lot_count": len(
                    normalized_graph["normalized_graph_preimage"].get(
                        "immutable_sale_lots", []
                    )
                    or []
                ),
                "complete_sale_lot_parity": True,
            }
        role_parity["semantic_projection_sha256"] = projection[
            "projection_sha256"
        ]
        expected_role_parity[role] = role_parity
        if payload.get("normalized_graph_semantic_parity") != role_parity:
            raise ValueError(
                f"five-role publication semantic parity is invalid: {role}"
            )
    if (
        any(normalized_graph.get(field) != value for field, value in binding.items())
        or normalized_graph.get("source_bindings") != receipt["source_bindings"]
        or normalized_graph.get("native_mcp_account_bindings")
        != receipt["native_mcp_account_bindings"]
        or normalized_graph.get("evaluated_at") != receipt.get("evaluated_at")
        or normalized_graph.get("role_semantic_parity") != expected_role_parity
        or receipt.get("role_semantic_parity") != expected_role_parity
        or normalized_graph.get("current_parity") != receipt["current_parity"]
        or sorted(normalized_graph.get("completion_blocker_codes", []))
        != sorted(receipt["completion_blocker_codes"])
    ):
        raise ValueError("five-role normalized graph/receipt binding is invalid")
    expected_release_id = _five_role_release_id(
        role_raw_sha256,
        receipt["source_bindings"],
        receipt["publication_evidence_sha256"],
    )
    if expected_release_id != release_id:
        raise ValueError("five-role release identity is invalid")
    return {
        "release_id": release_id,
        "release_dir": str(release_dir),
        "receipt_path": str(receipt_path),
        "receipt_raw_sha256": receipt_raw_sha256,
        "receipt": receipt,
        "roles": roles,
        "normalized_graph": normalized_graph,
        **roles,
    }


def read_pinned_five_role_governance_release(
    publication_root: Path,
    *,
    expected_release_id: str | None = None,
    validators: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve current once and validate one immutable five-role release."""

    release_id = _five_role_current_release_id(publication_root)
    if release_id is None:
        raise ValueError("five-role publication has no current release")
    if expected_release_id is not None and release_id != expected_release_id:
        raise ValueError(
            f"five-role current release mismatch: expected {expected_release_id}, "
            f"observed {release_id}"
        )
    releases = publication_root / "releases"
    if releases.is_symlink() or not releases.is_dir():
        raise ValueError("five-role releases directory is invalid")
    release_dir = releases / release_id
    return _read_five_role_release_directory(
        release_dir, release_id, validators=validators
    )


def _publish_five_role_governance_release_locked(
    publication_root: Path,
    normalized_graph: dict[str, Any],
    rendered: dict[str, dict[str, Any]],
    *,
    expected_current_release_id: str | None,
    role_filenames: dict[str, str],
    publication_evidence: dict[str, Any],
    validators: dict[str, Any] | None,
) -> dict[str, Any]:
    source_bindings = normalized_graph["source_bindings"]
    _recheck_five_role_source_bindings(source_bindings)
    observed = _five_role_current_release_id(publication_root)
    if observed != expected_current_release_id:
        raise RuntimeError(
            "five-role publication CAS conflict: "
            f"expected {expected_current_release_id}, observed {observed}"
        )
    releases = publication_root / "releases"
    releases.mkdir(exist_ok=True)
    if releases.is_symlink() or not releases.is_dir():
        raise ValueError("five-role releases directory is invalid")
    role_raw_sha256 = {
        role: hashlib.sha256(
            json.dumps(payload, indent=2, ensure_ascii=True).encode("utf-8") + b"\n"
        ).hexdigest()
        for role, payload in rendered.items()
    }
    receipt = _five_role_receipt(
        normalized_graph,
        rendered,
        role_filenames,
        role_raw_sha256,
        publication_evidence,
    )
    release_id = str(receipt["release_id"])
    release_dir = releases / release_id
    staging = Path(tempfile.mkdtemp(prefix=".staging-five-role-", dir=publication_root))
    try:
        for role in FIVE_ROLE_SPECS:
            observed_sha = _write_verified_json(
                staging / role_filenames[role], rendered[role]
            )
            if observed_sha != role_raw_sha256[role]:
                raise ValueError(f"five-role staged raw hash changed: {role}")
        _write_verified_json(staging / "publication.json", receipt)
        _fsync_directory(staging)
        staged_readback = _read_five_role_release_directory(
            staging, release_id, validators=validators
        )
        _validate_staged_five_role_publication(staged_readback, release_id)
        if release_dir.exists():
            existing_readback = _read_five_role_release_directory(
                release_dir, release_id, validators=validators
            )
            _validate_staged_five_role_publication(existing_readback, release_id)
            shutil.rmtree(staging)
        else:
            os.replace(staging, release_dir)
            _fsync_directory(releases)
        _recheck_five_role_source_bindings(source_bindings)
        observed_before_swap = _five_role_current_release_id(publication_root)
        if observed_before_swap != expected_current_release_id:
            raise RuntimeError(
                "five-role publication CAS changed before swap: "
                f"expected {expected_current_release_id}, observed {observed_before_swap}"
            )
        temporary_pointer = publication_root / f".current-{uuid.uuid4().hex}"
        os.symlink(str(Path("releases") / release_id), temporary_pointer)
        pointer_replaced = False
        try:
            os.replace(temporary_pointer, publication_root / "current")
            pointer_replaced = True
            try:
                _fsync_directory(publication_root)
            except Exception as fsync_error:
                try:
                    readback = read_pinned_five_role_governance_release(
                        publication_root,
                        expected_release_id=release_id,
                        validators=validators,
                    )
                except Exception as readback_error:
                    raise RuntimeError(
                        "five-role pointer fsync failed; publication outcome is UNRESOLVED"
                    ) from readback_error
                raise RuntimeError(
                    "five-role pointer fsync failed; readback is COMMITTED but "
                    "durability remains UNKNOWN"
                ) from fsync_error
        finally:
            temporary_pointer.unlink(missing_ok=True)
        if not pointer_replaced:
            raise RuntimeError("five-role publication pointer was not replaced")
        readback = read_pinned_five_role_governance_release(
            publication_root,
            expected_release_id=release_id,
            validators=validators,
        )
        return {
            "release_id": release_id,
            "expected_current_release_id": expected_current_release_id,
            "previous_release_id": observed,
            "release_dir": str(release_dir),
            "current": str(publication_root / "current"),
            "receipt_path": str(publication_root / "current" / "publication.json"),
            "roles": {
                role: str(publication_root / "current" / role_filenames[role])
                for role in FIVE_ROLE_SPECS
            },
            "file_sha256": {
                role_filenames[role]: role_raw_sha256[role]
                for role in FIVE_ROLE_SPECS
            },
            "receipt_raw_sha256": readback["receipt_raw_sha256"],
            "evaluated_at": normalized_graph["evaluated_at"],
            "structural_status": "PASSED",
            "completion_blocker_codes": copy.deepcopy(
                normalized_graph.get("completion_blocker_codes", [])
            ),
            "native_mcp_account_bindings_sha256": normalized_graph[
                "native_mcp_account_bindings_sha256"
            ],
            "role_projection_set_sha256": normalized_graph[
                "role_projection_set_sha256"
            ],
            "role_semantic_parity": copy.deepcopy(
                normalized_graph["role_semantic_parity"]
            ),
            "source_hashes_rechecked_before_swap": True,
            "cas_status": "COMMITTED",
            "readback_validated": True,
            "readback_status": "COMMITTED",
        }
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def publish_five_role_governance_release(
    publication_root: Path,
    normalized_graph: dict[str, Any],
    role_payloads: dict[str, dict[str, Any]],
    *,
    expected_current_release_id: str,
    source_bindings: list[dict[str, Any]] | None = None,
    publication_evidence: dict[str, Any] | None = None,
    role_filenames: dict[str, str] | None = None,
    validators: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate, stage, CAS-publish, and read back all five roles atomically."""

    graph = _validate_five_role_normalized_graph(normalized_graph)
    graph_evaluation_time = _posted_delta_aware_timestamp(
        graph.get("evaluated_at"), "five-role normalized graph evaluated_at"
    )
    current_native_account_bindings = _five_role_native_account_bindings(
        graph["source_bindings"], graph_evaluation_time
    )
    if current_native_account_bindings != graph["native_mcp_account_bindings"]:
        raise ValueError(
            "five-role native MCP account bindings changed or fail semantic validation"
        )
    if source_bindings is not None:
        pinned = _pin_five_role_source_bindings(source_bindings)
        if pinned != graph["source_bindings"]:
            raise ValueError("five-role current source bindings differ from graph")
    else:
        _recheck_five_role_source_bindings(graph["source_bindings"])
    rendered = render_five_role_governance_roles(
        graph, role_payloads, validators=validators
    )
    effective_graph = rendered["canonical"].get("normalized_governance_graph")
    graph = _validate_five_role_normalized_graph(effective_graph)
    names = _validate_five_role_names(role_filenames)
    evidence = publication_evidence or {}
    if not isinstance(evidence, dict):
        raise ValueError("five-role publication_evidence must be an object")
    expected = (
        None
        if expected_current_release_id in {"", "ABSENT"}
        else expected_current_release_id
    )
    if expected is not None and (
        not _publication_sha256(expected) or expected.lower() != expected
    ):
        raise ValueError("expected current release ID is invalid")
    publication_root.mkdir(parents=True, exist_ok=True)
    lock_path = publication_root / ".writer.lock"
    with lock_path.open("a+b") as lock_handle:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("five-role publication writer lock is held") from exc
        return _publish_five_role_governance_release_locked(
            publication_root,
            graph,
            rendered,
            expected_current_release_id=expected,
            role_filenames=names,
            publication_evidence=evidence,
            validators=validators,
        )


def _verify_existing_release(
    release_dir: Path,
    canonical_name: str,
    mirror_name: str,
    expected: dict[str, str],
) -> None:
    receipt, _ = _load_json_bytes_once(release_dir / "publication.json")
    if receipt.get("file_sha256") != expected:
        raise ValueError("existing publication release conflicts with content")
    for name, digest in expected.items():
        _, observed = _load_json_bytes_once(release_dir / name)
        if observed != digest:
            raise ValueError(f"existing publication release is corrupt: {name}")
    if set(expected) != {canonical_name, mirror_name}:
        raise ValueError("publication release file set mismatch")


def _governance_release_id(
    canonical_sha256: str,
    mirror_sha256: str,
    publication_evidence: dict[str, Any],
) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "schema_version": 1,
                "canonical": canonical_sha256,
                "mirror": mirror_sha256,
                "publication_evidence_sha256": _posted_delta_json_sha256(
                    publication_evidence
                ),
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def _publication_sha256(value: Any) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _validate_publication_manifest_schema_two(
    manifest: Any,
) -> list[dict[str, Any]]:
    """Validate the immutable schema-two manifest before release reconstruction."""

    expected_authority = {
        "trade_authority": False,
        "broker_mutation": False,
        "paper_mutation": False,
        "tracked_repository_mutation": False,
    }
    if (
        not isinstance(manifest, dict)
        or manifest.get("artifact") != POSTED_SALE_DELTA_ARTIFACT
        or manifest.get("schema_version") != 2
        or manifest.get("authority") != expected_authority
        or manifest.get("trust_boundary") != POSTED_SALE_TRUST_BOUNDARY
        or not str(manifest.get("capture_runtime_id") or "")
        or manifest.get("freshness_max_seconds")
        not in (None, int(POSTED_SALE_RECEIPT_MAX_AGE.total_seconds()))
    ):
        raise ValueError("publication manifest schema-two envelope is invalid")
    generated_at = _posted_delta_aware_timestamp(
        manifest.get("generated_at"), "publication manifest generated_at"
    )
    observed_at = _posted_delta_aware_timestamp(
        manifest.get("observed_at"), "publication manifest observed_at"
    )
    if generated_at > observed_at:
        raise ValueError("publication manifest chronology is invalid")
    posted_rows = manifest.get("posted_sale_rows")
    transitions = manifest.get("active_to_fill_transitions")
    receipts = manifest.get("source_receipts")
    hashes = manifest.get("source_hashes")
    if (
        not isinstance(posted_rows, list)
        or not isinstance(transitions, list)
        or not isinstance(receipts, list)
        or not isinstance(hashes, dict)
        or bool(receipts) != bool(posted_rows or transitions)
    ):
        raise ValueError("publication manifest arrays are invalid")
    required_hashes = {
        "base_sale_transaction_id_set_sha256",
        "base_recovery_content_sha256",
        "posted_sale_rows_sha256",
        "active_to_fill_transitions_sha256",
        "source_receipts_sha256",
        "manifest_content_sha256",
    }
    if (
        not required_hashes.issubset(hashes)
        or any(not _publication_sha256(hashes.get(field)) for field in required_hashes)
        or hashes.get("posted_sale_rows_sha256")
        != _posted_delta_json_sha256(posted_rows)
        or hashes.get("active_to_fill_transitions_sha256")
        != _posted_delta_json_sha256(transitions)
        or hashes.get("source_receipts_sha256")
        != _posted_delta_json_sha256(receipts)
        or hashes.get("manifest_content_sha256")
        != _posted_delta_json_sha256(_posted_delta_manifest_content(manifest))
    ):
        raise ValueError("publication manifest internal hashes are invalid")
    receipt_ids: set[str] = set()
    for receipt in receipts:
        if not isinstance(receipt, dict):
            raise ValueError("publication manifest receipt is not an object")
        receipt_id = str(receipt.get("receipt_id") or "")
        role = str(receipt.get("role") or "")
        payload = receipt.get("payload")
        if (
            not receipt_id
            or receipt_id in receipt_ids
            or role not in POSTED_SALE_RECEIPT_ROLES
            or not isinstance(payload, dict)
            or not isinstance(receipt.get("source_row_identity"), dict)
            or not receipt.get("source_row_identity")
            or not _publication_sha256(receipt.get("source_file_sha256"))
            or not _publication_sha256(receipt.get("source_row_sha256"))
            or not _publication_sha256(receipt.get("sha256"))
            or receipt.get("sha256") != _posted_delta_json_sha256(payload)
        ):
            raise ValueError(
                f"publication manifest receipt envelope is invalid: {receipt_id}"
            )
        receipt_generated_at = _posted_delta_aware_timestamp(
            receipt.get("generated_at"),
            f"publication receipt {receipt_id} generated_at",
        )
        receipt_observed_at = _posted_delta_aware_timestamp(
            receipt.get("observed_at"),
            f"publication receipt {receipt_id} observed_at",
        )
        if receipt_generated_at > receipt_observed_at:
            raise ValueError(
                f"publication manifest receipt chronology is invalid: {receipt_id}"
            )
        receipt_ids.add(receipt_id)
    if _posted_delta_schema_two_referenced_receipt_ids(manifest) != receipt_ids:
        raise ValueError("publication manifest contains orphan source receipts")
    return receipts


def _validate_publication_evidence(evidence: Any) -> dict[str, Any]:
    if not isinstance(evidence, dict):
        raise ValueError("publication posted-sale evidence is invalid")
    if not evidence:
        return evidence
    manifest_sha256 = str(evidence.get("manifest_sha256") or "")
    try:
        manifest_bytes = base64.b64decode(
            str(evidence.get("manifest_bytes_base64") or ""), validate=True
        )
        manifest_copy = json.loads(manifest_bytes)
    except Exception as exc:
        raise ValueError("publication manifest reconstruction bytes are invalid") from exc
    artifacts = evidence.get("receipt_artifacts")
    if (
        not _publication_sha256(manifest_sha256)
        or hashlib.sha256(manifest_bytes).hexdigest() != manifest_sha256
        or not isinstance(artifacts, list)
    ):
        raise ValueError("publication posted-sale evidence is incomplete")
    manifest_receipts = _validate_publication_manifest_schema_two(manifest_copy)
    manifest_by_id: dict[str, dict[str, Any]] = {}
    for receipt in manifest_receipts:
        if not isinstance(receipt, dict):
            raise ValueError("publication manifest receipt is not an object")
        receipt_id = str(receipt.get("receipt_id") or "")
        if not receipt_id or receipt_id in manifest_by_id:
            raise ValueError("publication manifest receipt identity is duplicated")
        manifest_by_id[receipt_id] = receipt
    if bool(manifest_by_id) != bool(artifacts):
        raise ValueError("publication receipt evidence cardinality is invalid")
    seen: set[str] = set()
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise ValueError("publication receipt evidence row is invalid")
        receipt_id = str(artifact.get("receipt_id") or "")
        manifest_receipt = manifest_by_id.get(receipt_id)
        immutable = artifact.get("immutable_receipt")
        source_copy = artifact.get("source_artifact_copy")
        try:
            source_bytes = base64.b64decode(
                str(artifact.get("source_artifact_bytes_base64") or ""),
                validate=True,
            )
            reparsed_source = json.loads(source_bytes)
        except Exception as exc:
            raise ValueError(
                f"publication receipt reconstruction bytes are invalid: {receipt_id}"
            ) from exc
        if (
            not receipt_id
            or receipt_id in seen
            or manifest_receipt is None
            or artifact.get("manifest_receipt_sha256")
            != _posted_delta_json_sha256(manifest_receipt)
            or not str(artifact.get("source_path") or "")
            or artifact.get("source_path") != manifest_receipt.get("source_path")
            or not _publication_sha256(artifact.get("source_file_sha256"))
            or artifact.get("source_file_sha256")
            != manifest_receipt.get("source_file_sha256")
            or not _publication_sha256(artifact.get("source_row_sha256"))
            or artifact.get("source_row_sha256")
            != manifest_receipt.get("source_row_sha256")
            or not isinstance(immutable, dict)
            or immutable.get("receipt_id") != receipt_id
            or immutable
            != {
                "receipt_id": receipt_id,
                "role": manifest_receipt.get("role"),
                "source_artifact": manifest_receipt.get("source_artifact"),
                "generated_at": manifest_receipt.get("generated_at"),
                "observed_at": manifest_receipt.get("observed_at"),
                "payload": manifest_receipt.get("payload"),
            }
            or _posted_delta_json_sha256(immutable)
            != artifact.get("source_row_sha256")
            or _posted_delta_json_sha256(manifest_receipt.get("payload"))
            != manifest_receipt.get("sha256")
            or not isinstance(source_copy, dict)
            or reparsed_source != source_copy
            or source_copy.get("trust_boundary") != POSTED_SALE_TRUST_BOUNDARY
            or source_copy.get("snapshot_identity")
            != manifest_receipt.get("source_snapshot_identity")
            or hashlib.sha256(source_bytes).hexdigest()
            != artifact.get("source_file_sha256")
            or sum(
                row == immutable
                and all(
                    str(row.get(field) or "") == str(value)
                    for field, value in manifest_receipt[
                        "source_row_identity"
                    ].items()
                )
                for row in source_copy.get("rows", [])
                if isinstance(row, dict)
            )
            != 1
        ):
            raise ValueError(f"publication receipt evidence is invalid: {receipt_id}")
        expected_origin = POSTED_SALE_SOURCE_ORIGINS.get(
            str(manifest_receipt.get("role") or "")
        )
        origin = source_copy.get("snapshot_identity")
        authority = source_copy.get("authority")
        if (
            expected_origin is None
            or source_copy.get("artifact") != expected_origin[0]
            or source_copy.get("schema_version") != 1
            or not isinstance(authority, dict)
            or any(
                authority.get(field) is not False
                for field in ("trade_authority", "broker_mutation", "paper_mutation")
            )
            or not isinstance(origin, dict)
            or origin.get("provider") != expected_origin[1]
            or origin.get("mcp_tool") != expected_origin[2]
            or origin.get("broker") != "AVANZA"
            or origin.get("capture_authority") != "AUTHENTICATED_READ_ONLY"
            or origin.get("capture_freshness_contract") != "CURRENT_RUNTIME"
            or not str(origin.get("snapshot_id") or "")
            or not str(origin.get("runtime_instance_id") or "")
            or not str(origin.get("capture_id") or "")
            or str(origin.get("tenant_session_id") or "")
            != str(manifest_receipt.get("payload", {}).get("tenant_session_id") or "")
            or str(origin.get("account_id") or "")
            != str(manifest_receipt.get("payload", {}).get("account_id") or "")
            or origin.get("observed_at") != manifest_receipt.get("observed_at")
            or (
                manifest_receipt.get("role")
                in {"NATIVE_ACTIVE_PARENT_BEFORE", "NATIVE_ACTIVE_PARENT_AFTER"}
                and origin.get("runtime_instance_id")
                != manifest_copy.get("capture_runtime_id")
            )
        ):
            raise ValueError(f"publication receipt origin is invalid: {receipt_id}")
        seen.add(receipt_id)
    if set(manifest_by_id) != seen:
        raise ValueError("publication evidence cannot reconstruct every manifest receipt")
    return evidence


def _publish_versioned_governance_release_locked(
    publication_root: Path,
    canonical_name: str,
    mirror_name: str,
    canonical: dict[str, Any],
    mirror: dict[str, Any],
    publication_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Publish an immutable pair, then atomically switch one reader pointer."""

    if Path(canonical_name).name != canonical_name or Path(mirror_name).name != mirror_name:
        raise ValueError("publication output names must be plain file names")
    if canonical_name == mirror_name:
        raise ValueError("publication output names must be distinct")
    publication_root.mkdir(parents=True, exist_ok=True)
    releases = publication_root / "releases"
    releases.mkdir(exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=".staging-", dir=publication_root)
    )
    try:
        canonical_sha = _write_verified_json(staging / canonical_name, canonical)
        mirror_sha = _write_verified_json(staging / mirror_name, mirror)
        file_sha256 = {
            canonical_name: canonical_sha,
            mirror_name: mirror_sha,
        }
        evidence = _validate_publication_evidence(publication_evidence or {})
        release_id = _governance_release_id(canonical_sha, mirror_sha, evidence)
        receipt = {
            "artifact": "FULL_GOVERNANCE_ATOMIC_PUBLICATION",
            "schema_version": 1,
            "release_id": release_id,
            "file_sha256": file_sha256,
            "files": {"canonical": canonical_name, "mirror": mirror_name},
            "posted_sale_evidence": copy.deepcopy(evidence),
            "broker_mutation": False,
            "trade_authority": False,
        }
        _write_verified_json(staging / "publication.json", receipt)
        _fsync_directory(staging)
        release_dir = releases / release_id
        if release_dir.exists():
            _verify_existing_release(
                release_dir, canonical_name, mirror_name, file_sha256
            )
            shutil.rmtree(staging)
        else:
            os.replace(staging, release_dir)
            _fsync_directory(releases)
        temporary_pointer = publication_root / f".current-{uuid.uuid4().hex}"
        os.symlink(str(Path("releases") / release_id), temporary_pointer)
        try:
            os.replace(temporary_pointer, publication_root / "current")
            _fsync_directory(publication_root)
        finally:
            temporary_pointer.unlink(missing_ok=True)
        return {
            "release_id": release_id,
            "release_dir": str(release_dir),
            "current": str(publication_root / "current"),
            "canonical_path": str(publication_root / "current" / canonical_name),
            "mirror_path": str(publication_root / "current" / mirror_name),
            "file_sha256": file_sha256,
        }
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise


def _current_publication_release_id(publication_root: Path) -> str | None:
    pointer = publication_root / "current"
    if not pointer.is_symlink():
        if pointer.exists():
            raise ValueError("publication current pointer is not a symlink")
        return None
    target = Path(os.readlink(pointer))
    if target.parent != Path("releases") or not target.name:
        raise ValueError("publication current pointer target is invalid")
    return target.name


def _publish_versioned_governance_release(
    publication_root: Path,
    canonical_name: str,
    mirror_name: str,
    canonical: dict[str, Any],
    mirror: dict[str, Any],
    *,
    expected_current_release_id: str,
    publication_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize writers and compare-and-swap the immutable release pointer."""

    publication_root.mkdir(parents=True, exist_ok=True)
    lock_path = publication_root / ".writer.lock"
    with lock_path.open("a+b") as lock_handle:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("publication writer lock is held") from exc
        observed = _current_publication_release_id(publication_root)
        expected = (
            None if expected_current_release_id == "ABSENT" else expected_current_release_id
        )
        if observed != expected:
            raise RuntimeError(
                f"publication CAS conflict: expected {expected}, observed {observed}"
            )
        result = _publish_versioned_governance_release_locked(
            publication_root,
            canonical_name,
            mirror_name,
            canonical,
            mirror,
            publication_evidence,
        )
        result["previous_release_id"] = observed
        return result


def read_pinned_governance_release(publication_root: Path) -> dict[str, Any]:
    """Resolve current once, then verify and read both files from that release."""

    release_id = _current_publication_release_id(publication_root)
    if release_id is None:
        raise ValueError("publication has no current release")
    release_dir = publication_root / "releases" / release_id
    receipt, _ = _load_json_bytes_once(release_dir / "publication.json")
    if (
        receipt.get("artifact") != "FULL_GOVERNANCE_ATOMIC_PUBLICATION"
        or receipt.get("release_id") != release_id
        or not isinstance(receipt.get("files"), dict)
        or not isinstance(receipt.get("file_sha256"), dict)
    ):
        raise ValueError("publication receipt is invalid")
    loaded: dict[str, dict[str, Any]] = {}
    for role in ("canonical", "mirror"):
        name = str(receipt["files"].get(role) or "")
        if Path(name).name != name:
            raise ValueError("publication receipt file name is invalid")
        payload, digest = _load_json_bytes_once(release_dir / name)
        if digest != receipt["file_sha256"].get(name):
            raise ValueError(f"publication file hash mismatch: {role}")
        loaded[role] = payload
    evidence = _validate_publication_evidence(receipt.get("posted_sale_evidence"))
    expected_release_id = _governance_release_id(
        str(receipt["file_sha256"][receipt["files"]["canonical"]]),
        str(receipt["file_sha256"][receipt["files"]["mirror"]]),
        evidence,
    )
    if expected_release_id != release_id:
        raise ValueError("publication release identity does not bind receipt evidence")
    return {
        "release_id": release_id,
        "release_dir": str(release_dir),
        "receipt": receipt,
        **loaded,
    }


def _validate_full_governance_pair(
    canonical: dict[str, Any],
    mirror: dict[str, Any],
    raw_boundary: dict[str, Any],
    official_close: dict[str, Any],
) -> None:
    try:
        from scripts.verify_buyback_ladder_artifact import (
            validate_full_dynamic_governance_mirror,
            validate_full_history_canonical,
        )
    except ModuleNotFoundError:
        from verify_buyback_ladder_artifact import (  # type: ignore[no-redef]
            validate_full_dynamic_governance_mirror,
            validate_full_history_canonical,
        )

    errors = validate_full_history_canonical(canonical, raw_boundary)
    errors.extend(
        validate_full_dynamic_governance_mirror(mirror, canonical, official_close)
    )
    if errors:
        raise ValueError(
            "full-governance output validation failed: " + "; ".join(errors)
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--path-evidence", type=Path)
    parser.add_argument("--path-output", type=Path)
    parser.add_argument("--terminal-decisions", type=Path)
    parser.add_argument("--remediation-input", type=Path)
    parser.add_argument("--remediation-output", type=Path)
    parser.add_argument("--build-five-role-governance", action="store_true")
    parser.add_argument("--normalized-graph", type=Path)
    parser.add_argument("--five-role-canonical-input", type=Path)
    parser.add_argument("--five-role-remediation-input", type=Path)
    parser.add_argument("--five-role-dynamic-input", type=Path)
    parser.add_argument("--five-role-path-input", type=Path)
    parser.add_argument("--five-role-mirror-input", type=Path)
    parser.add_argument("--source-binding-manifest", type=Path)
    parser.add_argument("--publication-evidence", type=Path)
    parser.add_argument("--evaluated-at")
    parser.add_argument("--build-full-governance", action="store_true")
    parser.add_argument("--full-history-base", type=Path)
    parser.add_argument("--posted-sales", type=Path)
    parser.add_argument("--posted-sale-delta-manifest", type=Path)
    parser.add_argument("--publication-root", type=Path)
    parser.add_argument("--expected-current-release-id")
    parser.add_argument("--raw-boundary", type=Path)
    parser.add_argument("--corporate-action-resolution", type=Path)
    parser.add_argument("--readiness", type=Path)
    parser.add_argument("--full-history-output", type=Path)
    parser.add_argument("--dynamic-projection", type=Path)
    parser.add_argument("--official-close", type=Path)
    parser.add_argument("--eth-plan", type=Path)
    parser.add_argument("--full-dynamic-output", type=Path)
    parser.add_argument("--generated-at")
    args = parser.parse_args()

    trusted_evaluation_time = datetime.now(STOCKHOLM).isoformat(timespec="seconds")
    generated_at = args.generated_at or trusted_evaluation_time
    if args.build_five_role_governance:
        required = {
            "--normalized-graph": args.normalized_graph,
            "--five-role-canonical-input": args.five_role_canonical_input,
            "--five-role-remediation-input": args.five_role_remediation_input,
            "--five-role-dynamic-input": args.five_role_dynamic_input,
            "--five-role-path-input": args.five_role_path_input,
            "--five-role-mirror-input": args.five_role_mirror_input,
            "--source-binding-manifest": args.source_binding_manifest,
            "--publication-root": args.publication_root,
            "--expected-current-release-id": args.expected_current_release_id,
            "--evaluated-at": args.evaluated_at,
        }
        missing = [name for name, value in required.items() if value is None]
        if missing:
            parser.error(
                "--build-five-role-governance requires " + ", ".join(missing)
            )
        assert args.normalized_graph is not None
        assert args.five_role_canonical_input is not None
        assert args.five_role_remediation_input is not None
        assert args.five_role_dynamic_input is not None
        assert args.five_role_path_input is not None
        assert args.five_role_mirror_input is not None
        assert args.source_binding_manifest is not None
        assert args.publication_root is not None
        assert args.expected_current_release_id is not None
        assert args.evaluated_at is not None
        normalized_graph, normalized_graph_raw_sha256 = _load_json_bytes_once(
            args.normalized_graph
        )
        _validate_five_role_normalized_graph(normalized_graph)
        evaluated_at = _posted_delta_aware_timestamp(
            args.evaluated_at, "--evaluated-at"
        )
        graph_evaluated_at = _posted_delta_aware_timestamp(
            normalized_graph.get("evaluated_at"), "normalized graph evaluated_at"
        )
        if graph_evaluated_at != evaluated_at:
            raise ValueError(
                "normalized graph evaluated_at must exactly equal --evaluated-at"
            )
        role_paths = {
            "canonical": args.five_role_canonical_input,
            "remediation": args.five_role_remediation_input,
            "dynamic": args.five_role_dynamic_input,
            "path": args.five_role_path_input,
            "mirror": args.five_role_mirror_input,
        }
        role_payloads = {
            role: _load_json_bytes_once(path)[0]
            for role, path in role_paths.items()
        }
        source_manifest = _load_json(args.source_binding_manifest)
        source_bindings = source_manifest.get("source_bindings")
        if source_bindings is None:
            source_bindings = source_manifest.get("sources")
        if source_bindings is None and isinstance(
            source_manifest.get("source_binding_contract"), dict
        ):
            source_bindings = source_manifest["source_binding_contract"].get(
                "sources"
            )
        if not isinstance(source_bindings, list):
            raise ValueError("source binding manifest contains no source array")
        evidence = (
            _load_json(args.publication_evidence)
            if args.publication_evidence is not None
            else {}
        )
        evidence = copy.deepcopy(evidence)
        evidence["normalized_graph_input"] = {
            "path": _relative_source(args.normalized_graph),
            "raw_sha256": normalized_graph_raw_sha256,
            "payload_sha256": _canonical_json_sha256(normalized_graph),
        }
        publication = publish_five_role_governance_release(
            args.publication_root,
            normalized_graph,
            role_payloads,
            expected_current_release_id=args.expected_current_release_id,
            source_bindings=source_bindings,
            publication_evidence=evidence,
            role_filenames={role: path.name for role, path in role_paths.items()},
        )
        print(
            json.dumps(
                {
                    **publication,
                    "broker_mutation": False,
                    "paper_mutation": False,
                },
                indent=2,
            )
        )
        return 0
    if args.build_full_governance:
        required = {
            "--full-history-base": args.full_history_base,
            "--posted-sales": args.posted_sales,
            "--raw-boundary": args.raw_boundary,
            "--corporate-action-resolution": args.corporate_action_resolution,
            "--readiness": args.readiness,
            "--remediation-input": args.remediation_input,
            "--full-history-output": args.full_history_output,
            "--dynamic-projection": args.dynamic_projection,
            "--official-close": args.official_close,
            "--eth-plan": args.eth_plan,
            "--full-dynamic-output": args.full_dynamic_output,
        }
        missing = [name for name, value in required.items() if value is None]
        if missing:
            parser.error("--build-full-governance requires " + ", ".join(missing))
        assert args.full_history_base is not None
        assert args.posted_sales is not None
        assert args.raw_boundary is not None
        assert args.corporate_action_resolution is not None
        assert args.readiness is not None
        assert args.remediation_input is not None
        assert args.full_history_output is not None
        assert args.dynamic_projection is not None
        assert args.official_close is not None
        assert args.eth_plan is not None
        assert args.full_dynamic_output is not None
        if args.posted_sale_delta_manifest is not None and (
            args.publication_root is None
            or args.expected_current_release_id is None
        ):
            parser.error(
                "--posted-sale-delta-manifest requires --publication-root and "
                "--expected-current-release-id for atomic CAS publication"
            )
        loaded: dict[str, dict[str, Any]] = {}
        loaded_sha256: dict[str, str] = {}
        input_paths = {
            "STRUCTURAL_CANONICAL_BASE": args.full_history_base,
            "POSTED_SALE_DELTA": args.posted_sales,
            "CURRENT_RAW_BOUNDARY": args.raw_boundary,
            "CURRENT_INNER_REMEDIATION": args.remediation_input,
            "CORPORATE_ACTION_RESOLUTION": args.corporate_action_resolution,
            "R390_READINESS": args.readiness,
            "FULL_DYNAMIC_PROJECTION_BASE": args.dynamic_projection,
            "LATEST_OFFICIAL_CLOSE_REACHABILITY": args.official_close,
            "ETH_COMPONENT_GOVERNANCE": args.eth_plan,
        }
        for role, path in input_paths.items():
            loaded[role], loaded_sha256[role] = _load_json_bytes_once(path)
        raw_boundary = loaded["CURRENT_RAW_BOUNDARY"]
        corporate_action_resolution = loaded["CORPORATE_ACTION_RESOLUTION"]
        official_close = loaded["LATEST_OFFICIAL_CLOSE_REACHABILITY"]
        canonical_source_paths = {
            "STRUCTURAL_CANONICAL_BASE": args.full_history_base,
            "POSTED_SALE_DELTA": args.posted_sales,
            "CURRENT_RAW_BOUNDARY": args.raw_boundary,
            "CURRENT_INNER_REMEDIATION": args.remediation_input,
            "CORPORATE_ACTION_RESOLUTION": args.corporate_action_resolution,
            "R390_READINESS": args.readiness,
        }
        posted_sale_delta_manifest = None
        posted_sale_delta_manifest_raw = None
        verified_receipt_source_artifacts = None
        if args.posted_sale_delta_manifest is not None:
            (
                posted_sale_delta_manifest,
                manifest_sha256,
                posted_sale_delta_manifest_raw,
            ) = _load_json_bytes_once_raw(
                args.posted_sale_delta_manifest
            )
            canonical_source_paths["POSTED_SALE_DELTA_MANIFEST"] = (
                args.posted_sale_delta_manifest
            )
            loaded_sha256["POSTED_SALE_DELTA_MANIFEST"] = manifest_sha256
            verified_receipt_source_artifacts = _load_receipt_source_artifacts(
                posted_sale_delta_manifest, args.posted_sale_delta_manifest
            )
        output_generated_at = (
            trusted_evaluation_time
            if posted_sale_delta_manifest is not None
            else generated_at
        )
        canonical = build_full_history_canonical(
            loaded["STRUCTURAL_CANONICAL_BASE"],
            loaded["POSTED_SALE_DELTA"],
            raw_boundary,
            loaded["CURRENT_INNER_REMEDIATION"],
            corporate_action_resolution,
            loaded["R390_READINESS"],
            generated_at=output_generated_at,
            source_paths=canonical_source_paths,
            source_sha256=loaded_sha256,
            posted_sale_delta_manifest=posted_sale_delta_manifest,
            verified_receipt_source_artifacts=verified_receipt_source_artifacts,
            evaluation_time=trusted_evaluation_time,
        )
        canonical_encoded = (
            json.dumps(canonical, indent=2, ensure_ascii=True).encode("utf-8") + b"\n"
        )
        canonical_file_sha256 = hashlib.sha256(canonical_encoded).hexdigest()
        canonical_source_reference = (
            args.publication_root / "current" / args.full_history_output.name
            if posted_sale_delta_manifest is not None
            and args.publication_root is not None
            else args.full_history_output
        )
        mirror_source_paths = {
            "AUTHORITATIVE_FULL_HISTORY_CANONICAL": canonical_source_reference,
            "FULL_DYNAMIC_PROJECTION_BASE": args.dynamic_projection,
            "LATEST_OFFICIAL_CLOSE_REACHABILITY": args.official_close,
            "ETH_COMPONENT_GOVERNANCE": args.eth_plan,
        }
        mirror_source_sha256 = {
            "AUTHORITATIVE_FULL_HISTORY_CANONICAL": canonical_file_sha256,
            "FULL_DYNAMIC_PROJECTION_BASE": loaded_sha256[
                "FULL_DYNAMIC_PROJECTION_BASE"
            ],
            "LATEST_OFFICIAL_CLOSE_REACHABILITY": loaded_sha256[
                "LATEST_OFFICIAL_CLOSE_REACHABILITY"
            ],
            "ETH_COMPONENT_GOVERNANCE": loaded_sha256[
                "ETH_COMPONENT_GOVERNANCE"
            ],
        }
        mirror = build_full_dynamic_governance_mirror(
            loaded["FULL_DYNAMIC_PROJECTION_BASE"],
            canonical,
            official_close,
            loaded["ETH_COMPONENT_GOVERNANCE"],
            generated_at=output_generated_at,
            source_paths=mirror_source_paths,
            source_sha256=mirror_source_sha256,
        )
        if posted_sale_delta_manifest is not None:
            for source in mirror.get("sources", []):
                if source.get("role") == "AUTHORITATIVE_FULL_HISTORY_CANONICAL":
                    source["path"] = args.full_history_output.name
                    source["publication_binding"] = "SAME_IMMUTABLE_RELEASE"
        mirror_encoded = (
            json.dumps(mirror, indent=2, ensure_ascii=True).encode("utf-8") + b"\n"
        )
        mirror_file_sha256 = hashlib.sha256(mirror_encoded).hexdigest()
        _validate_full_governance_pair(canonical, mirror, raw_boundary, official_close)
        publication = None
        if posted_sale_delta_manifest is not None:
            assert args.publication_root is not None
            manifest_receipt_by_id = {
                str(receipt.get("receipt_id") or ""): receipt
                for receipt in posted_sale_delta_manifest.get("source_receipts", [])
                if isinstance(receipt, dict)
            }
            publication_evidence = {
                "manifest_sha256": loaded_sha256["POSTED_SALE_DELTA_MANIFEST"],
                "manifest_bytes_base64": base64.b64encode(
                    posted_sale_delta_manifest_raw or b""
                ).decode("ascii"),
                "receipt_artifacts": [
                    {
                        "receipt_id": receipt_id,
                        "manifest_receipt_sha256": _posted_delta_json_sha256(
                            manifest_receipt_by_id[receipt_id]
                        ),
                        "source_path": binding["source_path"],
                        "source_file_sha256": binding["source_file_sha256"],
                        "source_row_sha256": binding["source_row_sha256"],
                        "immutable_receipt": copy.deepcopy(
                            binding["immutable_receipt"]
                        ),
                        "source_artifact_copy": copy.deepcopy(
                            binding["source_artifact_copy"]
                        ),
                        "source_artifact_bytes_base64": binding[
                            "source_artifact_bytes_base64"
                        ],
                    }
                    for receipt_id, binding in sorted(
                        (verified_receipt_source_artifacts or {}).items()
                    )
                ],
            }
            publication = _publish_versioned_governance_release(
                args.publication_root,
                args.full_history_output.name,
                args.full_dynamic_output.name,
                canonical,
                mirror,
                expected_current_release_id=args.expected_current_release_id,
                publication_evidence=publication_evidence,
            )
        else:
            canonical_staged, canonical_file_sha256 = _stage_verified_json(
                args.full_history_output, canonical
            )
            mirror_staged, mirror_file_sha256 = _stage_verified_json(
                args.full_dynamic_output, mirror
            )
            try:
                _publish_verified_json_pair(
                    args.full_history_output,
                    canonical_staged,
                    args.full_dynamic_output,
                    mirror_staged,
                )
            except Exception:
                canonical_staged.unlink(missing_ok=True)
                mirror_staged.unlink(missing_ok=True)
                raise
        print(
            json.dumps(
                {
                    "full_history_output": str(args.full_history_output),
                    "source_identities": canonical["raw_boundary"]["source_identity_count"],
                    "effective_lineages": canonical["raw_boundary"]["effective_lineage_count"],
                    "immutable_sale_lots": canonical["raw_boundary"]["immutable_sale_lot_count"],
                    "full_dynamic_output": str(args.full_dynamic_output),
                    "dynamic_rows": mirror["summary"]["dynamic_row_count"],
                    "official_close_rows": mirror["summary"]["official_close_row_count"],
                    "full_history_sha256": canonical_file_sha256,
                    "full_dynamic_sha256": mirror_file_sha256,
                    "publication": publication,
                    "broker_mutation": False,
                },
                indent=2,
            )
        )
        return 0

    if args.input is None or args.output is None:
        parser.error("--input and --output are required unless --build-full-governance is used")
    payload = _load_json(args.input)
    registry = _load_json(args.registry)
    path_payload = _load_json(args.path_evidence) if args.path_evidence else None
    terminal_payload = _load_json(args.terminal_decisions) if args.terminal_decisions else None
    if bool(args.remediation_input) != bool(args.remediation_output):
        parser.error("--remediation-input and --remediation-output must be provided together")
    if args.remediation_input and path_payload is None:
        parser.error("--path-evidence is required when writing remediation output")
    if args.terminal_decisions and not (
        args.remediation_input and args.remediation_output and args.path_evidence and args.path_output
    ):
        parser.error(
            "--terminal-decisions requires remediation input/output plus path evidence/output"
        )
    try:
        source_path = str(args.input.resolve().relative_to(ROOT))
    except ValueError:
        source_path = str(args.input)
    path_source_path = None
    if args.path_evidence:
        try:
            path_source_path = str(args.path_evidence.resolve().relative_to(ROOT))
        except ValueError:
            path_source_path = str(args.path_evidence)
    remediation_payload = _load_json(args.remediation_input) if args.remediation_input else None
    remediation_source_path = None
    if args.remediation_input:
        try:
            remediation_source_path = str(args.remediation_input.resolve().relative_to(ROOT))
        except ValueError:
            remediation_source_path = str(args.remediation_input)

    if terminal_payload is not None:
        assert remediation_payload is not None
        assert path_payload is not None
        assert path_source_path is not None
        assert args.path_output is not None
        try:
            decision_source_path = str(args.terminal_decisions.resolve().relative_to(ROOT))
        except ValueError:
            decision_source_path = str(args.terminal_decisions)
        remediation_payload = apply_terminal_decisions_to_remediation(
            remediation_payload,
            terminal_payload,
            generated_at=generated_at,
            decision_source_path=decision_source_path,
        )
        filtered_path = filter_path_evidence_to_open_remediation(
            path_payload,
            remediation_payload,
            generated_at=generated_at,
            source_path=path_source_path,
            decision_source_path=decision_source_path,
        )
        path_payload = filtered_path
        args.path_output.parent.mkdir(parents=True, exist_ok=True)
        with args.path_output.open("w", encoding="utf-8") as handle:
            json.dump(filtered_path, handle, indent=2, ensure_ascii=True)
            handle.write("\n")
        try:
            path_source_path = str(args.path_output.resolve().relative_to(ROOT))
        except ValueError:
            path_source_path = str(args.path_output)
    result = enrich_payload(
        payload,
        registry,
        generated_at=generated_at,
        source_path=source_path,
        path_evidence=path_payload,
        path_source_path=path_source_path,
        remediation_payload=remediation_payload,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    remediation_result = None
    if (
        args.remediation_input
        and args.remediation_output
        and remediation_payload
        and remediation_source_path
        and path_payload
        and path_source_path
    ):
        remediation_result = enrich_remediation_payload(
            remediation_payload,
            path_payload,
            generated_at=generated_at,
            source_path=remediation_source_path,
            path_source_path=path_source_path,
        )
        args.remediation_output.parent.mkdir(parents=True, exist_ok=True)
        with args.remediation_output.open("w", encoding="utf-8") as handle:
            json.dump(remediation_result, handle, indent=2, ensure_ascii=True)
            handle.write("\n")
    print(
        json.dumps(
            {
                "output": str(args.output),
                "rows": len(result["rows"]),
                "low_exposure_decision_counts": result["summary"]["low_exposure_decision_counts"],
                "repair_required_missed_path_rows": result["summary"].get(
                    "repair_required_missed_path_rows"
                ),
                "remediation_output": str(args.remediation_output) if remediation_result else None,
                "broker_mutation": False,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
