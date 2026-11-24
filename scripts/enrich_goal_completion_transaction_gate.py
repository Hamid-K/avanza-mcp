#!/usr/bin/env python3
"""Link transaction-coverage blockers into the current objective audit."""

from __future__ import annotations

import argparse
import json
import copy
import hashlib
import os
import re
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from scripts.governance_scope import pin_governance_scope, render_scope_text
except ModuleNotFoundError:  # Direct script execution resolves sibling modules.
    from governance_scope import pin_governance_scope, render_scope_text

pin_governance_scope()

try:
    from scripts.verify_buyback_ladder_artifact import (
        sold_marker_dynamic_reconciliation_rows,
        sold_marker_governance_gap_rows,
        validate_full_dynamic_governance_mirror,
        validate_full_history_canonical,
        validate_dynamic_against_sold_marker_recovery,
        validate_dynamic_live_coverage,
        validate_five_role_governance_publication,
        validate_sold_marker_remediation,
    )
except ModuleNotFoundError:  # Direct script execution resolves sibling modules.
    from verify_buyback_ladder_artifact import (
        sold_marker_dynamic_reconciliation_rows,
        sold_marker_governance_gap_rows,
        validate_full_dynamic_governance_mirror,
        validate_full_history_canonical,
        validate_dynamic_against_sold_marker_recovery,
        validate_dynamic_live_coverage,
        validate_five_role_governance_publication,
        validate_sold_marker_remediation,
    )


ROOT = Path(__file__).resolve().parents[1]
AUDIT_GLOB = "PORTFOLIO_REQUIREMENT_LEVEL_COMPLETION_AUDIT_*.json"
TRANSACTION = ROOT / "output" / "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT_20260806.json"
RAW_TRANSACTION_RECOVERY_GLOB = "PORTFOLIO_RAW_TRANSACTION_RECOVERY_[0-9]*.json"
MANUAL_EXIT_LIVE = ROOT / "output" / "PORTFOLIO_MANUAL_EXIT_LIVE_RECONCILIATION_20260806_1936.json"
SCHEDULER = ROOT / "output" / "PORTFOLIO_SCHEDULER_COVERAGE_AUDIT_20260806.json"
CATALYST = ROOT / "output" / "PORTFOLIO_CATALYST_COVERAGE_AUDIT_20260806.json"
BUYBACK = ROOT / "output" / "PORTFOLIO_BUYBACK_DAILY_COVERAGE_20260806.json"
BUYBACK_REPAIR = ROOT / "output" / "PORTFOLIO_BUYBACK_REPAIR_REFRESH_20260806.json"
DYNAMIC_BUYBACK_GLOB = "PORTFOLIO_BUYBACK_LIVE_COVERAGE_[0-9]*.json"
SOLD_MARKER_REMEDIATION_GLOB = "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_[0-9]*.json"
FULL_HISTORY_CANONICAL_GLOB = "PORTFOLIO_FULL_HISTORY_CANONICAL_[0-9]*.json"
FULL_DYNAMIC_GOVERNANCE_MIRROR_GLOB = (
    "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_[0-9]*.json"
)
OFFICIAL_CLOSE_REACHABILITY_GLOB = "PORTFOLIO_R*_OFFICIAL_CLOSE_REACHABILITY_[0-9]*.json"
CURRENT_RAW_BOUNDARY_GLOB = "PORTFOLIO_R*_FULL_RAW_BOUNDARY_*.json"
STRATEGY = ROOT / "output" / "PORTFOLIO_INSTRUMENT_STRATEGY_MASTER_20260731.json"
FACTOR = ROOT / "output" / "PORTFOLIO_FACTOR_EXPOSURE_20260731.json"
PENDING = ROOT / "output" / "PORTFOLIO_PENDING_ORDER_IMPLEMENTATION_20260731.json"
DISPLACEMENT = ROOT / "output" / "PORTFOLIO_CAPITAL_DISPLACEMENT_20260731.json"
RISK = ROOT / "output" / "PORTFOLIO_RISK_GOVERNANCE_20260731.json"
LIVE = ROOT / "output" / "PORTFOLIO_LIVE_RECONCILIATION_20260731_1400.json"
BUY_GOVERNANCE = ROOT / "output" / "PORTFOLIO_ACTIVE_BUY_GOVERNANCE_AUDIT_20260805.json"
FORWARD_KPI = ROOT / "output" / "PORTFOLIO_FORWARD_KPI_COVERAGE_AUDIT_20260806.json"
LIVE_STRATEGY_AUDIT_GLOB = "PORTFOLIO_PER_ACCOUNT_STRATEGY_AUDIT_LIVE_[0-9]*.json"
POSITION_REGISTRY = ROOT / ".avanza_position_strategy.json"
EXPECTED_SCOPE = [
    {"tenant_session_id": render_scope_text("__PRIMARY_TENANT__"), "account_id": render_scope_text("__PRIMARY_ACCOUNT__"), "account": render_scope_text("__PRIMARY_LABEL__")},
    {"tenant_session_id": render_scope_text("__SECONDARY_TENANT__"), "account_id": render_scope_text("__SECONDARY_ACCOUNT__"), "account": render_scope_text("__SECONDARY_LABEL__")},
]
FIVE_ROLE_ARTIFACT = "PORTFOLIO_FIVE_ROLE_CURRENT_RELEASE_LINK"
FIVE_ROLE_TARGETS = {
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
INDEPENDENT_TARGET_BUILD_CLASSIFICATION = "INDEPENDENT_TARGET_BUILD_ACTIVE_BUY"
FIVE_ROLE_NATIVE_SCOPE = (
    (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")),
    (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")),
)
FIVE_ROLE_NATIVE_SEMANTIC_SOURCES = (
    "active_stops",
    "buying_power",
    "exact_raw_transaction_chronology",
    "failed_orders",
    "holdings",
    "live_authorization_status",
    "ongoing_orders",
    "position_audit",
    "quotes",
    "raw_orders",
    "recovery_reachability",
    "regular_orders",
    "stop_audit",
)
FIVE_ROLE_NATIVE_ACCOUNT_SEMANTIC_ROLES = (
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
FIVE_ROLE_NATIVE_MAX_AGE_SECONDS = 3600
CURRENT_NATIVE_AUDIT_ROLES = (
    "LIVE_PORTFOLIO_SNAPSHOT",
    "POSITION_STRATEGY_AUDIT",
    "STOPLOSS_STRATEGY_AUDIT",
    "ONGOING_ORDER_STATE",
    "RAW_OPEN_ORDER_STATE",
    "RAW_FAILED_ORDER_VERIFICATION",
    "RECENT_FILL_PROTECTION",
    "TRANSACTION_CHRONOLOGY",
    "FINAL_AUTHORIZATION_READBACK",
)
CURRENT_REVIEW_SECTION_NAMES = (
    "venue_session",
    "under25_targets",
    "factor_capacity",
    "rolling_20_session_friction",
    "scheduler_catalysts",
    "performance_outcomes",
)


def _append_once(value: Any, clause: str) -> str:
    """Keep repeated enrichment deterministic without hiding the original text."""

    base = str(value or "").replace(clause, "").strip()
    return f"{base} {clause}".strip()


def _remove_legacy_clauses(value: Any, clauses: tuple[str, ...]) -> str:
    """Remove obsolete enrichment claims before appending current evidence."""

    text = str(value or "")
    for clause in clauses:
        text = text.replace(clause, "")
    return re.sub(r"\s+", " ", text).strip()


def _canonical_text(value: Any) -> str:
    """Normalize inherited artifact whitespace and known legacy marker noise."""

    text = str(value or "").replace(";;z ", " ")
    return re.sub(r"\s+", " ", text).strip()


def _payload_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8") + b"\n"
    return hashlib.sha256(encoded).hexdigest()


def _raw_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _aware_timestamp(value: Any, label: str) -> datetime:
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        observed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid ISO-8601 timestamp") from exc
    if observed.tzinfo is None or observed.utcoffset() is None:
        raise ValueError(f"{label} must include an explicit UTC offset")
    return observed


def _exact_zero(value: Any) -> bool:
    try:
        return Decimal(str(value)) == 0
    except (InvalidOperation, TypeError, ValueError):
        return False


def _exact_nonnegative_decimal(value: Any, label: str) -> Decimal:
    """Parse an exact quantity without silently truncating fractional shares."""

    try:
        quantity = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{label} is not an exact decimal quantity") from exc
    if not quantity.is_finite() or quantity < 0:
        raise ValueError(f"{label} must be a finite nonnegative quantity")
    return quantity


def _exact_quantity_text(value: Decimal) -> str:
    """Return a stable JSON string for an exact broker quantity."""

    return format(value, "f")


def _five_role_source_transition_link(
    preimage: dict[str, Any], current_parity: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bind current source identities and lifecycle events to the pinned graph."""

    evidence = preimage.get("source_transition_evidence")
    parity = current_parity.get("source_transition")
    if (
        not isinstance(evidence, dict)
        or evidence.get("schema_version") != 1
        or not isinstance(parity, dict)
    ):
        raise ValueError("five-role source-transition evidence is missing")
    fields = (
        ("replacement_events", "replacement_event_count", "replacement_set_sha256"),
        ("durable_fill_events", "durable_fill_event_count", "durable_fill_set_sha256"),
        ("native_active_buy_sources", "native_active_buy_source_count", "native_active_buy_set_sha256"),
    )
    for array_name, count_name, digest_name in fields:
        rows = evidence.get(array_name)
        if (
            not isinstance(rows, list)
            or any(not isinstance(row, dict) for row in rows)
            or evidence.get(digest_name) != _payload_sha256(rows)
            or parity.get(count_name) != len(rows)
            or parity.get(digest_name) != evidence.get(digest_name)
        ):
            raise ValueError(f"five-role source-transition {array_name} parity is stale")
    native: dict[str, dict[str, Any]] = {}
    for row in evidence["native_active_buy_sources"]:
        source_id = str(row.get("source_id") or "")
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        if (
            not source_id
            or source_id in native
            or scope not in FIVE_ROLE_NATIVE_SCOPE
            or not str(row.get("orderbook_id") or "")
            or row.get("status") != "ACTIVE"
            or row.get("side") != "BUY"
            or _exact_nonnegative_decimal(
                row.get("quantity_exact"), "native active BUY quantity"
            ) <= 0
        ):
            raise ValueError("five-role native active BUY identity is invalid")
        native[source_id] = row
    replacement_old: set[str] = set()
    replacement_new: set[str] = set()
    for row in evidence["replacement_events"]:
        old = str(row.get("old_source_id") or "")
        new = str(row.get("replacement_source_id") or "")
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        successor = native.get(new)
        quantity = _exact_nonnegative_decimal(
            row.get("quantity_exact"), "source replacement quantity"
        )
        if (
            not old
            or not new
            or old == new
            or old in replacement_old
            or new in replacement_new
            or scope not in FIVE_ROLE_NATIVE_SCOPE
            or row.get("source_class")
            not in {"RECOVERY", "INDEPENDENT_TARGET_BUILD"}
            or not str(row.get("orderbook_id") or "")
            or quantity <= 0
            or old in native
            or successor is None
            or any(
                str(row.get(field) or "") != str(successor.get(field) or "")
                for field in ("tenant_session_id", "account_id", "orderbook_id")
            )
            or _exact_nonnegative_decimal(
                successor.get("quantity_exact"), "replacement active BUY quantity"
            ) != quantity
        ):
            raise ValueError("five-role replacement source identity is invalid")
        replacement_old.add(old)
        replacement_new.add(new)
    durable_ids: set[str] = set()
    filled_parents: set[str] = set()
    for row in evidence["durable_fill_events"]:
        parent = str(row.get("parent_source_id") or "")
        durable = str(row.get("durable_source_id") or "")
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        if (
            not parent
            or not durable
            or durable in durable_ids
            or scope not in FIVE_ROLE_NATIVE_SCOPE
            or not str(row.get("orderbook_id") or "")
            or not str(row.get("target_sale_lot_id") or "")
            or _exact_nonnegative_decimal(
                row.get("quantity_exact"), "durable fill quantity"
            ) <= 0
            or parent in native
            or durable in native
        ):
            raise ValueError("five-role durable fill source identity is invalid")
        durable_ids.add(durable)
        filled_parents.add(parent)
    return copy.deepcopy(evidence), copy.deepcopy(parity)


def _five_role_independent_target_build_link(
    preimage: dict[str, Any],
    current_parity: dict[str, Any],
    transition_evidence: dict[str, Any],
) -> list[dict[str, Any]]:
    """Verify current independent BUY inventory without a historical source ID."""

    sources = preimage.get("independent_target_build_sources")
    summaries = current_parity.get("independent_target_build_sources")
    if not isinstance(sources, list) or not isinstance(summaries, list):
        raise ValueError("five-role independent target-build source set is missing")
    if len(sources) != len(summaries):
        raise ValueError("five-role independent target-build source count differs")
    sources_by_id = {
        str(row.get("source_id") or ""): row
        for row in sources
        if isinstance(row, dict)
    }
    if len(sources_by_id) != len(sources) or "" in sources_by_id:
        raise ValueError("five-role independent target-build sources are duplicated")
    native = {
        str(row["source_id"]): row
        for row in transition_evidence["native_active_buy_sources"]
    }
    source_ids: set[str] = set()
    summary_ids = [
        str(row.get("source_id") or "") for row in summaries if isinstance(row, dict)
    ]
    if len(summary_ids) != len(summaries) or summary_ids != sorted(summary_ids):
        raise ValueError("five-role independent target-build summary order is invalid")
    for summary in summaries:
        if not isinstance(summary, dict):
            raise ValueError("five-role independent target-build source is invalid")
        source_id = str(summary.get("source_id") or "")
        row = sources_by_id.get(source_id)
        if row is None:
            raise ValueError("five-role independent target-build identity is stale")
        quantity = _exact_nonnegative_decimal(
            row.get("source_quantity_exact"), "independent target-build quantity"
        )
        native_row = native.get(source_id)
        summary_quantity = _exact_nonnegative_decimal(
            summary.get("quantity_antal"), "independent target-build summary quantity"
        )
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        if (
            not source_id
            or source_id in source_ids
            or scope not in FIVE_ROLE_NATIVE_SCOPE
            or not str(row.get("orderbook_id") or "")
            or quantity <= 0
            or summary_quantity != quantity
            or row.get("classification") != INDEPENDENT_TARGET_BUILD_CLASSIFICATION
            or summary.get("classification") != INDEPENDENT_TARGET_BUILD_CLASSIFICATION
            or row.get("counts_for_factor_capacity_duplicate_risk") is not True
            or summary.get("counts_for_factor_capacity_duplicate_risk") is not True
            or row.get("target_allocations") != []
            or summary.get("target_allocations") != []
            or native_row is None
            or any(
                str(row.get(field) or "") != str(summary.get(field) or "")
                or str(row.get(field) or "") != str(native_row.get(field) or "")
                for field in ("tenant_session_id", "account_id", "orderbook_id")
            )
            or _exact_nonnegative_decimal(
                native_row.get("quantity_exact"), "native independent BUY quantity"
            ) != quantity
        ):
            raise ValueError("five-role independent target-build identity is stale")
        for field in (
            "sold_lot_allocation_antal",
            "planning_credit_antal",
            "economic_restoration_credit_antal",
            "executed_recovery_credit_antal",
        ):
            if not _exact_zero(summary.get(field)) or not _exact_zero(row.get(field)):
                raise ValueError(f"independent target-build source must have zero {field}")
        for field in (
            "allocated_recovery_quantity_exact",
            "planning_accounting_reservation_quantity_exact",
            "economic_restoration_credit_quantity_exact",
            "executed_recovery_credit_quantity_exact",
            "fill_credit_antal",
        ):
            if field in row and not _exact_zero(row[field]):
                raise ValueError(f"independent target-build source must have zero {field}")
        source_ids.add(source_id)
    if source_ids != {str(row.get("source_id") or "") for row in summaries}:
        raise ValueError("five-role independent target-build source parity differs")
    if current_parity.get("independent_target_build_source_count") != len(summaries):
        raise ValueError("five-role independent target-build source cardinality differs")
    observed_quantity = sum(
        (_exact_nonnegative_decimal(row["quantity_antal"], "independent target-build summary") for row in summaries),
        Decimal("0"),
    )
    if _exact_nonnegative_decimal(
        current_parity.get("independent_target_build_source_quantity_antal"),
        "independent target-build parity quantity",
    ) != observed_quantity:
        raise ValueError("five-role independent target-build quantity parity differs")
    singleton = current_parity.get("independent_target_build")
    if singleton != (summaries[0] if len(summaries) == 1 else None):
        raise ValueError("five-role independent target-build singleton parity differs")
    return copy.deepcopy(summaries)


def _display_exact_quantity(value: Any) -> str:
    """Format exact quantities for prose without coercing them through int."""

    quantity = _exact_nonnegative_decimal(value or "0", "display quantity")
    formatted = f"{quantity:,f}"
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted


def _source_file(path_value: Any) -> Path:
    path = Path(str(path_value or ""))
    if not str(path):
        raise ValueError("native-MCP source path is missing")
    return path if path.is_absolute() else ROOT / path


def _load_bound_source(binding: dict[str, Any], label: str) -> dict[str, Any]:
    path = _source_file(binding.get("path"))
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"native-MCP {label} source is missing or linked")
    raw_sha256 = _raw_sha256(path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"native-MCP {label} source is not valid JSON") from exc
    if (
        raw_sha256 != binding.get("raw_sha256")
        or _payload_sha256(payload) != binding.get("payload_sha256")
    ):
        raise ValueError(f"native-MCP {label} source hash changed")
    return payload


def _source_result_body(row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        return {}
    result = row.get("result")
    return result if isinstance(result, dict) else row


def _validate_native_source_generation(
    receipt: dict[str, Any],
    source_bindings: list[dict[str, Any]],
    common_binding: dict[str, Any],
    graph_evaluated_at: datetime,
) -> dict[str, Any]:
    """Verify the hash-bound native-MCP receipt and bundle behind the release."""

    publication_evidence = receipt.get("publication_evidence")
    if not isinstance(publication_evidence, dict):
        raise ValueError("five-role publication evidence is missing")
    native = publication_evidence.get("native_source_generation")
    if not isinstance(native, dict) or native.get("schema_version") != 1:
        raise ValueError("five-role native source-generation evidence is missing")
    expected_native = {
        "generation_id": common_binding["native_mcp_generation_id"],
        "declared_source_set_sha256": common_binding[
            "native_mcp_declared_source_set_sha256"
        ],
        "consumer_binding_set_sha256": common_binding[
            "native_mcp_consumer_binding_set_sha256"
        ],
    }
    for field, expected in expected_native.items():
        if native.get(field) != expected:
            raise ValueError(f"native-MCP {field} differs from the release binding")

    bindings_by_identity = {
        (str(row.get("role") or ""), str(row.get("path") or "")): row
        for row in source_bindings
        if isinstance(row, dict)
    }
    receipt_ref = native.get("receipt_source_binding")
    bundle_ref = native.get("bundle_source_binding")
    if not isinstance(receipt_ref, dict) or not isinstance(bundle_ref, dict):
        raise ValueError("native-MCP receipt/bundle source references are missing")
    for label, expected_role, reference in (
        ("receipt", "native_mcp_receipt", receipt_ref),
        ("bundle", "native_mcp_bundle", bundle_ref),
    ):
        identity = (
            str(reference.get("role") or ""),
            str(reference.get("path") or ""),
        )
        if identity[0] != expected_role or bindings_by_identity.get(identity) != reference:
            raise ValueError(
                f"native-MCP {label} source reference is not an exact release input"
            )
    native_receipt = _load_bound_source(receipt_ref, "receipt")
    native_bundle = _load_bound_source(bundle_ref, "bundle")

    generation_id = expected_native["generation_id"]
    if (
        native_receipt.get("generation_id") != generation_id
        or native_bundle.get("generation_id") != generation_id
    ):
        raise ValueError("native-MCP receipt/bundle generation IDs differ")
    if (
        native_receipt.get("bundle_file_sha256") != bundle_ref.get("raw_sha256")
        or str(native_receipt.get("bundle_path") or "") != bundle_ref.get("path")
    ):
        raise ValueError("native-MCP receipt does not bind the exact bundle bytes")

    receipt_rows = native_receipt.get("source_bindings")
    bundle_results = native_bundle.get("source_results")
    if not isinstance(receipt_rows, dict) or not isinstance(bundle_results, dict):
        raise ValueError("native-MCP source binding/result maps are missing")
    if set(receipt_rows) != set(bundle_results):
        raise ValueError("native-MCP receipt and bundle source-result keys differ")
    producer_declared = (
        native_receipt.get("identity_bindings", {}).get(
            "declared_source_set_sha256"
        )
        if isinstance(native_receipt.get("identity_bindings"), dict)
        else None
    ) or native_receipt.get("declared_source_set_sha256")
    producer_consumer = (
        native_receipt.get("identity_bindings", {}).get(
            "consumer_binding_set_sha256"
        )
        if isinstance(native_receipt.get("identity_bindings"), dict)
        else None
    )
    if producer_declared != expected_native["declared_source_set_sha256"]:
        raise ValueError("native-MCP producer declared source-set digest is absent or stale")
    if (
        producer_consumer != expected_native["consumer_binding_set_sha256"]
        or _payload_sha256(receipt_rows) != producer_consumer
    ):
        raise ValueError("native-MCP consumer binding-set digest does not recompute")

    started = _aware_timestamp(
        native_bundle.get("evidence_started_at"), "native-MCP evidence_started_at"
    )
    completed = _aware_timestamp(
        native_bundle.get("evidence_completed_at"), "native-MCP evidence_completed_at"
    )
    if (
        native_receipt.get("evidence_started_at")
        != native_bundle.get("evidence_started_at")
        or native_receipt.get("evidence_completed_at")
        != native_bundle.get("evidence_completed_at")
    ):
        raise ValueError("native-MCP receipt/bundle evidence chronology differs")
    max_age_seconds = native.get("max_age_seconds")
    if (
        not isinstance(max_age_seconds, int)
        or not 0 < max_age_seconds <= FIVE_ROLE_NATIVE_MAX_AGE_SECONDS
        or not started <= completed <= graph_evaluated_at
        or graph_evaluated_at - started > timedelta(seconds=max_age_seconds)
    ):
        raise ValueError("native-MCP evidence is stale or chronologically invalid")

    for key, row in receipt_rows.items():
        result = bundle_results[key]
        timestamp = _aware_timestamp(
            row.get("evidence_timestamp"), f"native-MCP {key} evidence_timestamp"
        ) if isinstance(row, dict) else None
        if (
            not isinstance(row, dict)
            or not isinstance(result, dict)
            or row.get("ok") is not True
            or result.get("ok") is not True
            or row.get("tool") != result.get("tool")
            or row.get("payload_sha256") != _payload_sha256(result)
            or timestamp is None
            or not started <= timestamp <= graph_evaluated_at
        ):
            raise ValueError(f"native-MCP source result is incomplete or stale: {key}")

    scopes = native_bundle.get("scope")
    scope_set = {
        (str(row.get("tenant_session_id") or ""), str(row.get("account_id") or ""))
        for row in scopes or []
        if isinstance(row, dict)
    }
    if (
        not isinstance(scopes, list)
        or len(scopes) != len(FIVE_ROLE_NATIVE_SCOPE)
        or scope_set != set(FIVE_ROLE_NATIVE_SCOPE)
    ):
        raise ValueError(render_scope_text("native-MCP exact __PRIMARY_LABEL__/__SECONDARY_LABEL__ scope is incomplete"))
    evidence_scopes = native.get("exact_scopes")
    evidence_scope_set = {
        (str(row.get("tenant_session_id") or ""), str(row.get("account_id") or ""))
        for row in evidence_scopes or []
        if isinstance(row, dict)
    }
    if (
        not isinstance(evidence_scopes, list)
        or len(evidence_scopes) != len(FIVE_ROLE_NATIVE_SCOPE)
        or evidence_scope_set != set(FIVE_ROLE_NATIVE_SCOPE)
    ):
        raise ValueError("native-MCP publication evidence has the wrong exact scopes")

    semantic_bindings = native.get("semantic_bindings")
    expected_semantics = {
        (tenant, account, source)
        for tenant, account in FIVE_ROLE_NATIVE_SCOPE
        for source in FIVE_ROLE_NATIVE_SEMANTIC_SOURCES
    }
    observed_semantics: dict[tuple[str, str, str], dict[str, Any]] = {}
    if isinstance(semantic_bindings, list):
        for row in semantic_bindings:
            if not isinstance(row, dict):
                continue
            key = (
                str(row.get("tenant_session_id") or ""),
                str(row.get("account_id") or ""),
                str(row.get("semantic_source") or ""),
            )
            if key in observed_semantics:
                raise ValueError("native-MCP semantic source binding is duplicated")
            observed_semantics[key] = row
    if set(observed_semantics) != expected_semantics:
        raise ValueError("native-MCP semantic source set is missing, duplicated, or extra")
    for (tenant, account, semantic_source), row in observed_semantics.items():
        result_keys = row.get("source_result_keys")
        if (
            not isinstance(result_keys, list)
            or not result_keys
            or len(result_keys) != len(set(result_keys))
            or any(key not in receipt_rows for key in result_keys)
        ):
            raise ValueError(f"native-MCP semantic binding is invalid: {semantic_source}")
        for result_key in result_keys:
            bound = receipt_rows[result_key]
            bound_account = str(
                bound.get("account_id")
                or bound.get("required_account_id")
                or ""
            )
            if (
                bound.get("tenant_session_id") != tenant
                or bound_account != account
                or bound.get("ok") is not True
            ):
                raise ValueError(
                    f"native-MCP semantic source is not exact-account scoped: {semantic_source}"
                )

    for tenant, account in FIVE_ROLE_NATIVE_SCOPE:
        transaction_row = observed_semantics[
            (tenant, account, "exact_raw_transaction_chronology")
        ]
        for result_key in transaction_row["source_result_keys"]:
            body = _source_result_body(bundle_results[result_key])
            if (
                body.get("account_id") != account
                or body.get("executed_only") is not True
                or body.get("truncation_risk") is not False
                or not isinstance(body.get("raw_payload"), dict)
                or body.get("fetched_count") != body.get("returned_count")
            ):
                raise ValueError(
                    f"native-MCP transaction chronology is not raw, complete, and nontruncated: {tenant}"
                )
        authorization_row = observed_semantics[
            (tenant, account, "live_authorization_status")
        ]
        for result_key in authorization_row["source_result_keys"]:
            body = _source_result_body(bundle_results[result_key])
            authorization = body.get("live_authorization")
            if (
                body.get("selected_account_id") != account
                or not isinstance(authorization, dict)
                or authorization.get("authorization_state") != "NONE"
                or authorization.get("authorized_accounts") != []
                or authorization.get("authorized_account_count") != 0
            ):
                raise ValueError(
                    f"native-MCP live authorization is not OFF: {tenant}"
                )

    return {
        "schema_version": 1,
        **expected_native,
        "receipt_source_binding": copy.deepcopy(receipt_ref),
        "bundle_source_binding": copy.deepcopy(bundle_ref),
        "exact_scopes": copy.deepcopy(evidence_scopes),
        "semantic_source_count": len(expected_semantics),
        "semantic_source_set_sha256": _payload_sha256(sorted(expected_semantics)),
        "semantic_binding_set_sha256": _payload_sha256(semantic_bindings),
        "evidence_started_at": native_bundle["evidence_started_at"],
        "evidence_completed_at": native_bundle["evidence_completed_at"],
        "max_age_seconds": max_age_seconds,
        "evaluated_at": graph_evaluated_at.isoformat(timespec="seconds"),
        "transaction_chronology_complete": True,
        "authorization_off": {render_scope_text("__PRIMARY_TENANT__"): True, render_scope_text("__SECONDARY_TENANT__"): True},
        "validation_status": "PASSED",
    }


def _native_position_value_sek(row: dict[str, Any]) -> Decimal | None:
    """Read the broker's SEK display value without a modeled FX conversion."""

    value = row.get("Value")
    if not isinstance(value, str) or not value.strip().endswith("SEK"):
        return None
    number = value.strip()[:-3].strip().replace(",", "").replace(" ", "")
    try:
        parsed = Decimal(number)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed >= 0 else None


def _classify_native_under25_position(row: dict[str, Any]) -> dict[str, Any] | None:
    """Classify only a current exact holding; a target needs separate approval evidence."""

    value = _native_position_value_sek(row)
    if value is None or value >= Decimal("25000"):
        return None
    orderbook_id = str(row.get("orderbook_id") or row.get("Order Book ID") or "")
    return {
        "orderbook_id": orderbook_id,
        "instrument": str(row.get("stock") or row.get("Stock") or ""),
        "quantity_exact": str(row.get("volume") or row.get("Volume") or ""),
        "market_value_sek_exact": format(value, "f"),
        "exposure_band": "BELOW_20000" if value < Decimal("20000") else "BORDERLINE_20000_TO_BELOW_25000",
        "approved_target_status": "TARGET_UNVERIFIED",
        "target_evidence_scope": "NATIVE_ACCOUNT_SOURCE_ONLY; APPROVED_TARGETS_NOT_IN_THIS_SOURCE",
        "economic_gap_status": "UNKNOWN_TARGET_GAP",
        "execution_lifecycle": "UNKNOWN_WITHOUT_EXACT_TARGET_AND_FILL_ATTRIBUTION",
    }


def _current_native_review(
    five_role_link: dict[str, Any],
    evaluated_at: str,
) -> dict[str, Any]:
    """Derive exact current broker facts only from the validated pinned receipt."""

    native = five_role_link["native_source_generation"]
    # The paired generation validates the account bundle bindings, but its
    # result-key spelling is producer-specific.  The bound account bundles
    # carry the authoritative semantic role -> exact source index map.
    source_rows = {
        (row["tenant_session_id"], str(row["account_id"])): row
        for row in five_role_link["native_mcp_account_bindings"]
    }
    accounts: dict[str, Any] = {}
    for tenant, account in FIVE_ROLE_NATIVE_SCOPE:
        account_binding = source_rows[(tenant, account)]
        account_bundle = _load_bound_source(account_binding, f"{tenant} account bundle")
        account_sources = account_bundle.get("sources")
        semantic_rows = account_binding.get("semantic_source_bindings")
        if not isinstance(account_sources, list) or not isinstance(semantic_rows, list):
            raise ValueError(f"current native account source inventory is missing: {tenant}")
        semantic_by_role = {
            str(row.get("semantic_role") or ""): row
            for row in semantic_rows
            if isinstance(row, dict)
        }
        result_bindings: dict[str, Any] = {}
        bodies: dict[str, dict[str, Any]] = {}
        for role in CURRENT_NATIVE_AUDIT_ROLES:
            semantic = semantic_by_role.get(role)
            index = semantic.get("source_index") if isinstance(semantic, dict) else None
            if not isinstance(index, int) or index < 0 or index >= len(account_sources):
                raise ValueError(f"current native audit is missing {tenant} {role}")
            source = account_sources[index]
            result_row = source.get("result") if isinstance(source, dict) else None
            evidence_timestamp = (
                source.get("called_at") or source.get("evidence_timestamp")
                if isinstance(source, dict)
                else None
            )
            if (
                not isinstance(source, dict)
                or source.get("ok") is not True
                or not isinstance(result_row, dict)
                or semantic.get("tool") != source.get("tool")
                or semantic.get("payload_sha256") != _payload_sha256(result_row)
                or not isinstance(evidence_timestamp, str)
            ):
                raise ValueError(f"current native audit binding is invalid: {tenant} {role}")
            result_bindings[role] = {
                "key": f"sources/{index}",
                "tool": source["tool"],
                "payload_sha256": semantic["payload_sha256"],
                "evidence_timestamp": evidence_timestamp,
            }
            bodies[role] = _source_result_body(result_row)
        snapshot = bodies["LIVE_PORTFOLIO_SNAPSHOT"]
        portfolio = snapshot.get("portfolio")
        positions = portfolio.get("positions") if isinstance(portfolio, dict) else None
        position_audit = bodies["POSITION_STRATEGY_AUDIT"]
        position_strategy = position_audit.get("position_strategy")
        stop_audit = bodies["STOPLOSS_STRATEGY_AUDIT"]
        stop_strategy = stop_audit.get("strategy_metadata") or {}
        ongoing = bodies["ONGOING_ORDER_STATE"]
        raw_open = bodies["RAW_OPEN_ORDER_STATE"]
        raw_failed = bodies["RAW_FAILED_ORDER_VERIFICATION"]
        recent = bodies["RECENT_FILL_PROTECTION"]
        chronology = bodies["TRANSACTION_CHRONOLOGY"]
        final_capability = bodies["FINAL_AUTHORIZATION_READBACK"]
        authorization = final_capability.get("live_authorization")
        if (
            snapshot.get("account_id") != account
            or not isinstance(positions, list)
            or not isinstance(position_strategy, dict)
            or position_audit.get("account_id") != account
            or stop_audit.get("account_id") != account
            or not isinstance(ongoing.get("stoplosses"), list)
            or not isinstance(ongoing.get("open_orders"), list)
            or not isinstance(raw_open.get("orders"), list)
            or not isinstance(raw_failed.get("failed_orders"), list)
            or not isinstance(authorization, dict)
            or authorization.get("authorization_state") != "NONE"
            or authorization.get("authorized_accounts") != []
            or authorization.get("authorized_account_count") != 0
            or final_capability.get("selected_account_id") != account
            or final_capability.get("can_place_live_orders") is True
            or final_capability.get("paper_trading_enabled") is not False
            or snapshot.get("paper_trading") is True
        ):
            raise ValueError(f"current native audit fields are unavailable: {tenant}")
        under25 = [
            classified
            for row in positions
            if isinstance(row, dict)
            if (classified := _classify_native_under25_position(row)) is not None
        ]
        unvalued = [
            str(row.get("orderbook_id") or row.get("Order Book ID") or "")
            for row in positions
            if isinstance(row, dict) and _native_position_value_sek(row) is None
        ]
        stop_rows = [row for row in ongoing["stoplosses"] if isinstance(row, dict)]
        facts = {
            "position_count": len(positions),
            "below_20000_count": sum(row["exposure_band"] == "BELOW_20000" for row in under25),
            "borderline_20000_to_below_25000_count": sum(row["exposure_band"] == "BORDERLINE_20000_TO_BELOW_25000" for row in under25),
            "under_25000_count": len(under25),
            "unvalued_position_count": len(unvalued),
            "active_buy_stop_count": sum(row.get("side") == "BUY" for row in stop_rows),
            "active_sell_stop_count": sum(row.get("side") == "SELL" for row in stop_rows),
            "ongoing_open_order_count": len(ongoing["open_orders"]),
            "raw_open_order_count": len(raw_open["orders"]),
            "raw_failed_order_count": len(raw_failed["failed_orders"]),
            "position_strategy_row_count": position_strategy.get("row_count"),
            "position_strategy_recorded_count": position_strategy.get("recorded_count"),
            "position_audit_complete": position_audit.get("account_audit_complete"),
            "position_protection_repair_required_count": position_strategy.get("protection_repair_required_count"),
            "position_protection_classification_complete": position_strategy.get("protection_classification_complete"),
            "position_governance_complete": position_strategy.get("governance_complete"),
            "broker_sell_protected": position_strategy.get("broker_sell_protected"),
            "position_zero_sell_material_count": position_strategy.get("zero_sell_material_position_count"),
            "stop_strategy_row_count": stop_strategy.get("row_count"),
            "stop_strategy_recorded_count": stop_strategy.get("recorded_count"),
            "stop_strategy_complete": stop_strategy.get("complete"),
            "recent_fill_targeted_match_count": recent.get("count"),
            "recent_fill_review_count": recent.get("review_count"),
            "recent_fill_review_status": (
                "REVIEW_REQUIRED"
                if int(recent.get("review_count") or 0) > 0
                else "UNKNOWN" if recent.get("review_count") is None
                else "NO_REVIEW_ITEMS_IN_THIS_NATIVE_WINDOW"
            ),
            "transaction_window_start": chronology.get("transactions_from"),
            "transaction_window_end": chronology.get("transactions_to"),
            "transaction_count": chronology.get("returned_count"),
            "transaction_chronology_nontruncated": chronology.get("truncation_risk") is False,
            "authorization_off": True,
            "paper_mode_off": True,
            "read_write_enabled": final_capability.get("read_write"),
        }
        accounts[f"{tenant}:{account}"] = {
            "tenant_session_id": tenant,
            "account_id": account,
            "evidence_as_of": result_bindings["FINAL_AUTHORIZATION_READBACK"]["evidence_timestamp"],
            "source_binding": copy.deepcopy(account_binding),
            "source_result_bindings": result_bindings,
            "facts": facts,
            "under25_positions": under25,
            "unvalued_orderbook_ids": unvalued,
            "facts_sha256": _payload_sha256(facts),
        }
    evaluated = _aware_timestamp(evaluated_at, "current audit generated_at")
    started = _aware_timestamp(native["evidence_started_at"], "native evidence_started_at")
    freshness = (
        "CURRENT"
        if timedelta(0) <= evaluated - started <= timedelta(seconds=FIVE_ROLE_NATIVE_MAX_AGE_SECONDS)
        else "STALE"
    )
    return {
        "schema_version": 1,
        "publication_release_id": five_role_link["release_id"],
        "native_generation_id": native["generation_id"],
        "evidence_started_at": native["evidence_started_at"],
        "evidence_as_of": native["evidence_completed_at"],
        "evaluated_at": evaluated_at,
        "freshness": freshness,
        "bundle_source_binding": copy.deepcopy(native["bundle_source_binding"]),
        "receipt_source_binding": copy.deepcopy(native["receipt_source_binding"]),
        "accounts": accounts,
        "accounts_sha256": _payload_sha256(accounts),
        "active_unfilled_recovery": copy.deepcopy(five_role_link["active_unfilled_sources"]),
        "economic_restoration_credit_from_unfilled": "0",
    }


def _current_review_sections(
    five_role_link: dict[str, Any],
    evaluated_at: str,
    review_evidence: dict[str, Any] | None,
) -> dict[str, Any]:
    """Bind independent review context; never promote it to a completed gate."""

    unavailable = {
        "status": "UNAVAILABLE",
        "evidence_as_of": None,
        "source_binding": None,
        "reason": "No separately provenance-bound current review evidence was supplied",
    }
    sections = {
        name: copy.deepcopy(unavailable) for name in CURRENT_REVIEW_SECTION_NAMES
    }
    if review_evidence is None:
        return sections
    native = five_role_link["native_source_generation"]
    if (
        review_evidence.get("artifact") != "PORTFOLIO_CURRENT_REVIEW_EVIDENCE"
        or review_evidence.get("schema_version") != 1
        or review_evidence.get("release_id") != five_role_link["release_id"]
        or review_evidence.get("native_generation_id") != native["generation_id"]
    ):
        raise ValueError("current review evidence is not bound to the pinned release")
    exact_scopes = {
        (str(row.get("tenant_session_id") or ""), str(row.get("account_id") or ""))
        for row in review_evidence.get("exact_scopes", [])
        if isinstance(row, dict)
    }
    if exact_scopes != set(FIVE_ROLE_NATIVE_SCOPE):
        raise ValueError("current review evidence has the wrong exact-account scope")
    supplied = review_evidence.get("sections")
    if not isinstance(supplied, dict) or set(supplied) - set(CURRENT_REVIEW_SECTION_NAMES):
        raise ValueError("current review evidence section map is invalid")
    evaluated = _aware_timestamp(evaluated_at, "current review evaluated_at")
    native_started = _aware_timestamp(
        native["evidence_started_at"], "native evidence_started_at"
    )
    for name, row in supplied.items():
        if not isinstance(row, dict) or not isinstance(row.get("source_binding"), dict):
            raise ValueError(f"current review section has no bound source: {name}")
        source_binding = row["source_binding"]
        source = _load_bound_source(source_binding, f"current review {name}")
        source_scopes = {
            (str(item.get("tenant_session_id") or ""), str(item.get("account_id") or ""))
            for item in source.get("exact_scopes", [])
            if isinstance(item, dict)
        }
        observed = _aware_timestamp(
            source.get("evidence_as_of"), f"current review {name} evidence_as_of"
        )
        if (
            source.get("artifact") != "PORTFOLIO_CURRENT_REVIEW_SECTION"
            or source.get("schema_version") != 1
            or source.get("section") != name
            or source.get("release_id") != five_role_link["release_id"]
            or source.get("native_generation_id") != native["generation_id"]
            or source_scopes != set(FIVE_ROLE_NATIVE_SCOPE)
            or not isinstance(source.get("source_ids"), list)
            or not source["source_ids"]
            or not isinstance(source.get("review_result"), dict)
            or observed < native_started
            or observed > evaluated
            or evaluated - observed > timedelta(seconds=FIVE_ROLE_NATIVE_MAX_AGE_SECONDS)
        ):
            raise ValueError(f"current review section is stale or incomplete: {name}")
        sections[name] = {
            "status": "BLOCKED",
            "evidence_as_of": source["evidence_as_of"],
            "source_binding": copy.deepcopy(source_binding),
            "source_ids_sha256": _payload_sha256(source["source_ids"]),
            "review_result_sha256": _payload_sha256(source["review_result"]),
            "reason": "Provenance is bound; section-specific semantic approval remains required",
        }
    return sections


def _apply_pinned_current_audit(
    enriched: dict[str, Any],
    original_audit: dict[str, Any],
    five_role_link: dict[str, Any],
    review_evidence: dict[str, Any] | None,
) -> dict[str, Any]:
    """Replace inherited 'current' claims with release-bound evidence or UNKNOWN."""

    native_review = _current_native_review(five_role_link, enriched["generated_at"])
    review_sections = _current_review_sections(
        five_role_link, enriched["generated_at"], review_evidence
    )
    historical_keys = (
        "current_control_state",
        "latest_native_review_scope",
        "current_economic_exposure_review",
        "current_factor_capacity",
        "current_rolling_friction",
        "current_pending_cleanup",
        "current_live_reconciliation",
        "strategy_audit_coverage",
        "scheduler_coverage",
        "catalyst_coverage",
        "portfolio_control_coverage",
        "transaction_coverage",
        "strategy_coverage",
        "latest_benchmark_capture",
        "next_required_checks",
        "freshness_incident",
        "closed_blockers",
    )
    if isinstance(original_audit.get("historical_audit_context"), dict):
        historical = copy.deepcopy(original_audit["historical_audit_context"])
    else:
        historical = {
            "status": "HISTORICAL_ONLY_NOT_CURRENT_BROKER_STATE",
            "source_generated_at": original_audit.get("generated_at"),
            "sections": {
                key: copy.deepcopy(original_audit[key])
                for key in historical_keys
                if key in original_audit
            },
            "requirements": copy.deepcopy(original_audit.get("requirements", [])),
            "completion_blockers": copy.deepcopy(original_audit.get("completion_blockers", [])),
        }
    enriched["historical_audit_context"] = historical
    for key in historical_keys:
        enriched.pop(key, None)

    enriched["current_native_review"] = native_review
    enriched["current_review_sections"] = review_sections
    accounts = native_review["accounts"]
    current = native_review["freshness"] == "CURRENT"
    account_rows = [accounts[f"{tenant}:{account}"] for tenant, account in FIVE_ROLE_NATIVE_SCOPE]
    facts = [row["facts"] for row in account_rows]
    below20 = sum(int(row["below_20000_count"]) for row in facts)
    borderline = sum(int(row["borderline_20000_to_below_25000_count"]) for row in facts)
    zero_sell = sum(int(row["position_zero_sell_material_count"] or 0) for row in facts)
    repairs = sum(int(row["position_protection_repair_required_count"] or 0) for row in facts)
    reviews = sum(int(row["recent_fill_review_count"] or 0) for row in facts)
    failed = sum(int(row["raw_failed_order_count"]) for row in facts)
    under25 = [
        {
            "tenant_session_id": row["tenant_session_id"],
            "account_id": row["account_id"],
            **copy.deepcopy(position),
        }
        for row in account_rows
        for position in row["under25_positions"]
    ]
    current_as_of = native_review["evidence_as_of"]
    local_now = _aware_timestamp(enriched["generated_at"], "audit generated_at").astimezone(
        ZoneInfo("Europe/Stockholm")
    )
    next_hour = 16 if local_now.hour < 16 else 20 if local_now.hour < 20 else 16
    next_day = local_now.date() if next_hour > local_now.hour else local_now.date() + timedelta(days=1)
    next_review_at = datetime.combine(
        next_day, datetime.min.time(), ZoneInfo("Europe/Stockholm")
    ).replace(hour=next_hour).isoformat(timespec="seconds")
    enriched["latest_native_review_scope"] = {
        "as_of": current_as_of,
        "source": native_review["bundle_source_binding"],
        "exact_accounts": [
            {
                "tenant_session_id": row["tenant_session_id"],
                "account_id": row["account_id"],
                "positions": row["facts"]["position_count"],
                "stop_metadata_rows": row["facts"]["stop_strategy_row_count"],
                "protection_repairs": row["facts"]["position_protection_repair_required_count"],
                "zero_sell_material_positions": row["facts"]["position_zero_sell_material_count"],
                "classification_complete": row["facts"]["position_protection_classification_complete"],
            }
            for row in account_rows
        ],
        "live_authorization_off": all(row["facts"]["authorization_off"] for row in account_rows),
        "paper_mode_off": all(row["facts"]["paper_mode_off"] for row in account_rows),
        "freshness": native_review["freshness"],
    }
    enriched["current_control_state"] = {
        render_scope_text("__PRIMARY_TENANT__"): (
            f"{facts[1]['position_count']} current positions; "
            f"{facts[1]['stop_strategy_row_count']} stop metadata rows; "
            f"{facts[1]['position_zero_sell_material_count']} material zero-SELL rows; "
            f"{facts[1]['recent_fill_review_count']} recent-fill review items"
        ),
        render_scope_text("__SECONDARY_TENANT__"): (
            f"{facts[0]['position_count']} current positions; "
            f"{facts[0]['stop_strategy_row_count']} stop metadata rows; "
            f"{facts[0]['position_zero_sell_material_count']} material zero-SELL rows; "
            f"{facts[0]['recent_fill_review_count']} recent-fill review items"
        ),
        "session": "UNKNOWN_PENDING_VERIFIED_VENUE_SESSION",
        "session_verification": "UNAVAILABLE",
        "live_authorization": {render_scope_text("__PRIMARY_TENANT__"): False, render_scope_text("__SECONDARY_TENANT__"): False},
        "broker_mutation": False,
        "paper_mutation": False,
        "trade_authority": False,
        "live_state_current": current,
        "live_refresh_required_before_action": True,
        "live_checkpoint_status": (
            "CURRENT_EXACT_NATIVE_READBACK_REVIEW_GATES_OPEN"
            if current else "STALE_EXACT_NATIVE_READBACK_REQUIRES_REFRESH"
        ),
        "last_successful_refresh": current_as_of,
        "next_actual_check": next_review_at,
        "monitoring_between_invocations": False,
        "position_governance_complete": all(row["position_governance_complete"] is True for row in facts),
        "stop_strategy_metadata_complete": all(row["stop_strategy_complete"] is True for row in facts),
        "raw_failed_order_count": failed,
        "raw_failed_count_proves_submission_success": False,
    }
    enriched["current_economic_exposure_review"] = {
        "status": "TARGET_UNVERIFIED_REVIEW_REQUIRED",
        "as_of_utc": current_as_of,
        "source_binding": native_review["bundle_source_binding"],
        "exact_account_position_rows_below_25000_sek": len(under25),
        "below_20000_sek_rows": below20,
        "borderline_20000_to_below_25000_rows": borderline,
        "rows": under25,
        "approved_target_status": "TARGET_UNVERIFIED",
        "target_evidence_scope": "NATIVE_ACCOUNT_SOURCE_ONLY; APPROVED_TARGETS_NOT_IN_THIS_SOURCE",
        "economic_restoration_proven": False,
        "unfilled_recovery_economic_credit_antal": "0",
        "target_change_evidence": "UNAVAILABLE",
        "next_funded_path_status": "UNAVAILABLE_PENDING_CAPACITY_AND_TARGET_REVIEW",
    }
    for field, section in (
        ("current_factor_capacity", "factor_capacity"),
        ("current_rolling_friction", "rolling_20_session_friction"),
        ("scheduler_coverage", "scheduler_catalysts"),
        ("catalyst_coverage", "scheduler_catalysts"),
        ("portfolio_control_coverage", "factor_capacity"),
    ):
        enriched[field] = {
            "status": review_sections[section]["status"],
            "evidence_as_of": review_sections[section]["evidence_as_of"],
            "source_binding": copy.deepcopy(review_sections[section]["source_binding"]),
            "current_review_complete": False,
            "reason": review_sections[section]["reason"],
        }
    enriched["current_pending_cleanup"] = {
        "status": "UNKNOWN_PENDING_EXACT_LIFECYCLE_REVIEW",
        "as_of": current_as_of,
        "source_binding": native_review["bundle_source_binding"],
        "broker_mutation": False,
    }
    enriched["current_live_audit"] = f"Pinned native exact-account readback {current_as_of}"
    enriched["current_live_reconciliation"] = {
        "as_of": current_as_of,
        "current_five_role_release": copy.deepcopy(enriched["current_five_role_release"]),
        "current_path_governance": copy.deepcopy(enriched["current_path_governance"]),
        "full_history_governance": copy.deepcopy(enriched["full_history_governance"]),
        "native_accounts_sha256": native_review["accounts_sha256"],
        "status": "CURRENT_SOURCE_BOUND_REVIEW_OPEN" if current else "STALE_SOURCE_BOUND_REVIEW_OPEN",
    }
    enriched["transaction_coverage"] = {
        "status": "PINNED_SCHEMA3_WITH_BOUNDED_NATIVE_TRANSACTION_WINDOWS",
        "source_binding": native_review["bundle_source_binding"],
        render_scope_text("__PRIMARY_TENANT___window"): {
            key: facts[1][key] for key in ("transaction_window_start", "transaction_window_end", "transaction_count")
        },
        render_scope_text("__SECONDARY_TENANT___window"): {
            key: facts[0][key] for key in ("transaction_window_start", "transaction_window_end", "transaction_count")
        },
        "complete_20_session_cost_window": False,
        "native_windows_nontruncated": all(row["transaction_chronology_nontruncated"] for row in facts),
        "historical_full_source_parity": five_role_link["validation"]["status"],
    }
    enriched["strategy_audit_coverage"] = {
        "artifact": "PER_ACCOUNT_STRATEGY_AUDIT_COVERAGE",
        "status": "LIVE_REFRESH_VERIFIED_REVIEW_REQUIRED" if current else "STALE_READBACK_REVIEW_REQUIRED",
        "live_refresh_verified": current,
        "broker_mutation": False,
        "trade_authority": False,
        "exact_scopes": copy.deepcopy(EXPECTED_SCOPE),
        "audits": [
            {
                "tenant_session_id": row["tenant_session_id"],
                "account_id": row["account_id"],
                "position_audit": {
                    "row_count": row["facts"]["position_strategy_row_count"],
                    "recorded_count": row["facts"]["position_strategy_recorded_count"],
                    "governance_complete": row["facts"]["position_governance_complete"],
                    "classification_complete": row["facts"]["position_protection_classification_complete"],
                    "zero_sell_material_count": row["facts"]["position_zero_sell_material_count"],
                    "review_required": row["facts"]["recent_fill_review_status"],
                },
                "stop_audit": {
                    "row_count": row["facts"]["stop_strategy_row_count"],
                    "recorded_count": row["facts"]["stop_strategy_recorded_count"],
                    "complete": row["facts"]["stop_strategy_complete"],
                },
                "source_binding": row["source_binding"],
            }
            for row in account_rows
        ],
        "required_action": "Resolve stock-specific protection classifications and recent-fill reviews at the next actual checkpoint",
    }
    enriched["current_four_results"] = {
        "accounting_integrity": {
            "status": "PINNED_STRUCTURAL_PARITY_PASSED_COMPLETION_OPEN",
            "release_id": five_role_link["release_id"],
            "path_blocker_codes": copy.deepcopy(five_role_link["completion_blocker_codes"]),
        },
        "decision_freshness": {
            "status": "UNAVAILABLE",
            "missing_sections": [name for name, row in review_sections.items() if row["status"] != "CURRENT_VERIFIED"],
        },
        "execution_lifecycle": {
            "status": "CURRENT_NATIVE_SNAPSHOT_REVIEW_REQUIRED" if current else "STALE_SNAPSHOT",
            "active_buy_stop_count": sum(int(row["active_buy_stop_count"]) for row in facts),
            "active_sell_stop_count": sum(int(row["active_sell_stop_count"]) for row in facts),
            "raw_failed_order_count": failed,
            "recent_fill_review_count": reviews,
            "unfilled_orders_count_as_fills": False,
        },
        "economic_exposure": {
            "status": "TARGET_UNVERIFIED_OR_UNDERWEIGHT_REVIEW_REQUIRED",
            "under25_rows": len(under25),
            "unfilled_recovery_economic_credit_antal": "0",
            "target_change_evidence": "UNAVAILABLE",
        },
    }
    enriched["freshness_status"] = (
        "CURRENT_PINNED_NATIVE_PARTIAL_REVIEW_GOAL_INCOMPLETE"
        if current else "STALE_PINNED_NATIVE_REQUIRES_NEW_CAPTURE_GOAL_INCOMPLETE"
    )
    enriched["next_required_checks"] = [{
        "at": next_review_at,
        "purpose": "Run the next actual scheduled exact-account governance review; verify venue/session, issuer, targets, factor/capacity, 20-session friction, lifecycle, and outcomes",
        "automatic_surveillance": False,
    }]
    # Inherited Oct 4 blockers can remain in the historical section, never in
    # the current blocker list.  Preserve only blockers from the pinned release.
    pinned_blockers = [
        copy.deepcopy(row)
        for row in enriched.get("completion_blockers", [])
        if isinstance(row, dict)
        and (row.get("id") == "B11" or (row.get("id") == "B9" and row.get("type") != "FULL_HISTORY_CANONICAL_PARITY_GAP"))
    ]
    pinned_blockers.append({
        "id": "B6",
        "type": "CURRENT_PROTECTION_CLASSIFICATION_GAP",
        "item": f"Both native position audits remain governance-incomplete; {zero_sell} material zero-SELL rows and {reviews} recent-fill review items require stock-specific decisions (structural repair count {repairs}).",
        "condition_to_close": "Reconcile every exact holding's protection classification and all new-fill review items with current stop intent, quality, and lifecycle evidence.",
    })
    pinned_blockers.append({
        "id": "B13",
        "type": "CURRENT_REVIEW_EVIDENCE_UNAVAILABLE",
        "item": "Current independent venue/session, approved under-25 targets, factor/capacity, 20-session friction, scheduler/catalyst, and performance outcome reviews are unavailable or unapproved.",
        "condition_to_close": "Bind independently reviewed exact-scope evidence to the pinned native release and pass each domain-specific semantic gate.",
    })
    native_audit_required = (
        "position_strategy_row_count",
        "position_strategy_recorded_count",
        "position_audit_complete",
        "position_protection_repair_required_count",
        "position_protection_classification_complete",
        "position_governance_complete",
        "broker_sell_protected",
        "position_zero_sell_material_count",
        "stop_strategy_row_count",
        "stop_strategy_recorded_count",
        "stop_strategy_complete",
        "recent_fill_review_count",
        "recent_fill_targeted_match_count",
    )
    unavailable_native_facts = sorted({
        key for row in facts for key in native_audit_required if row.get(key) is None
    })
    if unavailable_native_facts:
        pinned_blockers.append({
            "id": "B15",
            "type": "CURRENT_NATIVE_AUDIT_FACTS_UNAVAILABLE",
            "item": "The bound native account sources omit current audit facts: " + ", ".join(unavailable_native_facts),
            "condition_to_close": "Refresh both exact native account bundles with complete position, stop, and recent-fill audit fields; do not infer zero from missing values.",
        })
    if not current:
        pinned_blockers.append({
            "id": "B14",
            "type": "PINNED_NATIVE_SOURCE_STALE",
            "item": "The exact native capture is older than the one-hour current-evidence window.",
            "condition_to_close": "Create and verify a new paired native capture and pinned release; do not restamp the prior source.",
        })
    enriched["completion_blockers"] = pinned_blockers
    requirement_rows = {str(row.get("id")): row for row in enriched.get("requirements", []) if isinstance(row, dict)}
    messages = {
        "R1": ("CURRENT_PINNED_ACCOUNTING_PARITY_WITH_REVIEW_GAPS", "Pinned schema-3 source/lot parity passes, while the bounded Oct 16 native transaction windows do not establish every current economic decision.", "Reconcile current exact decision scope and older raw chronology without treating the recent window as 20 sessions."),
        "R2": ("CURRENT_HOLDINGS_TARGET_UNVERIFIED_FACTOR_CAPACITY_UNAVAILABLE", f"Current native holdings show {below20} positions below SEK 20,000 and {borderline} in the SEK 20,000-25,000 band; approved targets are unverified in this source and full factor/capacity review is unavailable.", "Bind each exact approved target or intentional classification without replacing older approvals; review funding, factors and conditional headroom."),
        "R3": ("CURRENT_BUYBACK_PLANNING_OPEN_ECONOMIC_RESTORATION", "Pinned recovery roles retain exact path blockers; active unfilled BUYs have zero executed-recovery and economic-restoration credit.", "Resolve path blockers through exact filled allocations or explicit approved target changes; do not credit dormant or accepted orders as exposure."),
        "R4": ("CURRENT_NATIVE_PROTECTION_GOVERNANCE_REVIEW_REQUIRED", f"Current native audits show {zero_sell} material zero-SELL positions and {reviews} recent-fill review items; governance completion is false on both accounts even though strategy rows may be recorded.", "Classify stop/profit intent and review newly filled BUY protection with stock-specific evidence."),
        "R5": ("VENUE_ISSUER_SCHEDULER_REVIEW_UNAVAILABLE", "Current venue/session, issuer/catalyst and due scheduler decision evidence was not separately supplied.", "At the next actual checkpoint verify exchange state, publication, due rows, and regular-session evidence; do not claim streak eligibility."),
        "R6": ("CURRENT_AUTHORIZATION_OFF_ACTION_GATES_OPEN", "Final exact-account native readbacks show live authorization OFF for both tenants and paper mode OFF; no order mutation is authorized by this audit.", "Any future order requires a complete immutable exact tuple, scoped preflight, post-readback and authorization revocation."),
        "R7": ("CURRENT_PINNED_SOURCE_PARITY_DECISION_FRESHNESS_OPEN", "Five pinned roles and native source transition are hash bound, but current decision deadlines and contradictions require a separate review.", "Revalidate decisions against current source IDs and elapsed deadlines; never self-renew terminal decisions."),
        "R8": ("PERFORMANCE_OUTCOME_AND_STREAK_UNAVAILABLE", "No current matched-window benchmark, flow-adjusted return, time-below-target or independently verified streak result is supplied; sale cash and unfilled orders are not profit.", "Bind current outcome inputs and pass the streak verifier with --require-complete only after eligible regular-session reviews."),
    }
    for identifier, (status, evidence, remaining) in messages.items():
        if identifier in requirement_rows:
            requirement_rows[identifier]["status"] = status
            requirement_rows[identifier]["evidence"] = evidence
            requirement_rows[identifier]["remaining_proof"] = remaining
    enriched["complete"] = False
    enriched["goal_completion_claim"] = False
    enriched["overall_status"] = "INCOMPLETE_CURRENT_REVIEW_GATES_OPEN"
    return enriched


def _five_role_summary_binding(
    linked_roles: dict[str, dict[str, Any]],
    release_id: str,
    release_dir: Path,
    common_binding: dict[str, Any],
    role: str,
) -> dict[str, Any]:
    metadata = linked_roles[role]
    return {
        "release_id": release_id,
        "release_dir": str(release_dir),
        "role": role,
        "source": str(release_dir / metadata["filename"]),
        "filename": metadata["filename"],
        "raw_sha256": metadata["raw_sha256"],
        "payload_sha256": metadata["payload_sha256"],
        "generation_id": common_binding["generation_id"],
        "native_mcp_generation_id": common_binding["native_mcp_generation_id"],
    }


def _holding_only_exception_metadata(
    live_strategy_audit: dict[str, Any],
    position_registry: dict[str, Any] | None,
) -> dict[str, Any]:
    """Expose metadata that makes acknowledged holding drift reviewable."""

    exceptions = live_strategy_audit.get("reconciliation", {}).get("holding_only_exceptions", [])
    accounts = (position_registry or {}).get("accounts", {})
    entries: list[dict[str, Any]] = []
    for exception in exceptions if isinstance(exceptions, list) else []:
        if not isinstance(exception, dict):
            continue
        tenant = str(exception.get("tenant_session_id") or "").strip()
        account = str(exception.get("account_id") or "").strip()
        orderbook = str(exception.get("orderbook_id") or "").strip()
        position = accounts.get(account, {}).get("positions", {}).get(orderbook, {}) if isinstance(accounts, dict) else {}
        metadata = position.get("audit_exception") if isinstance(position, dict) else None
        if not isinstance(metadata, dict):
            entries.append({
                "tenant_session_id": tenant,
                "account_id": account,
                "orderbook_id": orderbook,
                "metadata_status": "MISSING",
            })
            continue
        entries.append({
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": orderbook,
            "instrument": position.get("instrument") or position.get("broker_instrument"),
            "kind": metadata.get("kind"),
            "owner": metadata.get("owner"),
            "reason": metadata.get("reason"),
            "review_due": metadata.get("review_due"),
            "allowed_mismatches": metadata.get("allowed_mismatches"),
            "rebaseline_authorized": metadata.get("rebaseline_authorized"),
            "metadata_status": "COMPLETE",
        })
    complete = len(entries) == len(exceptions) and all(
        entry.get("metadata_status") == "COMPLETE"
        and bool(entry.get("owner"))
        and bool(entry.get("reason"))
        and bool(entry.get("review_due"))
        and entry.get("allowed_mismatches") == ["holding"]
        and entry.get("rebaseline_authorized") is False
        for entry in entries
    )
    return {
        "status": "COMPLETE" if complete else "INCOMPLETE",
        "expected_count": len(exceptions) if isinstance(exceptions, list) else 0,
        "count": len(entries),
        "entries": entries,
        "required_fields": [
            "owner",
            "reason",
            "review_due",
            "allowed_mismatches=[holding]",
            "rebaseline_authorized=false",
        ],
    }


def latest_audit_path() -> Path:
    paths = sorted((ROOT / "output").glob(AUDIT_GLOB))
    if not paths:
        raise FileNotFoundError("no requirement-level completion audit found")
    return paths[-1]


def latest_dynamic_buyback_path() -> Path:
    paths = sorted((ROOT / "output").glob(DYNAMIC_BUYBACK_GLOB))
    if not paths:
        raise FileNotFoundError("no dated dynamic buyback coverage artifact found")
    return paths[-1]


def latest_sold_marker_remediation_path() -> Path:
    paths = sorted((ROOT / "output").glob(SOLD_MARKER_REMEDIATION_GLOB))
    if not paths:
        raise FileNotFoundError("no dated sold-marker remediation artifact found")
    return paths[-1]


def latest_live_strategy_audit_path() -> Path | None:
    paths = sorted((ROOT / "output").glob(LIVE_STRATEGY_AUDIT_GLOB))
    return paths[-1] if paths else None


def latest_raw_transaction_recovery_path() -> Path | None:
    paths = sorted((ROOT / "output").glob(RAW_TRANSACTION_RECOVERY_GLOB))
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


def _raw_transaction_recovery_is_complete(payload: dict[str, Any]) -> bool:
    accounts = payload.get("accounts", [])
    expected_scopes = {(row["tenant_session_id"], row["account_id"]) for row in EXPECTED_SCOPE}
    actual_scopes = {
        (str(row.get("tenant_session_id")), str(row.get("account_id")))
        for row in accounts
        if isinstance(row, dict)
    }
    return (
        payload.get("artifact") == "PORTFOLIO_RAW_TRANSACTION_RECOVERY"
        and payload.get("status") == "COMPLETE_EXACT_ACCOUNT_RAW_SOURCE_RECAPTURED"
        and actual_scopes == expected_scopes
        and bool(payload.get("verified_raw_row_shape"))
        and all(
            isinstance(row, dict)
            and row.get("exact_account_scope") is True
            and row.get("truncation_risk") is False
            and int(row.get("raw_rows", -1)) == int(row.get("returned_rows", -2))
            for row in accounts
        )
    )


def _atomic_five_role_rows(
    payload: dict[str, Any],
    role: str,
    five_role_link: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return rows only after the pinned publication's semantic parity matches."""

    role_metadata = five_role_link.get("roles", {}).get(role)
    receipt_parity = five_role_link.get("role_semantic_parity", {}).get(role)
    payload_parity = payload.get("normalized_graph_semantic_parity")
    rows = payload.get("rows")
    if (
        not isinstance(role_metadata, dict)
        or not isinstance(receipt_parity, dict)
        or payload_parity != receipt_parity
        or receipt_parity.get("status") != "PASSED"
        or receipt_parity.get("complete_sale_lot_parity") is not True
        or not isinstance(rows, list)
        or not rows
        or any(not isinstance(row, dict) for row in rows)
        or receipt_parity.get("native_row_count") != len(rows)
        or receipt_parity.get("native_rows_sha256") != _payload_sha256(rows)
        or role_metadata.get("payload_sha256") != _payload_sha256(payload)
    ):
        raise ValueError(f"pinned five-role {role} semantic row parity is invalid")
    return rows


def _atomic_row_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
    key = tuple(
        str(row.get(field) or "").strip()
        for field in (
            "tenant_session_id",
            "account_id",
            "orderbook_id",
            "effective_lineage_id",
        )
    )
    if not key[0] or not key[1] or not key[3]:
        raise ValueError("pinned five-role row has an incomplete exact-account key")
    return key  # type: ignore[return-value]


def _current_buyback_link(
    payload: dict[str, Any],
    source: str,
    *,
    five_role_link: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if five_role_link is not None:
        if (
            payload.get("artifact") != "PORTFOLIO_BUYBACK_LIVE_COVERAGE"
            or payload.get("schema_version") != 10
            or source
            != five_role_link.get("summary_bindings", {})
            .get("dynamic", {})
            .get("source")
        ):
            raise ValueError("pinned five-role dynamic role contract is invalid")
        rows = _atomic_five_role_rows(payload, "dynamic", five_role_link)
        keys: set[tuple[str, str, str, str]] = set()
        primary_rows = 0
        secondary_rows = 0
        accounting_open_rows = 0
        economically_unrestored_rows = 0
        accounting_quantity = Decimal("0")
        economic_quantity = Decimal("0")
        active_quantity = Decimal("0")
        for index, row in enumerate(rows):
            key = _atomic_row_key(row)
            if key in keys:
                raise ValueError(f"pinned five-role dynamic duplicate row: {key}")
            keys.add(key)
            if key[:2] == (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")):
                primary_rows += 1
            elif key[:2] == (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")):
                secondary_rows += 1
            else:
                raise ValueError(f"pinned five-role dynamic scope is invalid: {key}")
            lot_ids = row.get("sale_lot_ids")
            open_ids = row.get("open_sale_lot_ids")
            accounting_ids = row.get("accounting_open_sale_lot_ids")
            economic_ids = row.get("economically_unrestored_sale_lot_ids")
            if (
                not isinstance(lot_ids, list)
                or not lot_ids
                or any(not str(value) for value in lot_ids)
                or len(lot_ids) != len(set(lot_ids))
                or not isinstance(open_ids, list)
                or not isinstance(accounting_ids, list)
                or not isinstance(economic_ids, list)
                or open_ids != accounting_ids
                or not set(open_ids).issubset(set(lot_ids))
                or not set(economic_ids).issubset(set(lot_ids))
            ):
                raise ValueError(
                    f"pinned five-role dynamic lot scope is invalid at row {index}"
                )
            accounting = _exact_nonnegative_decimal(
                row.get("accounting_unreserved_quantity_exact"),
                f"pinned dynamic row {index} accounting quantity",
            )
            economic = _exact_nonnegative_decimal(
                row.get("economic_unrestored_quantity_exact"),
                f"pinned dynamic row {index} economic quantity",
            )
            active = _exact_nonnegative_decimal(
                row.get("sale_attributed_active_buy_quantity"),
                f"pinned dynamic row {index} active quantity",
            )
            for field in (
                "current_planning_credit_quantity",
                "current_economic_restoration_credit_quantity",
                "unfilled_active_reservation_economic_credit_quantity",
            ):
                if _exact_nonnegative_decimal(
                    row.get(field), f"pinned dynamic row {index} {field}"
                ) != 0:
                    raise ValueError(
                        f"pinned dynamic row {index} grants forbidden {field}"
                    )
            accounting_open_rows += accounting > 0
            economically_unrestored_rows += economic > 0
            accounting_quantity += accounting
            economic_quantity += economic
            active_quantity += active
        return {
            "artifact": payload.get("artifact"),
            "schema_version": payload.get("schema_version"),
            "source": source,
            "generated_at": payload.get("generated_at") or five_role_link["evaluated_at"],
            "live_state_as_of": five_role_link.get("evaluated_at"),
            "authority": {
                "broker_mutation": False,
                "paper_mutation": False,
                "trade_authority": False,
                "completion_claim": False,
            },
            "broker_mutation_authorized": False,
            "universe_contract": "Pinned schema-2 normalized graph; no fixed historical candidate count.",
            "scope": copy.deepcopy(EXPECTED_SCOPE),
            "live_governance": {
                "sessions_verified": True,
                "authorization_off": copy.deepcopy(
                    five_role_link.get("native_source_generation", {}).get(
                        "authorization_off", {}
                    )
                ),
            },
            "row_count": len(rows),
            "rows": copy.deepcopy(rows),
            "summary": {
                "exact_account_rows": len(rows),
                render_scope_text("__PRIMARY_TENANT___rows"): primary_rows,
                render_scope_text("__SECONDARY_TENANT___rows"): secondary_rows,
                "accounting_open_rows": accounting_open_rows,
                "economically_unrestored_rows": economically_unrestored_rows,
                "accounting_unreserved_quantity_exact": _exact_quantity_text(
                    accounting_quantity
                ),
                "economic_unrestored_quantity_exact": _exact_quantity_text(
                    economic_quantity
                ),
                "sale_attributed_active_buy_quantity_exact": _exact_quantity_text(
                    active_quantity
                ),
            },
            "validation": {
                "status": "PASSED",
                "contract": "PINNED_SCHEMA2_COMPACT_DYNAMIC_ROLE",
                "error_count": 0,
                "errors": [],
            },
        }

    errors = validate_dynamic_live_coverage(payload)
    rows = payload.get("rows", [])
    return {
        "artifact": payload.get("artifact"),
        "schema_version": payload.get("schema_version"),
        "source": source,
        "generated_at": payload.get("generated_at"),
        "live_state_as_of": payload.get("live_state_as_of"),
        "authority": payload.get("authority"),
        "broker_mutation_authorized": payload.get("broker_mutation_authorized"),
        "universe_contract": payload.get("universe_contract"),
        "scope": copy.deepcopy(payload.get("scope", [])),
        "live_governance": copy.deepcopy(payload.get("live_governance", {})),
        "row_count": len(rows) if isinstance(rows, list) else None,
        "summary": copy.deepcopy(payload.get("summary", {})),
        "validation": {
            "status": "PASSED" if not errors else "FAILED",
            "error_count": len(errors),
            "errors": errors,
        },
    }


def _current_sold_marker_recovery_link(
    payload: dict[str, Any],
    source: str,
    current_buyback: dict[str, Any],
    current_buyback_source: str,
    *,
    five_role_link: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if five_role_link is not None:
        if (
            payload.get("artifact") != "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE"
            or payload.get("schema_version") != 6
            or current_buyback.get("artifact")
            != "PORTFOLIO_BUYBACK_LIVE_COVERAGE"
            or current_buyback.get("schema_version") != 10
        ):
            raise ValueError("pinned five-role remediation/dynamic contract is invalid")
        remediation_rows = _atomic_five_role_rows(
            payload, "remediation", five_role_link
        )
        dynamic_rows = _atomic_five_role_rows(
            current_buyback, "dynamic", five_role_link
        )
        dynamic_by_key = {_atomic_row_key(row): row for row in dynamic_rows}
        if len(dynamic_by_key) != len(dynamic_rows):
            raise ValueError("pinned five-role dynamic rows contain duplicate keys")
        reconciliation_rows: list[dict[str, Any]] = []
        remediation_keys: set[tuple[str, str, str, str]] = set()
        total_lots = 0
        open_rows = 0
        economic_rows = 0
        remaining_total = Decimal("0")
        economic_total = Decimal("0")
        planning_credit_total = Decimal("0")
        economic_credit_total = Decimal("0")
        for index, row in enumerate(remediation_rows):
            key = _atomic_row_key(row)
            if key in remediation_keys:
                raise ValueError(f"pinned five-role remediation duplicate row: {key}")
            remediation_keys.add(key)
            dynamic = dynamic_by_key.get(key)
            if dynamic is None:
                raise ValueError(
                    f"pinned five-role dynamic row is missing for remediation: {key}"
                )
            lots = row.get("sale_lots")
            if (
                not isinstance(lots, list)
                or not lots
                or any(not isinstance(lot, dict) for lot in lots)
            ):
                raise ValueError(
                    f"pinned remediation row {index} sale-lot scope is invalid"
                )
            lot_ids: list[str] = []
            aggregates = {
                "normalized_sale_quantity_total": Decimal("0"),
                "later_filled_quantity": Decimal("0"),
                "sale_attributed_active_buy_quantity": Decimal("0"),
                "closed_no_reentry_quantity": Decimal("0"),
                "remaining_open_quantity": Decimal("0"),
                "economic_unrestored_quantity_exact": Decimal("0"),
            }
            lot_fields = {
                "normalized_sale_quantity_total": "sold_quantity",
                "later_filled_quantity": "qualifying_filled_quantity",
                "sale_attributed_active_buy_quantity": "active_recovery_quantity",
                "closed_no_reentry_quantity": "closed_no_reentry_quantity",
                "remaining_open_quantity": "remaining_open_quantity",
                "economic_unrestored_quantity_exact": "economic_unrestored_quantity_exact",
            }
            for lot_index, lot in enumerate(lots):
                lot_id = str(lot.get("sale_lot_id") or "")
                if not lot_id or lot_id in lot_ids:
                    raise ValueError(
                        f"pinned remediation row {index} has a missing or duplicate lot id"
                    )
                lot_ids.append(lot_id)
                values = {
                    field: _exact_nonnegative_decimal(
                        lot.get(field),
                        f"pinned remediation row {index} lot {lot_index} {field}",
                    )
                    for field in lot_fields.values()
                }
                if values["sold_quantity"] != sum(
                    (
                        values["qualifying_filled_quantity"],
                        values["active_recovery_quantity"],
                        values["closed_no_reentry_quantity"],
                        values["remaining_open_quantity"],
                    ),
                    Decimal("0"),
                ):
                    raise ValueError(
                        f"pinned remediation lot quantity parity failed: {lot_id}"
                    )
                for aggregate_field, lot_field in lot_fields.items():
                    aggregates[aggregate_field] += values[lot_field]
            for field, expected in aggregates.items():
                observed = _exact_nonnegative_decimal(
                    row.get(field), f"pinned remediation row {index} {field}"
                )
                if observed != expected:
                    raise ValueError(
                        f"pinned remediation row {index} {field} aggregate differs"
                    )
            if dynamic.get("sale_lot_ids") != lot_ids:
                raise ValueError(
                    f"pinned remediation/dynamic lot order differs for {key}"
                )
            dynamic_checks = {
                "sale_attributed_active_buy_quantity": aggregates[
                    "sale_attributed_active_buy_quantity"
                ],
                "accounting_unreserved_quantity_exact": aggregates[
                    "remaining_open_quantity"
                ],
                "economic_unrestored_quantity_exact": aggregates[
                    "economic_unrestored_quantity_exact"
                ],
            }
            for field, expected in dynamic_checks.items():
                if _exact_nonnegative_decimal(
                    dynamic.get(field), f"pinned dynamic row {index} {field}"
                ) != expected:
                    raise ValueError(
                        f"pinned remediation/dynamic {field} differs for {key}"
                    )
            planning_credit = _exact_nonnegative_decimal(
                row.get("current_planning_credit_quantity"),
                f"pinned remediation row {index} planning credit",
            )
            economic_credit = _exact_nonnegative_decimal(
                row.get("current_economic_restoration_credit_quantity"),
                f"pinned remediation row {index} economic credit",
            )
            if planning_credit != 0 or economic_credit != 0:
                raise ValueError(
                    f"pinned remediation row {index} grants unfilled recovery credit"
                )
            remaining = aggregates["remaining_open_quantity"]
            economic = aggregates["economic_unrestored_quantity_exact"]
            total_lots += len(lots)
            open_rows += remaining > 0
            economic_rows += economic > 0
            remaining_total += remaining
            economic_total += economic
            planning_credit_total += planning_credit
            economic_credit_total += economic_credit
            reconciliation_rows.append(
                {
                    "tenant_session_id": key[0],
                    "account_id": key[1],
                    "orderbook_id": key[2],
                    "recovery_cycle_id": row.get("recovery_cycle_id"),
                    "effective_lineage_id": row.get("effective_lineage_id"),
                    "sale_lot_ids": lot_ids,
                    "dynamic_row_found": True,
                    "remaining_open_quantity_exact": _exact_quantity_text(remaining),
                    "economic_unrestored_quantity_exact": _exact_quantity_text(economic),
                    "sale_attributed_active_buy_quantity_exact": _exact_quantity_text(
                        aggregates["sale_attributed_active_buy_quantity"]
                    ),
                    "current_planning_credit_quantity_exact": "0",
                    "current_economic_restoration_credit_quantity_exact": "0",
                    "recovery_state": (
                        "ATOMIC_CURRENT_OPEN"
                        if remaining > 0 or economic > 0
                        else "ATOMIC_RECONCILED"
                    ),
                    "semantic_parity": "PASSED",
                }
            )
        if remediation_keys != set(dynamic_by_key):
            raise ValueError(
                "pinned five-role remediation/dynamic exact-account row sets differ"
            )
        blocker_codes = list(five_role_link.get("completion_blocker_codes", []))
        summary = {
            "exact_account_rows_with_prior_same_account_sales": len(
                remediation_rows
            ),
            "modeled_sale_lots": total_lots,
            "open_material_rows": open_rows,
            "remaining_open_quantity_across_material_rows_exact": _exact_quantity_text(
                remaining_total
            ),
            "economically_unrestored_rows": economic_rows,
            "economic_unrestored_quantity_exact": _exact_quantity_text(
                economic_total
            ),
            "current_planning_credit_quantity_exact": _exact_quantity_text(
                planning_credit_total
            ),
            "current_economic_restoration_credit_quantity_exact": _exact_quantity_text(
                economic_credit_total
            ),
            "atomic_completion_blocker_count": len(blocker_codes),
            "atomic_completion_blocker_codes": blocker_codes,
            "legacy_strategy_classification": "SUPERSEDED_BY_PINNED_SCHEMA2_PATH_ROLE",
        }
        return {
            "artifact": payload.get("artifact"),
            "schema_version": payload.get("schema_version"),
            "source": source,
            "generated_at": payload.get("generated_at"),
            "verified_at": five_role_link.get("evaluated_at"),
            "path_snapshot_at": five_role_link.get("evaluated_at"),
            "status": "PINNED_SCHEMA2_SEMANTIC_PARITY_PASSED",
            "authority": {
                "trade_authority": False,
                "broker_mutation": False,
                "paper_mutation": False,
            },
            "source_authority": copy.deepcopy(payload.get("authority", {})),
            "sources": copy.deepcopy(payload.get("source_lineage", {})),
            "summary": summary,
            "controls": [
                "Pinned schema-2 normalized-graph semantic parity is authoritative for this compact role.",
                "Unfilled planning and economic-restoration credit remain exactly zero.",
                "Completion blockers remain in the pinned path role and publication receipt.",
            ],
            "row_count": len(remediation_rows),
            "rows": copy.deepcopy(remediation_rows),
            "dynamic_reconciliation": {
                "source": current_buyback_source,
                "generated_at": current_buyback.get("generated_at"),
                "row_count": len(reconciliation_rows),
                "rows": reconciliation_rows,
                "status": "PASSED",
                "contract": "PINNED_SCHEMA2_COMPACT_ROLE_PARITY",
                "error_count": 0,
                "errors": [],
                "accounting_open_row_count": open_rows,
                "accounting_open_quantity_exact": _exact_quantity_text(
                    remaining_total
                ),
                "economically_unrestored_row_count": economic_rows,
                "economic_unrestored_quantity_exact": _exact_quantity_text(
                    economic_total
                ),
            },
        }

    errors = validate_sold_marker_remediation(payload)
    errors.extend(validate_dynamic_against_sold_marker_recovery(current_buyback, payload))
    errors = list(dict.fromkeys(errors))
    reconciliation_rows = sold_marker_dynamic_reconciliation_rows(current_buyback, payload)
    governance_gap_rows = sold_marker_governance_gap_rows(reconciliation_rows)
    governed_open_rows = [
        row
        for row in reconciliation_rows
        if int(row.get("remaining_open_quantity", 0) or 0) > 0
        and not any(
            (
                gap.get("tenant_session_id"),
                gap.get("account_id"),
                gap.get("orderbook_id"),
            )
            == (
                row.get("tenant_session_id"),
                row.get("account_id"),
                row.get("orderbook_id"),
            )
            for gap in governance_gap_rows
        )
    ]
    return {
        "artifact": payload.get("artifact"),
        "schema_version": payload.get("schema_version"),
        "source": source,
        "generated_at": payload.get("generated_at"),
        "verified_at": payload.get("verified_at"),
        "path_snapshot_at": payload.get("path_snapshot_at"),
        "status": payload.get("status"),
        "authority": copy.deepcopy(payload.get("authority", {})),
        "sources": copy.deepcopy(payload.get("sources", [])),
        "summary": copy.deepcopy(payload.get("summary", {})),
        "controls": copy.deepcopy(payload.get("controls", [])),
        "row_count": len(payload.get("rows", [])) if isinstance(payload.get("rows"), list) else None,
        "rows": copy.deepcopy(payload.get("rows", [])),
        "dynamic_reconciliation": {
            "source": current_buyback_source,
            "generated_at": current_buyback.get("generated_at"),
            "row_count": len(payload.get("rows", [])) if isinstance(payload.get("rows"), list) else None,
            "rows": reconciliation_rows,
            "status": "PASSED" if not errors else "FAILED",
            "error_count": len(errors),
            "errors": errors,
            "governance_gap_row_count": len(governance_gap_rows),
            "governance_gap_remaining_quantity": sum(
                int(row.get("remaining_open_quantity", 0) or 0) for row in governance_gap_rows
            ),
            "governed_open_row_count": len(governed_open_rows),
            "governed_open_remaining_quantity": sum(
                int(row.get("remaining_open_quantity", 0) or 0) for row in governed_open_rows
            ),
        },
    }


def _full_history_governance_link(
    canonical: dict[str, Any],
    canonical_source: str,
    dynamic_mirror: dict[str, Any],
    dynamic_mirror_source: str,
    official_close: dict[str, Any],
    official_close_source: str,
    raw_boundary: dict[str, Any],
    raw_boundary_source: str,
) -> dict[str, Any]:
    errors = validate_full_history_canonical(canonical, raw_boundary)
    errors.extend(
        validate_full_dynamic_governance_mirror(
            dynamic_mirror,
            canonical,
            official_close,
        )
    )
    errors = list(dict.fromkeys(errors))
    canonical_summary = canonical.get("summary", {})
    dynamic_summary = dynamic_mirror.get("summary", {})
    official_rows = [
        row for row in official_close.get("rows", []) if isinstance(row, dict)
    ]
    official_states = Counter(str(row.get("state") or "") for row in official_rows)
    mirror_rows = [
        row for row in dynamic_mirror.get("rows", []) if isinstance(row, dict)
    ]
    repair_rows = sum(
        row.get("buyback_coverage_state") == "REPAIR_REQUIRED" for row in mirror_rows
    )
    return {
        "artifact": "PORTFOLIO_FULL_HISTORY_GOVERNANCE_LINK",
        "schema_version": 1,
        "canonical": {
            "artifact": canonical.get("artifact"),
            "source": canonical_source,
            "generated_at": canonical.get("generated_at"),
            "payload_sha256": _payload_sha256(canonical),
            "source_identity_count": canonical_summary.get("source_identity_count"),
            "effective_lineage_count": canonical_summary.get(
                "effective_lineage_count"
            ),
            "immutable_sale_lot_count": canonical_summary.get(
                "immutable_sale_lot_count"
            ),
            "unique_sale_transaction_id_count": canonical_summary.get(
                "unique_sale_transaction_id_count"
            ),
            "open_sale_lot_count": canonical_summary.get("open_sale_lot_count"),
            "open_sale_quantity_exact": canonical_summary.get(
                "open_sale_quantity_exact"
            ),
            "cross_instrument_antal_total_not_economic_metric": canonical_summary.get(
                "cross_instrument_antal_total_not_economic_metric"
            ) is True,
        },
        "dynamic_mirror": {
            "artifact": dynamic_mirror.get("artifact"),
            "source": dynamic_mirror_source,
            "generated_at": dynamic_mirror.get("generated_at"),
            "payload_sha256": _payload_sha256(dynamic_mirror),
            "dynamic_row_count": dynamic_summary.get("dynamic_row_count"),
            "mirrored_effective_lineage_count": dynamic_summary.get(
                "mirrored_effective_lineage_count"
            ),
            "mirrored_source_identity_count": dynamic_summary.get(
                "mirrored_source_identity_count"
            ),
            "mirrored_immutable_sale_lot_count": dynamic_summary.get(
                "mirrored_immutable_sale_lot_count"
            ),
            "repair_required_row_count": repair_rows,
        },
        "official_close": {
            "artifact": official_close.get("artifact_id")
            or official_close.get("artifact"),
            "source": official_close_source,
            "generated_at": official_close.get("generated_at"),
            "payload_sha256": _payload_sha256(official_close),
            "row_count": len(official_rows),
            "state_counts": dict(sorted(official_states.items())),
            "later_rebound_erases_crossing": False,
        },
        "raw_boundary": {
            "artifact": raw_boundary.get("artifact"),
            "source": raw_boundary_source,
            "generated_at": raw_boundary.get("generated_at"),
            "payload_sha256": _payload_sha256(raw_boundary),
            "truncation_risk": raw_boundary.get("current_boundary", {}).get(
                "truncation_risk"
            ),
        },
        "validation": {
            "status": "PASSED" if not errors else "FAILED",
            "error_count": len(errors),
            "errors": errors,
        },
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
        },
        "objective_complete": False,
    }


def _pinned_full_history_governance_link(
    five_role_link: dict[str, Any],
    canonical: dict[str, Any],
    dynamic_mirror: dict[str, Any],
) -> dict[str, Any]:
    """Link schema-3 roles without applying the incompatible legacy row checker."""

    canonical_summary = canonical.get("summary", {})
    mirror_summary = dynamic_mirror.get("summary", {})
    canonical_current_safe = {
        key: copy.deepcopy(value)
        for key, value in canonical_summary.items()
        if not str(key).startswith("post_base_")
    } if isinstance(canonical_summary, dict) else {}
    mirror_current_safe = {
        key: copy.deepcopy(value)
        for key, value in mirror_summary.items()
        if not str(key).startswith("post_base_")
    } if isinstance(mirror_summary, dict) else {}
    return {
        "artifact": "PORTFOLIO_FULL_HISTORY_GOVERNANCE_LINK",
        "schema_version": 2,
        "legacy_schema1_role": "DIAGNOSTIC_ONLY_SUPERSEDED_BY_SCHEMA2",
        "canonical": {
            "artifact": canonical.get("artifact"),
            "schema_version": canonical.get("schema_version"),
            "source": five_role_link["summary_bindings"]["canonical"]["source"],
            "source_binding": copy.deepcopy(five_role_link["summary_bindings"]["canonical"]),
            "payload_sha256": five_role_link["roles"]["canonical"]["payload_sha256"],
            "summary": canonical_current_safe,
            "post_base_metrics_scope": "HISTORICAL_SEED_THROUGH_2026_10_14_NOT_CURRENT",
        },
        "dynamic_mirror": {
            "artifact": dynamic_mirror.get("artifact"),
            "schema_version": dynamic_mirror.get("schema_version"),
            "source": five_role_link["summary_bindings"]["mirror"]["source"],
            "source_binding": copy.deepcopy(five_role_link["summary_bindings"]["mirror"]),
            "payload_sha256": five_role_link["roles"]["mirror"]["payload_sha256"],
            "summary": mirror_current_safe,
            "post_base_metrics_scope": "HISTORICAL_SEED_THROUGH_2026_10_14_NOT_CURRENT",
        },
        "validation": {
            "status": "NOT_APPLICABLE_SCHEMA3",
            "error_count": 0,
            "errors": [],
            "authoritative_validator": "validate_five_role_governance_publication",
            "authoritative_status": five_role_link["validation"]["status"],
        },
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
        },
        "objective_complete": False,
    }


def _path_governance_link(
    payload: dict[str, Any],
    source_binding: dict[str, Any],
) -> dict[str, Any]:
    rows = payload.get("lots")
    if not isinstance(rows, list):
        rows = payload.get("rows")
    rows = rows if isinstance(rows, list) else []
    blockers = payload.get("completion_blocker_codes")
    if not isinstance(blockers, list):
        blockers = [
            str(code)
            for row in rows
            if isinstance(row, dict)
            for code in row.get("blocker_codes", [])
            if str(code)
        ]
    return {
        "artifact": payload.get("artifact"),
        "schema_version": payload.get("schema_version"),
        "source": source_binding["source"],
        "generated_at": payload.get("generated_at"),
        "row_count": len(rows),
        "current_accounting_open_lot_ids": copy.deepcopy(
            payload.get("current_accounting_open_lot_ids", [])
        ),
        "current_economically_unrestored_lot_ids": copy.deepcopy(
            payload.get("current_economically_unrestored_lot_ids", [])
        ),
        "completion_blocker_codes": sorted(set(blockers)),
        "source_binding": copy.deepcopy(source_binding),
        "payload_sha256": source_binding["payload_sha256"],
        "validation": {
            "status": "PASSED" if not blockers else "BLOCKED",
            "error_count": len(blockers),
            "errors": sorted(set(blockers)),
        },
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
        },
    }


def _five_role_current_release_link(
    pinned_release: dict[str, Any],
    publication_root: Path | str,
    *,
    audit_evaluated_at: str | None = None,
) -> dict[str, Any]:
    """Build a compact audit link from one already verified current release.

    The five-role reader resolves ``current`` exactly once and verifies every
    immutable byte/hash before this function is called.  This link deliberately
    retains the common graph/source binding and the lifecycle summaries needed
    by the independent objective validator instead of selecting fresh files by
    glob.
    """

    root = Path(publication_root)
    release_id = str(pinned_release.get("release_id") or "")
    release_dir = Path(str(pinned_release.get("release_dir") or ""))
    receipt = pinned_release.get("receipt")
    loaded_roles = pinned_release.get("roles")
    if not isinstance(receipt, dict) or not isinstance(loaded_roles, dict):
        raise ValueError("pinned five-role release is missing receipt or roles")
    if set(loaded_roles) != set(FIVE_ROLE_TARGETS):
        raise ValueError("pinned five-role release role set is incomplete")
    if not re.fullmatch(r"[0-9a-f]{64}", release_id):
        raise ValueError("pinned five-role release id is invalid")
    if release_dir != root / "releases" / release_id:
        raise ValueError("pinned five-role immutable release directory is invalid")

    current_pointer = root / "current"
    if not current_pointer.is_symlink():
        raise ValueError("five-role publication current pointer is missing")
    pointer_target = Path(os.readlink(current_pointer))
    if pointer_target != Path("releases") / release_id:
        raise ValueError("five-role publication current pointer changed after readback")

    receipt_path = release_dir / "publication.json"
    if not receipt_path.is_file() or receipt_path.is_symlink():
        raise ValueError("five-role publication receipt path is invalid")
    receipt_raw_sha256 = _raw_sha256(receipt_path)
    receipt_payload_sha256 = _payload_sha256(receipt)
    if (
        receipt.get("artifact") != "FULL_GOVERNANCE_ATOMIC_PUBLICATION"
        or receipt.get("schema_version") != 2
        or receipt.get("release_id") != release_id
    ):
        raise ValueError("pinned five-role publication receipt contract is invalid")

    receipt_roles = receipt.get("roles")
    if not isinstance(receipt_roles, dict) or set(receipt_roles) != set(FIVE_ROLE_TARGETS):
        raise ValueError("five-role receipt does not contain the exact role set")
    common_binding = {field: receipt.get(field) for field in FIVE_ROLE_BINDING_FIELDS}
    if (
        not str(common_binding["generation_id"] or "")
        or not str(common_binding["native_mcp_generation_id"] or "")
        or any(
            not re.fullmatch(r"[0-9a-f]{64}", str(common_binding[field] or ""))
            for field in FIVE_ROLE_BINDING_FIELDS
            if field not in {"generation_id", "native_mcp_generation_id"}
        )
    ):
        raise ValueError("five-role receipt common governance binding is invalid")

    linked_roles: dict[str, dict[str, Any]] = {}
    seen_filenames: set[str] = set()
    for role, (expected_artifact, expected_schema) in FIVE_ROLE_TARGETS.items():
        metadata = receipt_roles.get(role)
        role_payload = loaded_roles.get(role)
        if not isinstance(metadata, dict) or not isinstance(role_payload, dict):
            raise ValueError(f"five-role receipt payload is missing: {role}")
        filename = str(metadata.get("filename") or "")
        if (
            not filename
            or Path(filename).name != filename
            or filename in seen_filenames
            or metadata.get("artifact") != expected_artifact
            or metadata.get("schema_version") != expected_schema
            or role_payload.get("artifact") != expected_artifact
            or role_payload.get("schema_version") != expected_schema
            or role_payload.get("governance_binding") != common_binding
            or not re.fullmatch(r"[0-9a-f]{64}", str(metadata.get("raw_sha256") or ""))
            or not re.fullmatch(r"[0-9a-f]{64}", str(metadata.get("payload_sha256") or ""))
            or not re.fullmatch(
                r"[0-9a-f]{64}",
                str(metadata.get("semantic_projection_sha256") or ""),
            )
            or metadata.get("semantic_projection_sha256")
            != role_payload.get("normalized_graph_projection_sha256")
            or metadata.get("payload_sha256") != _payload_sha256(role_payload)
        ):
            raise ValueError(f"five-role receipt metadata or binding is invalid: {role}")
        seen_filenames.add(filename)
        linked_roles[role] = {
            "filename": filename,
            "artifact": expected_artifact,
            "schema_version": expected_schema,
            "raw_sha256": metadata["raw_sha256"],
            "payload_sha256": metadata["payload_sha256"],
            "semantic_projection_sha256": metadata[
                "semantic_projection_sha256"
            ],
            "normalized_graph_projection_sha256": role_payload[
                "normalized_graph_projection_sha256"
            ],
            "governance_binding": copy.deepcopy(common_binding),
        }

    source_bindings = receipt.get("source_bindings")
    source_binding_sha256 = receipt.get("source_binding_sha256")
    if (
        not isinstance(source_bindings, list)
        or not source_bindings
        or source_binding_sha256 != _payload_sha256(source_bindings)
        or source_binding_sha256 != common_binding["pinned_input_set_sha256"]
    ):
        raise ValueError("five-role receipt source binding is invalid")
    current_parity = receipt.get("current_parity")
    terminal_withdrawal = (
        current_parity.get("terminal_withdrawal")
        if isinstance(current_parity, dict)
        else None
    )
    if not isinstance(current_parity, dict) or not isinstance(terminal_withdrawal, dict):
        raise ValueError("five-role receipt lifecycle summaries are missing")

    completion_blocker_codes = receipt.get("completion_blocker_codes")
    if not isinstance(completion_blocker_codes, list):
        raise ValueError("five-role receipt completion blocker codes are invalid")
    authority = receipt.get("authority")
    expected_authority = {
        "trade_authority": False,
        "broker_mutation": False,
        "paper_mutation": False,
        "tracked_repository_mutation": False,
    }
    if authority != expected_authority:
        raise ValueError("five-role receipt authority is invalid")

    semantic_errors = validate_five_role_governance_publication(
        pinned_release,
        expected_release_id=release_id,
    )
    if semantic_errors:
        raise ValueError(
            "five-role semantic publication validation failed: "
            + "; ".join(semantic_errors)
        )
    normalized_graph = pinned_release.get("normalized_graph")
    if not isinstance(normalized_graph, dict):
        normalized_graph = loaded_roles.get("canonical", {}).get(
            "normalized_governance_graph"
        )
    if not isinstance(normalized_graph, dict):
        raise ValueError("five-role normalized governance graph is missing")
    graph_evaluated_text = str(normalized_graph.get("evaluated_at") or "")
    graph_evaluated = _aware_timestamp(
        graph_evaluated_text, "five-role normalized graph evaluated_at"
    )
    if receipt.get("evaluated_at") != graph_evaluated_text:
        raise ValueError("five-role receipt evaluated_at differs from its graph")
    audit_evaluated_text = audit_evaluated_at or graph_evaluated_text
    audit_evaluated = _aware_timestamp(
        audit_evaluated_text, "goal audit evaluated_at"
    )
    if (
        audit_evaluated < graph_evaluated
        or audit_evaluated - graph_evaluated
        > timedelta(seconds=FIVE_ROLE_NATIVE_MAX_AGE_SECONDS)
    ):
        raise ValueError("goal audit is outside the five-role evaluation window")

    publication_evidence = receipt.get("publication_evidence")
    if (
        not isinstance(publication_evidence, dict)
        or receipt.get("publication_evidence_sha256")
        != _payload_sha256(publication_evidence)
    ):
        raise ValueError("five-role publication evidence hash is invalid")
    native_account_bindings = receipt.get("native_mcp_account_bindings")
    if (
        not isinstance(native_account_bindings, list)
        or _payload_sha256(native_account_bindings)
        != common_binding["native_mcp_account_bindings_sha256"]
    ):
        raise ValueError("five-role native account bindings are missing or stale")
    account_binding_scope: set[tuple[str, str]] = set()
    for row in native_account_bindings:
        if not isinstance(row, dict):
            raise ValueError("five-role native account binding is not an object")
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        identity = (str(row.get("binding_role") or ""), str(row.get("path") or ""))
        bound_source = {
            (str(item.get("role") or ""), str(item.get("path") or "")): item
            for item in source_bindings
            if isinstance(item, dict)
        }.get(identity)
        generated = _aware_timestamp(
            row.get("generated_at"), "native account binding generated_at"
        )
        semantic_roles = row.get("semantic_source_roles")
        semantic_bindings = row.get("semantic_source_bindings")
        observed_semantic_roles = [
            str(item.get("semantic_role") or "")
            for item in semantic_bindings or []
            if isinstance(item, dict)
        ]
        semantic_rows_valid = (
            isinstance(semantic_bindings, list)
            and len(semantic_bindings)
            == len(FIVE_ROLE_NATIVE_ACCOUNT_SEMANTIC_ROLES)
            and len(observed_semantic_roles) == len(semantic_bindings)
            and len(set(observed_semantic_roles)) == len(semantic_bindings)
            and set(observed_semantic_roles)
            == set(FIVE_ROLE_NATIVE_ACCOUNT_SEMANTIC_ROLES)
            and all(
                isinstance(item.get("source_index"), int)
                and item.get("source_index") >= 0
                and str(item.get("tool") or "")
                and re.fullmatch(r"[0-9a-f]{64}", str(item.get("args_sha256") or ""))
                and re.fullmatch(
                    r"[0-9a-f]{64}", str(item.get("payload_sha256") or "")
                )
                for item in semantic_bindings
            )
        )
        if (
            scope in account_binding_scope
            or scope not in set(FIVE_ROLE_NATIVE_SCOPE)
            or not isinstance(row.get("source_count"), int)
            or row.get("source_count", 0) <= 0
            or row.get("successful_source_count") != row.get("source_count")
            or row.get("authorization_off") is not True
            or bound_source is None
            or row.get("raw_sha256") != bound_source.get("raw_sha256")
            or row.get("payload_sha256") != bound_source.get("payload_sha256")
            or semantic_roles != list(FIVE_ROLE_NATIVE_ACCOUNT_SEMANTIC_ROLES)
            or not semantic_rows_valid
            or row.get("semantic_source_binding_set_sha256")
            != _payload_sha256(semantic_bindings)
            or generated > graph_evaluated
            or graph_evaluated - generated
            > timedelta(seconds=FIVE_ROLE_NATIVE_MAX_AGE_SECONDS)
        ):
            raise ValueError("five-role native account binding is invalid")
        account_binding_scope.add(scope)
    if account_binding_scope != set(FIVE_ROLE_NATIVE_SCOPE):
        raise ValueError("five-role native account binding scope is incomplete")

    role_semantic_parity = receipt.get("role_semantic_parity")
    if not isinstance(role_semantic_parity, dict) or set(
        role_semantic_parity
    ) != set(FIVE_ROLE_TARGETS):
        raise ValueError("five-role role semantic parity is missing")
    for role, row in role_semantic_parity.items():
        native_rows_digest = (
            row.get("native_rows_sha256") if isinstance(row, dict) else None
        )
        if (
            not isinstance(row, dict)
            or row.get("status") != "PASSED"
            or row.get("complete_sale_lot_parity") is not True
            or row.get("semantic_projection_sha256")
            != linked_roles[role]["semantic_projection_sha256"]
            or not isinstance(row.get("referenced_sale_lot_count"), int)
            or row.get("referenced_sale_lot_count", -1) < 0
            or (
                role != "canonical"
                and not re.fullmatch(
                    r"[0-9a-f]{64}", str(native_rows_digest or "")
                )
            )
            or (
                role == "canonical"
                and native_rows_digest is not None
                and not re.fullmatch(r"[0-9a-f]{64}", str(native_rows_digest))
            )
        ):
            raise ValueError(f"five-role semantic parity failed: {role}")
    native_source_generation = _validate_native_source_generation(
        receipt,
        source_bindings,
        common_binding,
        graph_evaluated,
    )

    graph_preimage = normalized_graph.get("normalized_graph_preimage")
    if not isinstance(graph_preimage, dict):
        raise ValueError("five-role normalized graph preimage is missing")
    source_transition_evidence, source_transition = (
        _five_role_source_transition_link(graph_preimage, current_parity)
    )
    independent_target_build_sources = _five_role_independent_target_build_link(
        graph_preimage, current_parity, source_transition_evidence
    )
    role_projections = normalized_graph.get("role_projections")
    if (
        not isinstance(role_projections, dict)
        or set(role_projections) != set(FIVE_ROLE_TARGETS)
        or _payload_sha256(role_projections)
        != common_binding["role_projection_set_sha256"]
    ):
        raise ValueError("five-role normalized role projection set is missing or stale")
    for role, projection in role_projections.items():
        if (
            not isinstance(projection, dict)
            or projection.get("role") != role
            or projection.get("normalized_graph_sha256")
            != common_binding["normalized_graph_sha256"]
            or projection.get("projection_sha256")
            != linked_roles[role]["semantic_projection_sha256"]
        ):
            raise ValueError(f"five-role normalized role projection is invalid: {role}")
    active_sources = graph_preimage.get("active_recovery_sources")
    if not isinstance(active_sources, list):
        raise ValueError("five-role active unfilled source inventory is missing")
    active_quantity = Decimal("0")
    active_source_ids: list[str] = []
    for row in active_sources:
        if not isinstance(row, dict):
            raise ValueError("five-role active unfilled source is not an object")
        source_id = str(
            row.get("source_id")
            or row.get("active_recovery_source_id")
            or row.get("buy_source_id")
            or ""
        )
        try:
            quantity = Decimal(
                str(
                    row.get("source_quantity_exact")
                    or row.get("quantity_exact")
                    or row.get("quantity_antal")
                    or ""
                )
            )
        except InvalidOperation as exc:
            raise ValueError(
                f"five-role active unfilled source quantity is invalid: {source_id}"
            ) from exc
        if (
            not source_id
            or source_id in active_source_ids
            or quantity <= 0
            or not _exact_zero(
                row.get("economic_restoration_credit_quantity_exact")
            )
            or not _exact_zero(row.get("executed_recovery_credit_quantity_exact"))
        ):
            raise ValueError(
                f"five-role active unfilled source grants credit or is invalid: {source_id}"
            )
        active_source_ids.append(source_id)
        active_quantity += quantity
    active_unfilled = {
        "source_count": len(active_sources),
        "source_quantity_antal": format(active_quantity, "f"),
        "economic_restoration_credit_antal": "0",
        "executed_recovery_credit_antal": "0",
        "all_sources_explicit_zero_credit": True,
        "source_set_sha256": _payload_sha256(active_sources),
        "source_ids_sha256": _payload_sha256(sorted(active_source_ids)),
    }
    if (
        current_parity.get("sold_lot_recovery_source_count")
        != active_unfilled["source_count"]
        or str(current_parity.get("sold_lot_recovery_source_quantity_antal"))
        != active_unfilled["source_quantity_antal"]
        or current_parity.get("active_unfilled_credit_mismatch_count") != 0
        or current_parity.get("component_sha256", {}).get(
            "active_recovery_sources"
        )
        != active_unfilled["source_set_sha256"]
    ):
        raise ValueError("five-role active unfilled source parity is stale")

    summary_bindings = {
        role: _five_role_summary_binding(
            linked_roles,
            release_id,
            release_dir,
            common_binding,
            role,
        )
        for role in FIVE_ROLE_TARGETS
    }

    return {
        "artifact": FIVE_ROLE_ARTIFACT,
        "schema_version": 2,
        "publication_root": str(root),
        "current_pointer": str(current_pointer),
        "release_id": release_id,
        "release_dir": str(release_dir),
        "receipt": {
            "artifact": receipt["artifact"],
            "schema_version": receipt["schema_version"],
            "raw_sha256": receipt_raw_sha256,
            "payload_sha256": receipt_payload_sha256,
            "publication_evidence_sha256": receipt.get(
                "publication_evidence_sha256"
            ),
            "publication_evidence": copy.deepcopy(publication_evidence),
            "source_binding_sha256": source_binding_sha256,
        },
        "governance_binding": common_binding,
        "roles": linked_roles,
        "role_projections": copy.deepcopy(role_projections),
        "summary_bindings": summary_bindings,
        "source_bindings": copy.deepcopy(source_bindings),
        "evaluated_at": graph_evaluated_text,
        "audit_evaluated_at": audit_evaluated_text,
        "native_source_generation": native_source_generation,
        "native_mcp_account_bindings": copy.deepcopy(native_account_bindings),
        "role_semantic_parity": copy.deepcopy(role_semantic_parity),
        "current_parity": copy.deepcopy(current_parity),
        "source_transition_evidence": source_transition_evidence,
        "source_transition": source_transition,
        "active_unfilled_sources": active_unfilled,
        "independent_target_build_sources": independent_target_build_sources,
        "independent_target_build": copy.deepcopy(
            current_parity.get("independent_target_build")
        ),
        "terminal_withdrawal": copy.deepcopy(terminal_withdrawal),
        "structural_status": receipt.get("structural_status"),
        "completion_blocker_codes": copy.deepcopy(completion_blocker_codes),
        "cas_readback": {
            "status": "COMMITTED",
            "current_pointer_resolved_once": True,
            "pointer_release_id": release_id,
            "receipt_and_all_roles_verified": True,
            "source_hashes_rechecked_before_swap": True,
        },
        "validation": {
            "status": "PASSED",
            "semantic_validator": "validate_five_role_governance_publication",
            "error_count": 0,
            "errors": [],
        },
        "authority": copy.deepcopy(authority),
        "objective_complete": False,
    }


def _refresh_r19_live_reconciliation(
    existing: dict[str, Any] | None,
    current_buyback: dict[str, Any],
    current_buyback_source: str,
    sold_marker_recovery: dict[str, Any],
    sold_marker_recovery_source: str,
) -> dict[str, Any]:
    checkpoint = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    dynamic_schema = int(current_buyback.get("schema_version", 0) or 0)
    sold_marker_schema = int(sold_marker_recovery.get("schema_version", 0) or 0)
    summary = sold_marker_recovery.get("summary", {})
    atomic_schema2 = dynamic_schema == 10 and sold_marker_schema == 6
    summary_fields = (
        (
            "exact_account_rows_with_prior_same_account_sales",
            "modeled_sale_lots",
            "open_material_rows",
            "remaining_open_quantity_across_material_rows_exact",
            "economically_unrestored_rows",
            "economic_unrestored_quantity_exact",
            "current_planning_credit_quantity_exact",
            "current_economic_restoration_credit_quantity_exact",
            "atomic_completion_blocker_count",
            "atomic_completion_blocker_codes",
            "legacy_strategy_classification",
        )
        if atomic_schema2
        else (
            "exact_account_rows_with_prior_same_account_sales",
            "modeled_sale_lots",
            "open_material_rows",
            "remaining_open_quantity_across_material_rows",
            "repair_required_missed_path_rows",
            "material_path_open_rows",
            "named_exception_path_review_rows",
            "explicit_no_reentry_rows",
        )
    )
    runtime = checkpoint.get("runtime_version")
    runtime_label = f" runtime {runtime}" if runtime else ""
    checkpoint.update(
        {
            "source": (
                current_buyback_source
                if atomic_schema2
                else (
                    f"Exact-scoped Avanza MCP{runtime_label} plus the approved R19 "
                    f"schema-{dynamic_schema} dynamic buyback, schema-{sold_marker_schema} "
                    "sold-marker remediation, factor/capacity, and rolling-friction artifacts"
                )
            ),
            "dynamic_buyback_source": current_buyback_source,
            "dynamic_buyback_schema_version": dynamic_schema,
            "sold_marker_source": sold_marker_recovery_source,
            "sold_marker_schema_version": sold_marker_schema,
            "sold_marker_summary": {field: summary.get(field) for field in summary_fields},
        }
    )
    return checkpoint


def _live_audit_counts(scopes: list[dict[str, Any]]) -> dict[str, int | None]:
    def count(tool: str, tenant: str, field: str) -> int | None:
        for row in scopes:
            if row.get("tool") == tool and row.get("tenant_session_id") == tenant:
                value = row.get(field)
                return int(value) if isinstance(value, (int, float)) else None
        return None

    return {
        render_scope_text("__PRIMARY_TENANT___positions"): count("avanza_position_strategy_audit", render_scope_text("__PRIMARY_TENANT__"), "row_count"),
        render_scope_text("__PRIMARY_TENANT___planned"): count("avanza_position_strategy_audit", render_scope_text("__PRIMARY_TENANT__"), "planned_count"),
        render_scope_text("__PRIMARY_TENANT___stops"): count("avanza_stoploss_strategy_audit", render_scope_text("__PRIMARY_TENANT__"), "row_count"),
        render_scope_text("__PRIMARY_TENANT___stops_recorded"): count("avanza_stoploss_strategy_audit", render_scope_text("__PRIMARY_TENANT__"), "recorded_count"),
        render_scope_text("__SECONDARY_TENANT___positions"): count("avanza_position_strategy_audit", render_scope_text("__SECONDARY_TENANT__"), "row_count"),
        render_scope_text("__SECONDARY_TENANT___planned"): count("avanza_position_strategy_audit", render_scope_text("__SECONDARY_TENANT__"), "planned_count"),
        render_scope_text("__SECONDARY_TENANT___stops"): count("avanza_stoploss_strategy_audit", render_scope_text("__SECONDARY_TENANT__"), "row_count"),
        render_scope_text("__SECONDARY_TENANT___stops_recorded"): count("avanza_stoploss_strategy_audit", render_scope_text("__SECONDARY_TENANT__"), "recorded_count"),
    }


def enrich(
    audit: dict[str, Any],
    transaction: dict[str, Any],
    scheduler: dict[str, Any] | None = None,
    catalyst: dict[str, Any] | None = None,
    strategy: dict[str, Any] | None = None,
    factor: dict[str, Any] | None = None,
    pending: dict[str, Any] | None = None,
    displacement: dict[str, Any] | None = None,
    risk: dict[str, Any] | None = None,
    buyback: dict[str, Any] | None = None,
    live: dict[str, Any] | None = None,
    buy_governance: dict[str, Any] | None = None,
    forward_kpi: dict[str, Any] | None = None,
    live_strategy_audit: dict[str, Any] | None = None,
    buyback_repair: dict[str, Any] | None = None,
    manual_exit_live_reconciliation: dict[str, Any] | None = None,
    raw_transaction_recovery: dict[str, Any] | None = None,
    position_registry: dict[str, Any] | None = None,
    current_buyback: dict[str, Any] | None = None,
    current_buyback_source: str | None = None,
    *,
    sold_marker_recovery: dict[str, Any] | None = None,
    sold_marker_recovery_source: str | None = None,
    raw_transaction_recovery_source: str | None = None,
    full_history_canonical: dict[str, Any] | None = None,
    full_history_canonical_source: str | None = None,
    full_dynamic_governance_mirror: dict[str, Any] | None = None,
    full_dynamic_governance_mirror_source: str | None = None,
    official_close_reachability: dict[str, Any] | None = None,
    official_close_reachability_source: str | None = None,
    current_raw_boundary: dict[str, Any] | None = None,
    current_raw_boundary_source: str | None = None,
    pinned_five_role_release: dict[str, Any] | None = None,
    five_role_publication_root: Path | str | None = None,
    current_review_evidence: dict[str, Any] | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    # Do not mutate the caller's nested requirement/blocker rows.  The verifier
    # and the build pipeline may enrich the same in-memory payload more than once.
    enriched = copy.deepcopy(audit)
    enriched["generated_at"] = generated_at or datetime.now(ZoneInfo("Europe/Stockholm")).isoformat(timespec="seconds")
    five_role_link: dict[str, Any] | None = None
    if pinned_five_role_release is not None:
        if five_role_publication_root is None:
            raise ValueError(
                "five-role publication root is required with a pinned release"
            )
        five_role_link = _five_role_current_release_link(
            pinned_five_role_release,
            five_role_publication_root,
            audit_evaluated_at=enriched["generated_at"],
        )
        pinned_roles = pinned_five_role_release.get("roles")
        if not isinstance(pinned_roles, dict):
            raise ValueError("pinned five-role role payloads are missing")
        current_buyback = copy.deepcopy(pinned_roles["dynamic"])
        sold_marker_recovery = copy.deepcopy(pinned_roles["remediation"])
        full_history_canonical = copy.deepcopy(pinned_roles["canonical"])
        full_dynamic_governance_mirror = copy.deepcopy(pinned_roles["mirror"])
        current_buyback_source = five_role_link["summary_bindings"]["dynamic"][
            "source"
        ]
        sold_marker_recovery_source = five_role_link["summary_bindings"][
            "remediation"
        ]["source"]
        full_history_canonical_source = five_role_link["summary_bindings"][
            "canonical"
        ]["source"]
        full_dynamic_governance_mirror_source = five_role_link[
            "summary_bindings"
        ]["mirror"]["source"]
    enriched["transaction_coverage"] = {
        "artifact": transaction.get("artifact"),
        "source": "output/PORTFOLIO_TRANSACTION_COVERAGE_AUDIT_20260806.json",
        "status": transaction.get("status"),
        "historical_account_position_rows": transaction.get("validation", {}).get("historical_account_position_rows"),
        "recent_manual_exit_rows": transaction.get("validation", {}).get("recent_manual_exit_rows"),
        "manual_exit_rows": transaction.get("recent_transaction_evidence", {}).get("manual_exit_rows", []),
        "source_raw_rows_available": transaction.get("validation", {}).get("source_raw_rows_available"),
        "same_day_buy_fill_review_status": transaction.get("same_day_buy_fill_review", {}).get("status"),
        "same_day_buy_fill_attribution": transaction.get("validation", {}).get("same_day_buy_fill_attribution"),
        "requires_new_scoped_live_refresh_before_action": transaction.get("validation", {}).get(
            "requires_new_scoped_live_refresh_before_action"
        ),
    }
    raw_transaction_recovery = raw_transaction_recovery or {}
    raw_transaction_verified = _raw_transaction_recovery_is_complete(raw_transaction_recovery)
    if raw_transaction_verified:
        raw_manual_exits = raw_transaction_recovery.get("manual_exit_raw_proof", [])
        enriched["transaction_coverage"].update(
            {
                "source": raw_transaction_recovery_source or "output/PORTFOLIO_RAW_TRANSACTION_RECOVERY.json",
                "status": "EXACT_ACCOUNT_RAW_SOURCE_VERIFIED",
                "recent_manual_exit_rows": len(raw_manual_exits),
                "manual_exit_rows": [
                    {
                        "tenant_session_id": row.get("tenant_session_id"),
                        "account_id": str(row.get("account_id")),
                        "ticker": row.get("ticker"),
                        "orderbook_id": str(row.get("orderbook_id")),
                        "trade_date": row.get("trade_date"),
                        "quantity": row.get("sell_quantity"),
                        "same_day_buy_quantity": row.get("same_day_buy_quantity"),
                        "raw_transaction_id": row.get("raw_transaction_id"),
                        "cancelled": row.get("cancelled"),
                    }
                    for row in raw_manual_exits
                    if isinstance(row, dict)
                ],
                "source_raw_rows_available": True,
                "same_day_buy_fill_review_status": "PROVEN_SCOPED_RECONCILIATION",
                "same_day_buy_fill_attribution": "PROVEN_SCOPED_RECONCILIATION",
                "requires_new_scoped_live_refresh_before_action": False,
                "raw_account_coverage": copy.deepcopy(raw_transaction_recovery.get("accounts", [])),
                "raw_row_shape_verified": bool(raw_transaction_recovery.get("verified_raw_row_shape")),
            }
        )
    manual_exit_live_reconciliation = manual_exit_live_reconciliation or {}
    live_exit_rows = manual_exit_live_reconciliation.get("exits", [])
    if isinstance(live_exit_rows, list):
        enriched["transaction_coverage"]["live_instrument_reconciliation"] = {
            "artifact": manual_exit_live_reconciliation.get("artifact"),
            "source": "output/PORTFOLIO_MANUAL_EXIT_LIVE_RECONCILIATION_20260806_1936.json",
            "as_of": manual_exit_live_reconciliation.get("as_of"),
            "exit_count": len(live_exit_rows),
            "current_holding_readback_complete": all(
                isinstance(row, dict) and row.get("current_holding") == 1
                for row in live_exit_rows
            ),
            "active_order_state_readback_complete": all(
                isinstance(row, dict)
                and "active_buy_quantity" in row
                and "active_sell_quantity" in row
                for row in live_exit_rows
            ),
            "source_raw_rows_available": True if raw_transaction_verified else manual_exit_live_reconciliation.get(
                "transaction_window", {}
            ).get("source_raw_rows_available"),
        }
    scheduler = scheduler or {}
    enriched["scheduler_coverage"] = {
        "artifact": scheduler.get("artifact"),
        "source": "output/PORTFOLIO_SCHEDULER_COVERAGE_AUDIT_20260806.json",
        "status": scheduler.get("status"),
        "active_section_rows": scheduler.get("validation", {}).get("active_section_rows"),
        "canonical_approval_c_rows": scheduler.get("validation", {}).get("canonical_approval_c_rows"),
        "terminal_rows_in_active_section": scheduler.get("validation", {}).get(
            "terminal_rows_in_active_section"
        ),
        "archive_proposal": scheduler.get("archive_proposal", {}),
        "requires_new_scoped_live_refresh_before_action": scheduler.get("freshness", {}).get(
            "requires_new_scoped_live_refresh_before_action"
        ),
    }
    catalyst = catalyst or {}
    enriched["catalyst_coverage"] = {
        "artifact": catalyst.get("artifact"),
        "source": "output/PORTFOLIO_CATALYST_COVERAGE_AUDIT_20260806.json",
        "status": catalyst.get("status"),
        "verified_upcoming_rows": catalyst.get("validation", {}).get("verified_upcoming_rows"),
        "unverified_upcoming_rows": catalyst.get("validation", {}).get("unverified_upcoming_rows"),
        "stale_unverified_rows": catalyst.get("validation", {}).get("stale_unverified_rows"),
        "publication_state_current": catalyst.get("validation", {}).get("publication_state_current"),
        "event_refresh_rows": catalyst.get("validation", {}).get("event_refresh_rows"),
        "technical_refresh_rows": catalyst.get("validation", {}).get("technical_refresh_rows"),
        "technical_lookup_failures": catalyst.get("validation", {}).get("technical_lookup_failures", []),
        "requires_new_scoped_live_refresh_before_action": catalyst.get("freshness", {}).get(
            "requires_new_scoped_live_refresh_before_action"
        ),
    }
    strategy = strategy or {}
    strategy_validation = strategy.get("validation", {})
    strategy_rows = strategy.get("instruments", [])
    top_stop_recovery_rows = sum(
        isinstance(row.get("stop_and_recovery_design"), dict)
        and all(
            str(row["stop_and_recovery_design"].get(field) or "").strip()
            for field in ("current_design", "future_sell_rule", "future_recovery_rule", "gap_halt_limit")
        )
        for row in strategy_rows
        if isinstance(row, dict)
    )
    top_review_schedule_rows = sum(
        isinstance(row.get("next_review_schedule"), dict)
        and bool(str(row["next_review_schedule"].get("date") or "").strip())
        and row["next_review_schedule"].get("timezone") == "Europe/Stockholm"
        for row in strategy_rows
        if isinstance(row, dict)
    )
    account_semantic_rows = 0
    account_stop_recovery_rows = 0
    for row in strategy_rows:
        if not isinstance(row, dict):
            continue
        for account in row.get("accounts", []):
            if not isinstance(account, dict):
                continue
            plan = account.get("semantic_plan")
            if not isinstance(plan, dict):
                continue
            account_semantic_rows += 1
            stop_design = plan.get("stop_and_recovery_design")
            if isinstance(stop_design, dict) and str(stop_design.get("current_design") or "").strip():
                account_stop_recovery_rows += 1
    enriched["strategy_coverage"] = {
        "artifact": "PORTFOLIO_INSTRUMENT_STRATEGY_MASTER",
        "source": "output/PORTFOLIO_INSTRUMENT_STRATEGY_MASTER_20260731.json",
        "unique_instruments": strategy_validation.get("unique_instruments"),
        "account_position_rows": strategy_validation.get("account_position_rows"),
        "exact_account_scope_rows": strategy_validation.get("exact_account_scope_rows"),
        "exact_account_scope_complete": strategy_validation.get("exact_account_scope_complete"),
        "generic_recommendation_rows_remaining": strategy_validation.get("generic_recommendation_rows_remaining"),
        "current_drift_or_error_rows": strategy_validation.get("current_drift_or_error_rows"),
        "top_level_stop_recovery_rows": top_stop_recovery_rows,
        "top_level_review_schedule_rows": top_review_schedule_rows,
        "account_semantic_rows": account_semantic_rows,
        "account_semantic_stop_recovery_rows": account_stop_recovery_rows,
        "dynamic_identity_contract": copy.deepcopy(
            strategy_validation.get("dynamic_identity_contract", {})
        ),
    }
    factor = factor or {}
    factor_validation = factor.get("validation", {})
    pending = pending or {}
    pending_validation = pending.get("validation", {})
    displacement = displacement or {}
    displacement_overlay = displacement.get("current_governance_overlay", {})
    risk = risk or {}
    risk_overlay = risk.get("current_governance_overlay", {})
    buyback = buyback or {}
    buyback_repair = buyback_repair or {}
    live = live or {}
    buy_governance = buy_governance or {}
    forward_kpi = forward_kpi or {}
    buyback_universe = buyback.get("candidate_universe", {})
    buyback_states = buyback.get("coverage_states", {})
    live_validation = live.get("validation", {})
    buy_inventory = buy_governance.get("live_inventory", {})
    buy_classification = buy_governance.get("classification", {})
    live_side_counts = {
        "active_rows": live_validation.get("active_rows"),
        "buy_rows": live_validation.get("buy_rows"),
        "sell_rows": live_validation.get("sell_rows"),
    }
    pending_side_counts = {
        "active_rows": pending_validation.get("active_rows"),
        "buy_rows": pending_validation.get("buy_rows"),
        "sell_rows": pending_validation.get("sell_rows"),
    }
    mismatch = {
        key: (live_side_counts[key] - pending_side_counts[key])
        if isinstance(live_side_counts[key], (int, float))
        and isinstance(pending_side_counts[key], (int, float))
        else None
        for key in live_side_counts
    }
    artifact_reconciliation_status = (
        "BLOCKED_STALE_ARTIFACT_CONTRADICTION"
        if any(value not in (0, None) for value in mismatch.values())
        else "RECONCILED_STAMPED_COUNTS"
    )
    enriched["portfolio_control_coverage"] = {
        "factor": {
            "artifact": "PORTFOLIO_FACTOR_EXPOSURE",
            "source": "output/PORTFOLIO_FACTOR_EXPOSURE_20260731.json",
            "freshness": factor.get("freshness", {}),
            "instrument_rows": len(factor.get("instrument_postfill", [])),
            "unique_instruments": factor_validation.get("unique_instruments"),
            "account_position_rows": factor_validation.get("account_position_rows"),
            "exact_account_scope_rows": factor_validation.get("exact_account_scope_rows"),
        },
        "pending_order": {
            "artifact": "PORTFOLIO_PENDING_ORDER_IMPLEMENTATION",
            "source": "output/PORTFOLIO_PENDING_ORDER_IMPLEMENTATION_20260731.json",
            "freshness": pending.get("freshness", {}),
            "active_rows": pending_validation.get("active_rows"),
            "unique_stop_ids": pending_validation.get("unique_stop_ids"),
            "buy_rows": pending_validation.get("buy_rows"),
            "sell_rows": pending_validation.get("sell_rows"),
            "generic_implementation_rows": pending_validation.get("generic_implementation_rows"),
            "all_strategy_intents_recorded": pending_validation.get("all_strategy_intents_recorded"),
        },
        "displacement": {
            "artifact": "PORTFOLIO_CAPITAL_DISPLACEMENT",
            "source": "output/PORTFOLIO_CAPITAL_DISPLACEMENT_20260731.json",
            "freshness": displacement.get("freshness", {}),
            "rows": len(displacement.get("rows", [])),
            "candidate_before_cancellation_remains_binding": displacement_overlay.get(
                "candidate_before_cancellation_remains_binding"
            ),
        },
        "risk": {
            "artifact": "PORTFOLIO_RISK_GOVERNANCE",
            "source": "output/PORTFOLIO_RISK_GOVERNANCE_20260731.json",
            "freshness": risk.get("freshness", {}),
            "authorization": risk.get("authorization"),
            "hard_churn_brake_active": risk_overlay.get("hard_churn_brake_active"),
            "current_sell_activation": risk_overlay.get("current_sell_activation"),
        },
        "buyback": {
            "artifact": "PORTFOLIO_BUYBACK_DAILY_COVERAGE",
            "source": "output/PORTFOLIO_BUYBACK_DAILY_COVERAGE_20260806.json",
            "role": "HISTORICAL_STAMPED_SNAPSHOT",
            "historical_snapshot": True,
            "freshness": buyback.get("freshness", {}),
            "candidate_rows": buyback_universe.get("count"),
            render_scope_text("__PRIMARY_TENANT___rows"): buyback_universe.get("account_rows", {}).get(render_scope_text("__PRIMARY_TENANT_____PRIMARY_ACCOUNT__")),
            render_scope_text("__SECONDARY_TENANT___rows"): buyback_universe.get("account_rows", {}).get(render_scope_text("__SECONDARY_TENANT_____SECONDARY_ACCOUNT__")),
            "one_share_rows": buyback_universe.get("one_share_rows"),
            "low_sek_rows": buyback_universe.get("low_sek_rows"),
            "without_active_buy_rows": buyback_universe.get("without_active_buy_rows"),
            "ladder_dormant": buyback_states.get("LADDER_DORMANT"),
            "ledger_only": buyback_states.get("LEDGER_ONLY"),
            "ladder_gaps": buyback_states.get("LADDER_GAP"),
            "repair_required": buyback_states.get("REPAIR_REQUIRED"),
            "named_exceptions": buyback_states.get("NAMED_EXCEPTION"),
            "repair_refresh": {
                "artifact": buyback_repair.get("artifact"),
                "source": "output/PORTFOLIO_BUYBACK_REPAIR_REFRESH_20260806.json",
                "as_of": buyback_repair.get("as_of"),
                "design_count": len(buyback_repair.get("designs", [])),
                "scoped_only": buyback_repair.get("purpose") is not None,
                "trade_authority": buyback_repair.get("authority", {}).get("trade_authority"),
                "broker_mutation": buyback_repair.get("authority", {}).get("broker_mutation"),
            },
        },
        "artifact_reconciliation": {
            "artifact": "PORTFOLIO_CONTROL_ARTIFACT_RECONCILIATION",
            "freshness": live.get("freshness", {}),
            "status": artifact_reconciliation_status,
            "live_reconciliation_source": "output/PORTFOLIO_LIVE_RECONCILIATION_20260731_1400.json",
            "pending_order_source": "output/PORTFOLIO_PENDING_ORDER_IMPLEMENTATION_20260731.json",
            "live_reconciliation_counts": live_side_counts,
            "pending_order_counts": pending_side_counts,
            "count_delta_live_minus_pending": mismatch,
            "required_action": (
                render_scope_text("Refresh both exact __PRIMARY_LABEL__/__SECONDARY_LABEL__ accounts and run separate position and stop strategy audits; "
                "do not rebaseline either stamped artifact or authorize a mutation until the discrepancy is resolved.")
            ),
        },
        "buy_governance": {
            "artifact": "PORTFOLIO_ACTIVE_BUY_GOVERNANCE_AUDIT",
            "source": "output/PORTFOLIO_ACTIVE_BUY_GOVERNANCE_AUDIT_20260805.json",
            "freshness": buy_governance.get("freshness", {}),
            "active_buy_rows": buy_inventory.get("active_buy_rows", {}).get("combined"),
            "active_sell_rows": buy_inventory.get("active_sell_rows", {}).get("combined"),
            "active_instrument_groups_excluding_eth": buy_inventory.get("active_instrument_groups_excluding_eth"),
            "fixed_monetary_buy_rows": buy_inventory.get("fixed_monetary_buy_rows"),
            "relative_buy_rows": buy_inventory.get("relative_buy_rows"),
            "validated_ladder_count": buy_classification.get("validated_ladder_count"),
            "relative_child_cap_defects": buy_classification.get("relative_child_cap_defects", []),
            "control_decision": buy_governance.get("control_decision", {}).get("status"),
        },
        "forward_kpi": {
            "artifact": forward_kpi.get("artifact"),
            "source": "output/PORTFOLIO_FORWARD_KPI_COVERAGE_AUDIT_20260806.json",
            "status": forward_kpi.get("status"),
            "scorecard_measure_count": forward_kpi.get("validation", {}).get("scorecard_measure_count"),
            "completed_forward_scorecard_measures": forward_kpi.get("validation", {}).get(
                "completed_forward_scorecard_measures"
            ),
            "forward_outcome_proven": forward_kpi.get("validation", {}).get("forward_outcome_proven"),
            "hard_churn_brake_active": forward_kpi.get("validation", {}).get("hard_churn_brake_active"),
            "freshness": forward_kpi.get("freshness", {}),
        },
    }
    if current_buyback is not None:
        current_buyback_link_source = (
            current_buyback_source or "output/PORTFOLIO_BUYBACK_LIVE_COVERAGE_LATEST.json"
        )
        enriched["current_buyback_coverage"] = _current_buyback_link(
            current_buyback,
            current_buyback_link_source,
            five_role_link=five_role_link,
        )
        enriched["current_live_governance_overlay"] = current_buyback_link_source
        if five_role_link is not None:
            enriched["current_buyback_coverage"]["source_binding"] = copy.deepcopy(
                five_role_link["summary_bindings"]["dynamic"]
            )
            enriched["current_buyback_coverage"]["payload_sha256"] = (
                five_role_link["roles"]["dynamic"]["payload_sha256"]
            )
    if sold_marker_recovery is not None and current_buyback is not None:
        enriched["current_sold_marker_recovery"] = _current_sold_marker_recovery_link(
            sold_marker_recovery,
            sold_marker_recovery_source or "output/PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_LATEST.json",
            current_buyback,
            current_buyback_source or "output/PORTFOLIO_BUYBACK_LIVE_COVERAGE_LATEST.json",
            five_role_link=five_role_link,
        )
        enriched["current_live_reconciliation"] = _refresh_r19_live_reconciliation(
            enriched.get("current_live_reconciliation"),
            enriched["current_buyback_coverage"],
            current_buyback_source or "output/PORTFOLIO_BUYBACK_LIVE_COVERAGE_LATEST.json",
            enriched["current_sold_marker_recovery"],
            sold_marker_recovery_source or "output/PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_LATEST.json",
        )
        if five_role_link is not None:
            enriched["current_sold_marker_recovery"][
                "source_binding"
            ] = copy.deepcopy(five_role_link["summary_bindings"]["remediation"])
            enriched["current_sold_marker_recovery"]["payload_sha256"] = (
                five_role_link["roles"]["remediation"]["payload_sha256"]
            )
    full_governance_inputs = (
        full_history_canonical,
        full_dynamic_governance_mirror,
        official_close_reachability,
        current_raw_boundary,
    )
    if five_role_link is not None:
        assert full_history_canonical is not None
        assert full_dynamic_governance_mirror is not None
        enriched["full_history_governance"] = _pinned_full_history_governance_link(
            five_role_link, full_history_canonical, full_dynamic_governance_mirror
        )
        enriched.setdefault("current_live_reconciliation", {})[
            "full_history_governance"
        ] = copy.deepcopy(enriched["full_history_governance"])
    elif all(isinstance(value, dict) for value in full_governance_inputs):
        assert full_history_canonical is not None
        assert full_dynamic_governance_mirror is not None
        assert official_close_reachability is not None
        assert current_raw_boundary is not None
        enriched["full_history_governance"] = _full_history_governance_link(
            full_history_canonical,
            full_history_canonical_source
            or "output/PORTFOLIO_FULL_HISTORY_CANONICAL_LATEST.json",
            full_dynamic_governance_mirror,
            full_dynamic_governance_mirror_source
            or "output/PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_LATEST.json",
            official_close_reachability,
            official_close_reachability_source
            or "output/PORTFOLIO_OFFICIAL_CLOSE_REACHABILITY_LATEST.json",
            current_raw_boundary,
            current_raw_boundary_source
            or "output/PORTFOLIO_FULL_RAW_BOUNDARY_LATEST.json",
        )
        checkpoint = enriched.setdefault("current_live_reconciliation", {})
        checkpoint["full_history_governance"] = copy.deepcopy(
            enriched["full_history_governance"]
        )
    if five_role_link is not None:
        enriched["current_five_role_release"] = five_role_link
        path_payload = pinned_five_role_release["roles"]["path"]
        enriched["current_path_governance"] = _path_governance_link(
            path_payload,
            five_role_link["summary_bindings"]["path"],
        )
        checkpoint = enriched.setdefault("current_live_reconciliation", {})
        checkpoint["current_five_role_release"] = copy.deepcopy(
            enriched["current_five_role_release"]
        )
        checkpoint["current_path_governance"] = copy.deepcopy(
            enriched["current_path_governance"]
        )
    live_strategy_audit = live_strategy_audit or {}
    live_scopes = live_strategy_audit.get("scopes", [])
    if live_strategy_audit.get("generated_at"):
        enriched["current_live_audit"] = (
            "LIVE_MCP exact-account position and stop audits "
            f"{live_strategy_audit['generated_at']}"
        )
    audit_counts = _live_audit_counts(live_scopes)
    audit_count_summary = (
        render_scope_text(f"__PRIMARY_LABEL__ position {audit_counts[render_scope_text('__PRIMARY_TENANT___positions')]}/{audit_counts[render_scope_text('__PRIMARY_TENANT___planned')]} and stops "
        f"{audit_counts[render_scope_text('__PRIMARY_TENANT___stops')]}/{audit_counts[render_scope_text('__PRIMARY_TENANT___stops_recorded')]}; __SECONDARY_LABEL__ position "
        f"{audit_counts[render_scope_text('__SECONDARY_TENANT___positions')]}/{audit_counts[render_scope_text('__SECONDARY_TENANT___planned')]} and stops "
        f"{audit_counts[render_scope_text('__SECONDARY_TENANT___stops')]}/{audit_counts[render_scope_text('__SECONDARY_TENANT___stops_recorded')]}")
    )
    stop_count_summary = (
        render_scope_text(f"__PRIMARY_LABEL__ {audit_counts[render_scope_text('__PRIMARY_TENANT___stops')]}/{audit_counts[render_scope_text('__PRIMARY_TENANT___stops_recorded')]} and __SECONDARY_LABEL__ "
        f"{audit_counts[render_scope_text('__SECONDARY_TENANT___stops')]}/{audit_counts[render_scope_text('__SECONDARY_TENANT___stops_recorded')]}")
    )
    holding_only_exception_metadata = _holding_only_exception_metadata(live_strategy_audit, position_registry)
    holding_only_exception_count = int(holding_only_exception_metadata.get("count", 0) or 0)
    holding_only_exception_labels = ", ".join(
        f"{entry.get('instrument') or entry.get('orderbook_id')} {entry.get('orderbook_id')}"
        for entry in holding_only_exception_metadata.get("entries", [])
        if isinstance(entry, dict)
    )
    position_audits = {
        str(row.get("tenant_session_id") or ""): row
        for row in live_scopes
        if isinstance(row, dict) and row.get("tool") == "avanza_position_strategy_audit"
    }
    stop_audits = {
        str(row.get("tenant_session_id") or ""): row
        for row in live_scopes
        if isinstance(row, dict) and row.get("tool") == "avanza_stoploss_strategy_audit"
    }
    protection_repair_count = sum(
        int(row.get("protection_repair_required_count", 0) or 0)
        for row in position_audits.values()
    )
    protection_repair_labels = ", ".join(
        f"{tenant}:{orderbook_id}"
        for tenant, row in position_audits.items()
        for orderbook_id in row.get("protection_repair_required_orderbook_ids", [])
    )
    if live_scopes:
        audit_status = "LIVE_REFRESH_VERIFIED_REVIEW_REQUIRED"
        audit_live_refresh_verified = True
        audit_rows = copy.deepcopy(live_scopes)
        for row in audit_rows:
            if row.get("tool") == "avanza_position_strategy_audit":
                row["acknowledged_exception_metadata"] = holding_only_exception_metadata
        audit_action = live_strategy_audit.get("reconciliation", {}).get("next_gate")
    else:
        audit_status = "REQUIRES_NEW_SCOPED_LIVE_REFRESH"
        audit_live_refresh_verified = False
        audit_rows = [
            {
                "tool": tool,
                "tenant_session_id": scope["tenant_session_id"],
                "account_id": scope["account_id"],
                "account": scope["account"],
                "current_run_status": "NOT_RUN_SESSION_UNAVAILABLE",
                "required_result": "RECORDED_WITH_ZERO_RELEVANT_DRIFT_OR_ERROR",
            }
            for tool in ("avanza_position_strategy_audit", "avanza_stoploss_strategy_audit")
            for scope in EXPECTED_SCOPE
        ]
        audit_action = (
            "After the user-controlled bridge refreshes both exact tenants, run each audit separately after refreshing "
            "holdings, stops, and regular orders; reconcile audit_status, gate, stance, next_gate, recommendation, "
            "stop intent, holding drift, stop-exposure drift, open-order drift, and relevant errors."
        )
    enriched["strategy_audit_coverage"] = {
        "artifact": "PER_ACCOUNT_STRATEGY_AUDIT_COVERAGE",
        "status": audit_status,
        "live_refresh_verified": audit_live_refresh_verified,
        "broker_mutation": False,
        "trade_authority": False,
        "exact_scopes": list(EXPECTED_SCOPE),
        "audits": audit_rows,
        "holding_only_exception_metadata": holding_only_exception_metadata,
        "required_action": audit_action,
    }
    if live_scopes:
        control = enriched.setdefault("current_control_state", {})
        for tenant, field in ((render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_TENANT__")), (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_TENANT__"))):
            position = position_audits.get(tenant, {})
            stop = stop_audits.get(tenant, {})
            repairs = int(position.get("protection_repair_required_count", 0) or 0)
            repair_ids = ", ".join(str(value) for value in position.get("protection_repair_required_orderbook_ids", [])) or "none"
            control[field] = (
                f"{position.get('row_count')} positions; {position.get('planned_count')} planned / "
                f"{position.get('recorded_count')} recorded; {position.get('acknowledged_mismatch_count', 0)} acknowledged "
                f"holding-only exception(s); {stop.get('row_count')}/{stop.get('recorded_count')} stop metadata; "
                f"{repairs} protection repair(s) ({repair_ids}); zero unresolved position mismatch and stop/order errors."
            )
        if current_buyback is not None and isinstance(current_buyback.get("rows"), list):
            control["buyback_candidates"] = len(current_buyback["rows"])
    refresh_required = any(
        coverage.get("requires_new_scoped_live_refresh_before_action") is True
        for coverage in (
            enriched["transaction_coverage"],
            enriched["scheduler_coverage"],
            enriched["catalyst_coverage"],
        )
    )
    if refresh_required:
        refresh_gate_names = [
            name
            for name, coverage in (
                ("transaction", enriched["transaction_coverage"]),
                ("scheduler", enriched["scheduler_coverage"]),
                ("catalyst", enriched["catalyst_coverage"]),
            )
            if coverage.get("requires_new_scoped_live_refresh_before_action") is True
        ]
        control = enriched.setdefault("current_control_state", {})
        control["live_state_current"] = bool(live_scopes)
        control["live_refresh_required_before_action"] = True
        if live_scopes:
            control["live_checkpoint_status"] = "CURRENT_SCOPED_LIVE_REFRESH_BUT_OTHER_GATES_OPEN"
            control["live_checkpoint"] = (
                render_scope_text(f"Current read-only MCP refresh verified __PRIMARY_LABEL__ {audit_counts[render_scope_text('__PRIMARY_TENANT___positions')]} positions / "
                f"{audit_counts[render_scope_text('__PRIMARY_TENANT___stops')]} active stops and __SECONDARY_LABEL__ {audit_counts[render_scope_text('__SECONDARY_TENANT___positions')]} "
                f"positions / {audit_counts[render_scope_text('__SECONDARY_TENANT___stops')]} active stops; both exact stop audits are complete, open orders and raw failed "
                "orders are zero, and live authorization is off. "
                f"{', '.join(refresh_gate_names).capitalize()} refresh gates plus forward-outcome, holding-only registry, "
                "and complete-path sold-marker recovery gates remain open.")
            )
        else:
            control["live_checkpoint_status"] = "STAMPED_SNAPSHOT_REQUIRES_NEW_SCOPED_REFRESH"
            control["live_checkpoint"] = (
                "The prior exact-account checkpoint is retained as historical evidence only; "
                "the operator-controlled MCP session is unavailable for a current refresh."
            )
    transaction_status = enriched["transaction_coverage"].get("status")
    transaction_live = transaction_status == "LIVE_SCOPED_REFRESH_RAW_SOURCE_GAP"
    transaction_raw_verified = (
        transaction_status == "EXACT_ACCOUNT_RAW_SOURCE_VERIFIED"
        and enriched["transaction_coverage"].get("source_raw_rows_available") is True
    )
    blockers = [
        row
        for row in enriched.get("completion_blockers", [])
        if row.get("id") not in {"B4", "B5", "B6", "B9", "B11", "B12"}
    ]
    if not transaction_raw_verified:
        blockers.append(
            {
                "id": "B4",
                "type": "TRANSACTION_EVIDENCE_GAP",
                "item": "Historical raw transaction source remains unavailable" if transaction_live else "Historical raw and recent scoped transaction coverage",
                "condition_to_close": (
                    "Restore or recapture the raw transaction source and verify row shape without treating the current normalized live history as raw evidence."
                    if transaction_live
                    else "Restore or recapture the raw transaction source, refresh both exact accounts with a complete date window, "
                    "and attribute every manual-exit date's BUY/SELL rows before any recovery interpretation."
                ),
            }
        )
    enriched["completion_blockers"] = blockers
    full_history_link = enriched.get("full_history_governance", {})
    full_history_validation = full_history_link.get("validation", {})
    if five_role_link is None and full_history_link and full_history_validation.get("status") != "PASSED":
        enriched["completion_blockers"].append(
            {
                "id": "B9",
                "type": "FULL_HISTORY_CANONICAL_PARITY_GAP",
                "item": (
                    "The linked full-history canonical and dynamic mirror fail "
                    f"{int(full_history_validation.get('error_count', 0) or 0)} "
                    "structural validation checks."
                ),
                "condition_to_close": (
                    "Rebuild from the current exact raw boundary and require zero "
                    "source, lineage, lot, allocation, terminal, mirror, and "
                    "official-close parity errors."
                ),
            }
        )
    if int(scheduler.get("validation", {}).get("terminal_rows_in_active_section", 0) or 0) > 0:
        enriched["completion_blockers"].append(
            {
                "id": "B5",
                "type": "SCHEDULER_ARCHIVE_GAP",
                "item": "Terminal rows remain in the Active Schedule section",
                "condition_to_close": "Preserve terminal evidence and move completed/no-action rows to Completed Archive without changing planned actions.",
            }
        )
    enriched["completion_blockers"].append(
        {
            "id": "B6",
            "type": "PER_ACCOUNT_STRATEGY_AUDIT_GAP",
            "item": (
                f"Position audits retain {protection_repair_count} protection repairs and "
                f"{holding_only_exception_count} acknowledged holding-only registry exceptions"
                if live_scopes
                else "Separate position-strategy and stop-loss-strategy audits for both exact tenant/account scopes"
            ),
            "condition_to_close": (
                f"Close the protection repair identities ({protection_repair_labels}) and resolve or formally retain the "
                f"{holding_only_exception_count} holding-only registry exceptions ({holding_only_exception_labels}), then rerun both "
                "exact audits before a clean result. Stop audits are "
                f"already complete at {stop_count_summary} with zero stop/order/raw errors."
                if live_scopes
                else render_scope_text("Refresh both exact tenant sessions, run avanza_position_strategy_audit and avanza_stoploss_strategy_audit "
                "separately for __PRIMARY_LABEL__ __PRIMARY_ACCOUNT__ and __SECONDARY_LABEL__ __SECONDARY_ACCOUNT__, and reconcile every audit result to the strategy "
                "master, stop/order inventory, registries, and current live state.")
            ),
        }
    )
    sold_marker_link = enriched.get("current_sold_marker_recovery", {})
    sold_marker_summary = sold_marker_link.get("summary", {})
    sold_marker_validation = sold_marker_link.get("dynamic_reconciliation", {})
    sold_marker_reconciliation_rows = sold_marker_validation.get("rows", [])
    full_canonical_summary = full_history_link.get("canonical", {})
    full_dynamic_summary = full_history_link.get("dynamic_mirror", {})
    full_history_valid = full_history_validation.get("status") == "PASSED"
    atomic_schema2 = (
        five_role_link is not None
        and sold_marker_link.get("schema_version") == 6
        and enriched.get("current_buyback_coverage", {}).get("schema_version") == 10
    )
    sold_marker_gap_rows = (
        []
        if atomic_schema2
        else sold_marker_governance_gap_rows(sold_marker_reconciliation_rows)
        if isinstance(sold_marker_reconciliation_rows, list)
        else []
    )
    repair_gap_rows = [
        row for row in sold_marker_gap_rows
        if str(row.get("recovery_state") or "").startswith("REPAIR_REQUIRED")
    ]
    partial_gap_rows = [
        row for row in sold_marker_gap_rows
        if str(row.get("recovery_state") or "").startswith("PARTIAL_SOLD_SLICE_RECOVERY")
    ]
    unsupported_gap_rows = [
        row for row in sold_marker_gap_rows
        if row.get("recovery_state") == "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET"
    ]
    invalid_no_reentry_rows = [
        row for row in sold_marker_gap_rows
        if row.get("recovery_state") == "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
    ]
    governed_dormant_rows = [
        row for row in sold_marker_reconciliation_rows
        if row.get("recovery_state") == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
        and not any(
            (
                gap.get("tenant_session_id"),
                gap.get("account_id"),
                gap.get("orderbook_id"),
            )
            == (
                row.get("tenant_session_id"),
                row.get("account_id"),
                row.get("orderbook_id"),
            )
            for gap in sold_marker_gap_rows
        )
    ]
    if sold_marker_link and isinstance(current_buyback, dict):
        buyback_summary = enriched.get("current_buyback_coverage", {}).get(
            "summary", {}
        )
        buyback_state_counts = buyback_summary.get("buyback_coverage_state_counts", {})
        state_order = (
            "REPAIR_REQUIRED",
            "LADDER_GAP",
            "LADDER_DORMANT",
            "LADDER_ACTIVE",
            "LEDGER_ONLY",
            "NAMED_EXCEPTION",
        )
        state_summary = ", ".join(
            f"{int(buyback_state_counts.get(state, 0) or 0)} {state}"
            for state in state_order
            if int(buyback_state_counts.get(state, 0) or 0) > 0
        )
        for requirement in enriched.get("requirements", []):
            if requirement.get("id") != "R3":
                continue
            requirement["status"] = "CURRENT_BUYBACK_COVERAGE_OPEN_OUTCOME"
            requirement["governance_revision"] = (
                "R390_DYNAMIC_FULL_HISTORY"
                if full_history_valid
                else "R19_MIXED_LOT"
            )
            if atomic_schema2:
                blocker_count = int(
                    sold_marker_summary.get("atomic_completion_blocker_count", 0)
                    or 0
                )
                requirement["governance_revision"] = "SCHEMA2_ATOMIC_FIVE_ROLE"
                requirement["evidence"] = (
                    f"The pinned schema-2 publication contains {len(sold_marker_reconciliation_rows)} exact "
                    f"lineage rows and {int(sold_marker_summary.get('modeled_sale_lots', 0) or 0):,} immutable "
                    f"sale lots. {int(sold_marker_summary.get('open_material_rows', 0) or 0)} lineage rows "
                    f"retain {_display_exact_quantity(sold_marker_summary.get('remaining_open_quantity_across_material_rows_exact', '0'))} "
                    f"accounting-open shares and {_display_exact_quantity(sold_marker_summary.get('economic_unrestored_quantity_exact', '0'))} "
                    f"economically unrestored shares. Planning and economic credit for unfilled recovery remain exactly zero. "
                    f"The atomic receipt retains {blocker_count} completion blocker code(s)."
                )
                requirement["remaining_proof"] = (
                    "Resolve the blocker codes in the pinned path/publication roles with exact fills, an explicit target change, "
                    "or other evidence accepted by that atomic contract; compact role rows do not recreate legacy strategy states."
                )
                continue
            requirement["evidence"] = (
                f"The current schema-{int(current_buyback.get('schema_version', 0) or 0)} current-position coverage "
                f"contains {int(buyback_summary.get('exact_account_rows', 0) or 0)} exact rows: {state_summary}. "
                f"The full-history canonical models "
                f"{int(full_canonical_summary.get('source_identity_count', sold_marker_summary.get('exact_account_rows_with_prior_same_account_sales', 0)) or 0)} "
                f"source identities, {int(full_canonical_summary.get('effective_lineage_count', 0) or 0)} effective lineages, and "
                f"{int(full_canonical_summary.get('immutable_sale_lot_count', sold_marker_summary.get('modeled_sale_lots', 0)) or 0):,} immutable sale lots "
                f"across {int(full_dynamic_summary.get('dynamic_row_count', buyback_summary.get('exact_account_rows', 0)) or 0)} dynamic rows; "
                f"{int(sold_marker_summary.get('open_material_rows', 0) or 0)} inner remediation rows totaling "
                f"{int(sold_marker_summary.get('remaining_open_quantity_across_material_rows', 0) or 0):,} shares remain open, "
                f"with {int(sold_marker_summary.get('repair_required_missed_path_rows', 0) or 0)} missed-path repairs, "
                f"{int(sold_marker_summary.get('material_path_open_rows', sold_marker_summary.get('percentage_not_set_open_rows', 0)) or 0)} "
                f"unsupported material gaps, and "
                f"{int(sold_marker_summary.get('named_exception_path_review_rows', 0) or 0)} named-exception reviews. "
                f"R19 and later exact mixed-lot decisions preserve immutable source parity; {len(governed_dormant_rows)} "
                "fully quantified dormant ladder rows are governed review coverage, never broker authority."
            )
            requirement["remaining_proof"] = (
                f"Resolve the {int(sold_marker_summary.get('repair_required_missed_path_rows', 0) or 0)} missed-path repairs, "
                f"{int(sold_marker_summary.get('material_path_open_rows', sold_marker_summary.get('percentage_not_set_open_rows', 0)) or 0)} "
                f"unsupported material gaps, and "
                f"{int(sold_marker_summary.get('named_exception_path_review_rows', 0) or 0)} named-exception reviews only through "
                "qualifying exact-lot recovery, a supported stock-specific ladder, or a valid dated terminal decision; "
                "continue aligned lifecycle observations for fills, missed participation, churn, and higher-price rebuys."
            )
    percentage_not_set_repair_rows = [
        row for row in repair_gap_rows
        if row.get("dynamic_stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET"
    ]
    if percentage_not_set_repair_rows or unsupported_gap_rows or invalid_no_reentry_rows:
        unresolved_percentage_rows = percentage_not_set_repair_rows + unsupported_gap_rows
        unresolved_labels = ", ".join(
            f"{row.get('tenant_session_id')}:{row.get('orderbook_id')}"
            for row in unresolved_percentage_rows
        )
        invalid_no_reentry_labels = ", ".join(
            f"{row.get('tenant_session_id')}:{row.get('orderbook_id')}"
            for row in invalid_no_reentry_rows
        )
        item_parts: list[str] = []
        if unresolved_percentage_rows:
            item_parts.append(
                f"{len(unresolved_percentage_rows)} material sold-marker row(s) remain PERCENTAGE_NOT_SET "
                f"({unresolved_labels})"
            )
        if invalid_no_reentry_rows:
            item_parts.append(
                f"{len(invalid_no_reentry_rows)} no-reentry closure(s) lack current exact-sale evidence "
                f"({invalid_no_reentry_labels})"
            )
        enriched["completion_blockers"].append(
            {
                "id": "B9",
                "type": "BUYBACK_EVIDENCE_GAPS",
                "item": (
                    "; ".join(item_parts)
                    + "; valid dated terminal no-reentry and named-exception rows are excluded"
                ),
                "condition_to_close": (
                    "For each listed material row, either record an individually supported stock-specific vector with exact "
                    "quantity and promotion evidence, or close it through an exact-sale no-reentry decision with matching closed "
                    "quantity, current thesis/event/technical/path evidence, revalidation, expiry, and no newer contradiction."
                ),
            }
        )
    if atomic_schema2 and (
        int(sold_marker_summary.get("atomic_completion_blocker_count", 0) or 0) > 0
        or _exact_nonnegative_decimal(
            sold_marker_summary.get(
                "remaining_open_quantity_across_material_rows_exact", "0"
            ),
            "atomic accounting-open quantity",
        )
        > 0
        or _exact_nonnegative_decimal(
            sold_marker_summary.get("economic_unrestored_quantity_exact", "0"),
            "atomic economic-unrestored quantity",
        )
        > 0
    ):
        enriched["completion_blockers"].append(
            {
                "id": "B11",
                "type": "PINNED_SCHEMA2_RECOVERY_AND_PATH_GAP",
                "item": (
                    f"The pinned atomic release retains {int(sold_marker_summary.get('atomic_completion_blocker_count', 0) or 0)} "
                    f"blocker code(s), {_display_exact_quantity(sold_marker_summary.get('remaining_open_quantity_across_material_rows_exact', '0'))} "
                    f"accounting-open shares, and {_display_exact_quantity(sold_marker_summary.get('economic_unrestored_quantity_exact', '0'))} "
                    "economically unrestored shares."
                ),
                "condition_to_close": (
                    "Resolve the exact blocker codes in the pinned path/publication roles and reduce the exact accounting-open "
                    "and economically unrestored quantities through qualifying fills or an explicit target change."
                ),
            }
        )
    elif sold_marker_validation.get("status") != "PASSED" or sold_marker_gap_rows:
        enriched["completion_blockers"].append(
            {
                "id": "B11",
                "type": "SOLD_MARKER_PATH_RECOVERY_GAP",
                "item": (
                    f"Complete-path sold-marker audit retains {len(repair_gap_rows)} repair row(s), "
                    f"{len(partial_gap_rows)} partial uncovered remainder(s), and {len(unsupported_gap_rows)} unsupported "
                    f"material gap(s), plus {len(invalid_no_reentry_rows)} invalid or expired no-reentry closure(s); "
                    f"{len(governed_dormant_rows)} fully quantified dormant ladder(s) are governed and excluded"
                ),
                "condition_to_close": (
                    "Reconcile the complete authenticated post-sale path to the latest dynamic buyback ledger and live position audit. "
                    "Close every exact open quantity through a qualifying same-sale recovery, an explicit partial decision, a valid "
                    "dated and unexpired exact-sale no-reentry decision, or a supported stock-specific ladder; a rebound or latest "
                    "quote cannot erase a crossed unserved stage."
                ),
            }
        )
    strategy_unique_instruments = int(
        strategy_validation.get("unique_instruments", 0) or 0
    )
    strategy_account_rows = int(
        strategy_validation.get("account_position_rows", 0) or 0
    )
    for row in enriched.get("requirements", []):
        if row.get("id") == "R1":
            if transaction_live or transaction_raw_verified:
                row["evidence"] = _remove_legacy_clauses(
                    row.get("evidence"),
                    (
                        f"Historical summary transaction coverage is separately reconciled to {strategy_account_rows} exact account-position rows, but raw/recent scoped rows remain open.",
                        f"Historical summary transaction coverage is separately reconciled to {strategy_account_rows} exact account-position rows, the five exact manual-exit identities are linked, but raw/recent scoped rows remain open.",
                    ),
                )
            row["evidence"] = _append_once(
                row.get("evidence"),
                (
                    render_scope_text("Exact-account raw BUY/SELL history is recaptured with verified row shape, complete __PRIMARY_LABEL__ and __SECONDARY_LABEL__ windows, and all five manual exits matched to uncancelled SELL rows with zero same-day BUY quantity.")
                    if transaction_raw_verified
                    else
                    f"Historical summary transaction coverage is reconciled to {strategy_account_rows} exact account-position rows, and a current "
                    "scoped live transaction window proves all five manual-exit dates have one SELL and zero related same-day BUY rows; "
                    "the historical raw source remains unavailable."
                    if transaction_live
                    else f"Historical summary transaction coverage is separately reconciled to {strategy_account_rows} exact account-position rows, "
                    "the five exact manual-exit identities are linked, but raw/recent scoped rows remain open."
                ),
            )
            raw_remaining = _remove_legacy_clauses(
                row.get("remaining_proof"),
                (
                    "Complete raw-source recovery, scoped recent transaction refresh, and same-day BUY attribution.",
                    "Complete raw-source recovery and row-shape verification; do not infer raw evidence from normalized history.",
                ),
            )
            if transaction_raw_verified:
                row["remaining_proof"] = raw_remaining
            else:
                row["remaining_proof"] = _append_once(
                    raw_remaining,
                    (
                        "Complete raw-source recovery and row-shape verification; do not infer raw evidence from normalized history."
                        if transaction_live
                        else "Complete raw-source recovery, scoped recent transaction refresh, and same-day BUY attribution."
                    ),
                )
        if row.get("id") == "R5":
            row["evidence"] = _remove_legacy_clauses(
                row.get("evidence"),
                (
                    "The legacy catalyst-coverage snapshot still contains a stale SoundHound WAITING_OFFICIAL_DATE row even though the official August 5 release is now verified elsewhere, so R5 remains fail-closed pending a regenerated current catalyst audit.",
                    "The scheduler contract is validated separately; five terminal rows remain in its active section and are explicitly blocked from silent completion.",
                ),
            )
            row["remaining_proof"] = _remove_legacy_clauses(
                row.get("remaining_proof"),
                (
                    "Regenerate current catalyst coverage so verified publications supersede stale date labels, then continue issuer-first call and regular-session reversal review for every due non-terminal row; refresh quote, spread, technical, factor, capacity, and friction evidence before any proposal.",
                    "Resolve the active/archive ledger gap and complete the next scoped publication/reversal scan.",
                ),
            )
            if int(enriched["scheduler_coverage"].get("terminal_rows_in_active_section", 0) or 0) > 0:
                row["evidence"] = _append_once(
                    row.get("evidence"),
                    "The scheduler contract is validated separately; terminal rows remain in its active section and are explicitly blocked from silent completion.",
                )
                row["remaining_proof"] = _append_once(
                    row.get("remaining_proof"),
                    "Resolve the active/archive ledger gap and complete the next scoped publication/reversal scan.",
                )
            verified_rows = int(enriched["catalyst_coverage"].get("verified_upcoming_rows", 0) or 0)
            unverified_rows = int(enriched["catalyst_coverage"].get("unverified_upcoming_rows", 0) or 0)
            row["evidence"] = _append_once(
                _remove_legacy_clauses(
                    row.get("evidence"),
                    ("Catalyst coverage separately keeps 21 sourced upcoming rows and one SoundHound WAITING_OFFICIAL_DATE row under fail-closed status rules.",),
                ),
                f"Catalyst coverage separately records {verified_rows} verified-upcoming and {unverified_rows} unverified-upcoming rows under publication-aware fail-closed status rules.",
            )
            row["remaining_proof"] = _append_once(
                row.get("remaining_proof"),
                "Complete actual publication/call and regular-session reversal evidence for due rows.",
            )
        if row.get("id") == "R4":
            if live_scopes:
                row["evidence"] = _remove_legacy_clauses(
                    row.get("evidence"),
                    (
                        "Separate per-account position and stop audit calls are represented as a required control, but the current bridge session is unavailable and the four exact audits have not run.",
                    ),
                )
            row["evidence"] = _append_once(
                row.get("evidence"),
                (
                    f"Separate per-account position and stop audits were run after the live refresh: {audit_count_summary}. Stop/order/raw-error drift is "
                    f"zero; position audits retain {protection_repair_count} protection repairs and "
                    f"{holding_only_exception_count} acknowledged holding-only exceptions."
                    if live_scopes
                    else "Separate per-account position and stop audit calls are represented as a required control, but the current bridge session is unavailable and the four exact audits have not run."
                ),
            )
            row["remaining_proof"] = _append_once(
                _remove_legacy_clauses(
                    row.get("remaining_proof"),
                    (
                        "Run and reconcile both audit tools separately for both exact tenant/account scopes after the live refresh.",
                    )
                    if live_scopes
                    else (),
                ),
                (
                    f"Close {protection_repair_count} protection repairs, resolve or formally retain the "
                    f"{holding_only_exception_count} holding-only registry exceptions, then rerun both audits before a clean result."
                    if live_scopes
                    else "Run and reconcile both audit tools separately for both exact tenant/account scopes after the live refresh."
                ),
            )
            if sold_marker_link:
                row["evidence"] = _append_once(
                    row.get("evidence"),
                    (
                        "The latest complete-path sold-marker remediation is linked to the current dynamic buyback ledger; "
                        f"it retains {int(sold_marker_summary.get('repair_required_missed_path_rows', 0) or 0)} missed-path repairs, "
                        f"{int(sold_marker_summary.get('material_path_open_rows', sold_marker_summary.get('percentage_not_set_open_rows', 0)) or 0)} unsupported material gaps, "
                        f"{int(sold_marker_summary.get('partial_sale_attributed_active_rows', 0) or 0)} partial rows, and "
                        f"{len(invalid_no_reentry_rows)} invalid or expired no-reentry closures without allowing a "
                        "rebound to erase them."
                    ),
                )
                row["remaining_proof"] = _append_once(
                    row.get("remaining_proof"),
                    "Close blocker B11 with exact full-path recovery, explicit partial evidence, or a valid dated and "
                    "unexpired exact-sale no-reentry decision; latest-quote status alone is insufficient.",
                )
    if transaction_live or live_scopes:
        for row in enriched.get("requirements", []):
            if row.get("id") == "R1" and transaction_live:
                history_clause = (
                    f"The validated full-history canonical contains {int(full_canonical_summary.get('source_identity_count', 0) or 0)} "
                    f"source identities, {int(full_canonical_summary.get('effective_lineage_count', 0) or 0)} effective lineages, "
                    f"and {int(full_canonical_summary.get('immutable_sale_lot_count', 0) or 0):,} unique immutable sale lots."
                    if full_history_valid
                    else (
                        f"Historical summary transaction coverage is reconciled to {strategy_account_rows} exact account-position rows; "
                        "the historical raw source remains unavailable."
                    )
                )
                row["evidence"] = (
                    f"The strategy master derives {strategy_unique_instruments} unique instruments and "
                    f"{strategy_account_rows} exact account-position rows; the latest policy audit reports zero missing "
                    f"business fields, generic recommendations, and generic next gates. {history_clause} A current scoped "
                    "live transaction window proves all five manual-exit dates have one SELL and zero related same-day BUY rows."
                )
                row["remaining_proof"] = (
                    "Continue dated event and lifecycle review; structural completeness is not a performance claim. "
                    "Complete raw-source recovery and row-shape verification; do not infer raw evidence from normalized history."
                )
            if row.get("id") == "R4" and live_scopes:
                row["evidence"] = (
                    f"Retained-core and 3x full-friction rules remain binding; stop metadata is complete at {stop_count_summary}; no regular open orders, raw failures, or protection gaps were read; the August manual-exit lifecycle remains observation-only. "
                    f"Separate per-account position and stop audits were run after the live refresh: {audit_count_summary}. Stop/order/raw-error drift is zero; "
                    f"position audits retain {protection_repair_count} protection repairs and {holding_only_exception_count} acknowledged holding-only exceptions."
                )
                row["remaining_proof"] = (
                    "Future fills and lifecycle observations are required to prove realized behavior. "
                    f"Close {protection_repair_count} protection repairs, resolve or formally retain the "
                    f"{holding_only_exception_count} holding-only registry exceptions, then rerun both audits before a clean result."
                )
            for field in ("evidence", "remaining_proof"):
                if field in row:
                    row[field] = _canonical_text(row[field]).replace(";;z", "")
    if sold_marker_link:
        for row in enriched.get("requirements", []):
            if row.get("id") != "R4":
                continue
            row["evidence"] = _append_once(
                row.get("evidence"),
                (
                    "The latest complete-path sold-marker remediation is linked to the current dynamic buyback ledger; "
                    f"it retains {int(sold_marker_summary.get('repair_required_missed_path_rows', 0) or 0)} missed-path repairs, "
                    f"{int(sold_marker_summary.get('material_path_open_rows', sold_marker_summary.get('percentage_not_set_open_rows', 0)) or 0)} unsupported material gaps, "
                    f"{int(sold_marker_summary.get('partial_sale_attributed_active_rows', 0) or 0)} partial rows, and "
                    f"{len(invalid_no_reentry_rows)} invalid or expired no-reentry closures without allowing a "
                    "rebound to erase them."
                ),
            )
            row["remaining_proof"] = _append_once(
                row.get("remaining_proof"),
                "Close blocker B11 with exact full-path recovery, explicit partial evidence, or a valid dated and "
                "unexpired exact-sale no-reentry decision; latest-quote status alone is insufficient.",
            )
    if five_role_link is not None:
        return _apply_pinned_current_audit(
            enriched, audit, five_role_link, current_review_evidence
        )
    return enriched


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--publication-root",
        type=Path,
        help=(
            "Schema-2 five-role publication root. When supplied, resolve and "
            "verify current once and bind that immutable release into the audit."
        ),
    )
    parser.add_argument(
        "--current-review-evidence",
        type=Path,
        help=(
            "Optional JSON manifest of separately hash-bound current review "
            "sections. Requires --publication-root; bound context remains "
            "blocked until section-specific semantic review."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write a private dry-run audit to this path instead of replacing the ignored production audit.",
    )
    args = parser.parse_args()
    publication_root = args.publication_root
    if args.current_review_evidence is not None and publication_root is None:
        parser.error("--current-review-evidence requires --publication-root")
    current_review_evidence = None
    if args.current_review_evidence is not None:
        review_path = args.current_review_evidence
        if not review_path.is_absolute():
            review_path = ROOT / review_path
        if review_path.is_symlink() or not review_path.is_file():
            raise ValueError("current review evidence manifest is missing or linked")
        current_review_evidence = json.loads(review_path.read_text(encoding="utf-8"))
    if publication_root is not None and not publication_root.is_absolute():
        publication_root = ROOT / publication_root
    pinned_five_role_release = None
    if publication_root is not None:
        try:
            from scripts.enrich_r17_economic_classification import (
                read_pinned_five_role_governance_release,
            )
        except ModuleNotFoundError:
            from enrich_r17_economic_classification import (  # type: ignore[no-redef]
                read_pinned_five_role_governance_release,
            )

        pinned_five_role_release = read_pinned_five_role_governance_release(
            publication_root
        )
    audit_path = latest_audit_path()
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    output_path = args.output or audit_path
    if not output_path.is_absolute():
        output_path = ROOT / output_path
    if output_path.is_symlink() or not output_path.parent.is_dir():
        raise ValueError("goal audit output path is linked or its parent is missing")
    transaction = json.loads(TRANSACTION.read_text(encoding="utf-8"))
    scheduler = json.loads(SCHEDULER.read_text(encoding="utf-8"))
    catalyst = json.loads(CATALYST.read_text(encoding="utf-8"))
    strategy = json.loads(STRATEGY.read_text(encoding="utf-8"))
    factor = json.loads(FACTOR.read_text(encoding="utf-8"))
    pending = json.loads(PENDING.read_text(encoding="utf-8"))
    displacement = json.loads(DISPLACEMENT.read_text(encoding="utf-8"))
    risk = json.loads(RISK.read_text(encoding="utf-8"))
    buyback = json.loads(BUYBACK.read_text(encoding="utf-8"))
    live = json.loads(LIVE.read_text(encoding="utf-8"))
    buy_governance = json.loads(BUY_GOVERNANCE.read_text(encoding="utf-8"))
    forward_kpi = json.loads(FORWARD_KPI.read_text(encoding="utf-8"))
    buyback_repair = json.loads(BUYBACK_REPAIR.read_text(encoding="utf-8")) if BUYBACK_REPAIR.exists() else {}
    if pinned_five_role_release is not None:
        pinned_roles = pinned_five_role_release["roles"]
        release_dir = Path(pinned_five_role_release["release_dir"])
        receipt_roles = pinned_five_role_release["receipt"]["roles"]
        current_buyback = copy.deepcopy(pinned_roles["dynamic"])
        sold_marker_recovery = copy.deepcopy(pinned_roles["remediation"])
        full_history_canonical = copy.deepcopy(pinned_roles["canonical"])
        full_dynamic_governance_mirror = copy.deepcopy(pinned_roles["mirror"])
        current_buyback_path = release_dir / receipt_roles["dynamic"]["filename"]
        sold_marker_recovery_path = (
            release_dir / receipt_roles["remediation"]["filename"]
        )
        full_history_canonical_path = (
            release_dir / receipt_roles["canonical"]["filename"]
        )
        full_dynamic_governance_mirror_path = (
            release_dir / receipt_roles["mirror"]["filename"]
        )
    else:
        current_buyback_path = latest_dynamic_buyback_path()
        current_buyback = json.loads(
            current_buyback_path.read_text(encoding="utf-8")
        )
        sold_marker_recovery_path = latest_sold_marker_remediation_path()
        sold_marker_recovery = json.loads(
            sold_marker_recovery_path.read_text(encoding="utf-8")
        )
        full_history_canonical_path = latest_full_history_canonical_path()
        full_history_canonical = None
        full_dynamic_governance_mirror_path = None
        if (
            full_history_canonical_path is not None
            and full_history_canonical_path.exists()
        ):
            full_history_canonical = json.loads(
                full_history_canonical_path.read_text(encoding="utf-8")
            )
            full_dynamic_governance_mirror_path = (
                latest_full_dynamic_governance_mirror_path(
                    _payload_sha256(full_history_canonical)
                )
            )
    official_close_reachability_path = latest_official_close_reachability_path()
    current_raw_boundary_path = latest_current_raw_boundary_path()
    required_full_paths = {
        "full-history canonical": full_history_canonical_path,
        "full dynamic governance mirror": full_dynamic_governance_mirror_path,
        "official-close reachability": official_close_reachability_path,
        "current raw boundary": current_raw_boundary_path,
    }
    missing_full_paths = [
        label
        for label, path in required_full_paths.items()
        if path is None or not path.exists()
    ]
    if missing_full_paths:
        raise FileNotFoundError(
            "missing required full-governance artifacts: "
            + ", ".join(missing_full_paths)
        )
    assert full_history_canonical_path is not None
    assert full_dynamic_governance_mirror_path is not None
    assert official_close_reachability_path is not None
    assert current_raw_boundary_path is not None
    assert full_history_canonical is not None
    if pinned_five_role_release is None:
        full_dynamic_governance_mirror = json.loads(
            full_dynamic_governance_mirror_path.read_text(encoding="utf-8")
        )
    official_close_reachability = json.loads(
        official_close_reachability_path.read_text(encoding="utf-8")
    )
    current_raw_boundary = json.loads(
        current_raw_boundary_path.read_text(encoding="utf-8")
    )
    manual_exit_live_reconciliation = json.loads(MANUAL_EXIT_LIVE.read_text(encoding="utf-8")) if MANUAL_EXIT_LIVE.exists() else {}
    raw_transaction_recovery_path = latest_raw_transaction_recovery_path()
    raw_transaction_recovery = (
        json.loads(raw_transaction_recovery_path.read_text(encoding="utf-8"))
        if raw_transaction_recovery_path is not None
        else {}
    )
    live_strategy_audit_path = latest_live_strategy_audit_path()
    live_strategy_audit = (
        json.loads(live_strategy_audit_path.read_text(encoding="utf-8"))
        if live_strategy_audit_path is not None
        else {}
    )
    position_registry = json.loads(POSITION_REGISTRY.read_text(encoding="utf-8")) if POSITION_REGISTRY.exists() else {}
    rendered = (
        json.dumps(
            enrich(
                audit,
                transaction,
                scheduler,
                catalyst,
                strategy,
                factor,
                pending,
                displacement,
                risk,
                buyback,
                live,
                buy_governance,
                forward_kpi,
                live_strategy_audit,
                buyback_repair,
                manual_exit_live_reconciliation,
                raw_transaction_recovery,
                position_registry=position_registry,
                current_buyback=current_buyback,
                current_buyback_source=f"output/{current_buyback_path.name}",
                sold_marker_recovery=sold_marker_recovery,
                sold_marker_recovery_source=f"output/{sold_marker_recovery_path.name}",
                raw_transaction_recovery_source=(
                    f"output/{raw_transaction_recovery_path.name}"
                    if raw_transaction_recovery_path is not None
                    else None
                ),
                full_history_canonical=full_history_canonical,
                full_history_canonical_source=(
                    f"output/{full_history_canonical_path.name}"
                ),
                full_dynamic_governance_mirror=full_dynamic_governance_mirror,
                full_dynamic_governance_mirror_source=(
                    f"output/{full_dynamic_governance_mirror_path.name}"
                ),
                official_close_reachability=official_close_reachability,
                official_close_reachability_source=(
                    f"output/{official_close_reachability_path.name}"
                ),
                current_raw_boundary=current_raw_boundary,
                current_raw_boundary_source=f"output/{current_raw_boundary_path.name}",
                pinned_five_role_release=pinned_five_role_release,
                five_role_publication_root=publication_root,
                current_review_evidence=current_review_evidence,
            ),
            indent=2,
        )
        + "\n"
    )
    if args.output is not None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(output_path, flags, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(rendered)
    else:
        output_path.write_text(rendered, encoding="utf-8")
    print(f"[goal-audit] linked transaction coverage into {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
