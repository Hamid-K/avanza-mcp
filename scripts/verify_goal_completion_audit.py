#!/usr/bin/env python3
"""Validate that the portfolio objective audit cannot claim completion early."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

try:
    from scripts.governance_scope import (
        governance_expectation,
        get_governance_scope,
        pin_governance_scope,
        render_scope_text,
    )
except ModuleNotFoundError:  # Direct script execution resolves sibling modules.
    from governance_scope import (
        governance_expectation,
        get_governance_scope,
        pin_governance_scope,
        render_scope_text,
    )

pin_governance_scope()

try:
    from scripts.enrich_goal_completion_transaction_gate import snapshot_paper_mode_off, transaction_window_current
    from scripts.verify_buyback_ladder_artifact import (
        require_current_release, sold_marker_governance_gap_rows, validate_pinned_sell_assessment,
    )
except ModuleNotFoundError:  # Direct script execution resolves sibling modules.
    from enrich_goal_completion_transaction_gate import snapshot_paper_mode_off, transaction_window_current
    from verify_buyback_ladder_artifact import (
        require_current_release, sold_marker_governance_gap_rows, validate_pinned_sell_assessment,
    )


ROOT = Path(__file__).resolve().parents[1]
AUDIT_GLOB = "PORTFOLIO_REQUIREMENT_LEVEL_COMPLETION_AUDIT_*.json"
DEFAULT_AUDIT_PATH = ROOT / "output" / "PORTFOLIO_REQUIREMENT_LEVEL_COMPLETION_AUDIT_20260806_0256.json"
REQUIRED_REQUIREMENTS = {f"R{index}" for index in range(1, 9)}
TERMINAL_STATUSES = {"COMPLETE", "COMPLETED", "DONE", "CLOSED"}
CURRENT_AUDIT_STATUSES = {"RECORDED", "RECORDED_WITH_ZERO_RELEVANT_DRIFT_OR_ERROR", "PASSED"}
_SCOPE = get_governance_scope()
EXPECTED_MANUAL_EXITS = {
    (
        getattr(_SCOPE, row["account"]).tenant_session_id,
        getattr(_SCOPE, row["account"]).account_id,
        row["ticker"],
    ): row["quantity"]
    for row in governance_expectation("manual_exits")
}
EXPECTED_BUYBACK_SCOPES = {
    (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")),
    (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")),
}
CURRENT_BUYBACK_STATES = {
    "LADDER_ACTIVE",
    "LADDER_DORMANT",
    "LEDGER_ONLY",
    "LADDER_GAP",
    "REPAIR_REQUIRED",
    "NAMED_EXCEPTION",
}
CURRENT_LOW_EXPOSURE_STATES = {
    "BUILD_REVIEW",
    "INTENTIONAL_MARKER_OR_CORE_HOLD",
    "EXIT_OR_NO_REENTRY_REVIEW",
    "NAMED_EXCEPTION",
    "NON_STOP_ELIGIBLE",
    "REPAIR_REQUIRED",
}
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
FIVE_ROLE_NATIVE_SCOPE = {
    (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")),
    (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")),
}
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
CURRENT_REVIEW_SECTIONS = {
    "venue_session",
    "under25_targets",
    "factor_capacity",
    "rolling_20_session_friction",
    "scheduler_catalysts",
    "performance_outcomes",
}
CURRENT_NATIVE_RESULT_ROLES = {
    "LIVE_PORTFOLIO_SNAPSHOT",
    "POSITION_STRATEGY_AUDIT",
    "STOPLOSS_STRATEGY_AUDIT",
    "ONGOING_ORDER_STATE",
    "RAW_OPEN_ORDER_STATE",
    "RAW_FAILED_ORDER_VERIFICATION",
    "RECENT_FILL_PROTECTION",
    "TRANSACTION_CHRONOLOGY",
    "FINAL_AUTHORIZATION_READBACK",
}
CURRENT_NATIVE_FACT_COUNTS = {
    "position_count",
    "unvalued_position_count",
    "below_20000_count",
    "borderline_20000_to_below_25000_count",
    "under_25000_count",
    "active_buy_stop_count",
    "active_sell_stop_count",
    "ongoing_open_order_count",
    "raw_open_order_count",
    "raw_failed_order_count",
    "position_strategy_row_count",
    "position_strategy_recorded_count",
    "position_protection_repair_required_count",
    "position_zero_sell_material_count",
    "stop_strategy_row_count",
    "stop_strategy_recorded_count",
    "recent_fill_targeted_match_count",
    "recent_fill_review_count",
    "transaction_count",
}
CURRENT_NATIVE_OPTIONAL_AUDIT_COUNTS = {
    "position_strategy_row_count",
    "position_strategy_recorded_count",
    "position_protection_repair_required_count",
    "position_zero_sell_material_count",
    "stop_strategy_row_count",
    "stop_strategy_recorded_count",
    "recent_fill_targeted_match_count",
    "recent_fill_review_count",
}
CURRENT_NATIVE_OPTIONAL_AUDIT_FLAGS = {
    "position_audit_complete",
    "position_protection_classification_complete",
    "position_governance_complete",
    "broker_sell_protected",
    "stop_strategy_complete",
}


def latest_audit_path() -> Path:
    """Select the newest dated private audit without trusting a stale filename."""

    candidates = sorted((ROOT / "output").glob(AUDIT_GLOB))
    return candidates[-1] if candidates else DEFAULT_AUDIT_PATH


def _require(condition: bool, message: str, errors: list[str]) -> None:
    if not condition:
        errors.append(message)


def _payload_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8") + b"\n"
    return hashlib.sha256(encoded).hexdigest()


def _aware_timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        observed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if observed.tzinfo is None or observed.utcoffset() is None:
        return None
    return observed


def _five_role_expected_summary_binding(
    payload: dict[str, Any], role: str
) -> dict[str, Any] | None:
    link = payload.get("current_five_role_release")
    if not isinstance(link, dict) or link.get("schema_version") != 2:
        return None
    bindings = link.get("summary_bindings")
    if not isinstance(bindings, dict):
        return None
    row = bindings.get(role)
    return row if isinstance(row, dict) else None


def _validate_summary_binding(
    payload: dict[str, Any],
    row: dict[str, Any],
    role: str,
    errors: list[str],
) -> None:
    expected = _five_role_expected_summary_binding(payload, role)
    _require(expected is not None, f"five-role {role} summary binding is missing", errors)
    if expected is None:
        return
    expected_artifact = FIVE_ROLE_TARGETS[role][0]
    _require(
        row.get("artifact") == expected_artifact,
        f"{role} summary artifact differs from its pinned role",
        errors,
    )
    _require(
        row.get("source_binding") == expected,
        f"{role} summary is not bound to the current five-role release",
        errors,
    )
    _require(
        row.get("source") == expected.get("source")
        and row.get("payload_sha256") == expected.get("payload_sha256"),
        f"{role} summary source or payload digest differs from its pinned role",
        errors,
    )


def _validate_schema2_compact_dynamic_link(
    payload: dict[str, Any],
    current: dict[str, Any],
    errors: list[str],
    *,
    require_clean: bool,
) -> None:
    """Validate the compact schema-10 view derived from the pinned graph."""

    rows = current.get("rows")
    summary = current.get("summary", {})
    validation = current.get("validation", {})
    authority = current.get("authority", {})
    _require(
        current.get("schema_version") == 10,
        "pinned dynamic summary must use compact schema 10",
        errors,
    )
    _require(
        isinstance(rows, list) and bool(rows),
        "pinned compact dynamic rows are missing",
        errors,
    )
    if not isinstance(rows, list):
        return
    keys: set[tuple[str, str, str, str]] = set()
    primary_rows = 0
    secondary_rows = 0
    accounting_rows = 0
    economic_rows = 0
    accounting_total = Decimal("0")
    economic_total = Decimal("0")
    active_total = Decimal("0")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append(f"pinned compact dynamic row {index} is not an object")
            continue
        key = _schema2_atomic_key(row)
        _require(
            key is not None and key not in keys,
            f"pinned compact dynamic row {index} identity is missing or duplicated",
            errors,
        )
        if key is None or key in keys:
            continue
        keys.add(key)
        if key[:2] == (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")):
            primary_rows += 1
        elif key[:2] == (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")):
            secondary_rows += 1
        else:
            errors.append(f"pinned compact dynamic scope is invalid: {key[:2]}")
        lot_ids = row.get("sale_lot_ids")
        open_ids = row.get("open_sale_lot_ids")
        accounting_ids = row.get("accounting_open_sale_lot_ids")
        economic_ids = row.get("economically_unrestored_sale_lot_ids")
        valid_lots = (
            isinstance(lot_ids, list)
            and bool(lot_ids)
            and all(str(value) for value in lot_ids)
            and len(lot_ids) == len(set(lot_ids))
            and isinstance(open_ids, list)
            and isinstance(accounting_ids, list)
            and isinstance(economic_ids, list)
            and open_ids == accounting_ids
            and set(open_ids).issubset(set(lot_ids))
            and set(economic_ids).issubset(set(lot_ids))
        )
        _require(
            valid_lots,
            f"pinned compact dynamic row {index} lot scope is invalid",
            errors,
        )
        accounting = _nonnegative_decimal(
            row.get("accounting_unreserved_quantity_exact")
        )
        economic = _nonnegative_decimal(row.get("economic_unrestored_quantity_exact"))
        active = _nonnegative_decimal(row.get("sale_attributed_active_buy_quantity"))
        _require(
            accounting is not None and economic is not None and active is not None,
            f"pinned compact dynamic row {index} quantity is malformed",
            errors,
        )
        for field in (
            "current_planning_credit_quantity",
            "current_economic_restoration_credit_quantity",
            "unfilled_active_reservation_economic_credit_quantity",
        ):
            _require(
                _nonnegative_decimal(row.get(field)) == 0,
                f"pinned compact dynamic row {index} grants or omits {field}",
                errors,
            )
        if accounting is not None:
            accounting_total += accounting
            accounting_rows += accounting > 0
        if economic is not None:
            economic_total += economic
            economic_rows += economic > 0
        if active is not None:
            active_total += active
    _require(current.get("row_count") == len(rows), "pinned compact dynamic row count mismatch", errors)
    expected_summary = {
        "exact_account_rows": len(rows),
        render_scope_text("__PRIMARY_TENANT___rows"): primary_rows,
        render_scope_text("__SECONDARY_TENANT___rows"): secondary_rows,
        "accounting_open_rows": accounting_rows,
        "economically_unrestored_rows": economic_rows,
        "accounting_unreserved_quantity_exact": _decimal_text(accounting_total),
        "economic_unrestored_quantity_exact": _decimal_text(economic_total),
        "sale_attributed_active_buy_quantity_exact": _decimal_text(active_total),
    }
    _require(summary == expected_summary, "pinned compact dynamic summary is stale", errors)
    _require(
        validation
        == {
            "status": "PASSED",
            "contract": "PINNED_SCHEMA2_COMPACT_DYNAMIC_ROLE",
            "error_count": 0,
            "errors": [],
        },
        "pinned compact dynamic validation did not pass",
        errors,
    )
    _require(
        isinstance(authority, dict)
        and authority.get("broker_mutation") is False
        and authority.get("paper_mutation") is False
        and authority.get("completion_claim") is False,
        "pinned compact dynamic authority is not read-only",
        errors,
    )
    _require(
        current.get("broker_mutation_authorized") is False,
        "pinned compact dynamic broker mutation must be false",
        errors,
    )
    _require(
        current.get("live_governance", {}).get("sessions_verified") is True
        and current.get("live_governance", {}).get("authorization_off")
        == {render_scope_text("__PRIMARY_TENANT__"): True, render_scope_text("__SECONDARY_TENANT__"): True},
        "pinned compact dynamic native session/authorization evidence is incomplete",
        errors,
    )
    if require_clean:
        _require(
            accounting_total == 0 and economic_total == 0,
            "completed goal retains accounting-open or economically unrestored quantities",
            errors,
        )


def _validate_current_buyback_link(
    payload: dict[str, Any],
    errors: list[str],
    *,
    require_clean: bool,
) -> None:
    """Validate the latest variable-size coverage link without fixed counts."""

    current = payload.get("current_buyback_coverage", {})
    summary = current.get("summary", {})
    governance = current.get("live_governance", {})
    validation = current.get("validation", {})
    try:
        schema_version = int(current.get("schema_version", 0) or 0)
    except (TypeError, ValueError):
        schema_version = 0
    _require(
        current.get("artifact") == "PORTFOLIO_BUYBACK_LIVE_COVERAGE",
        "current dynamic buyback coverage link is missing",
        errors,
    )
    schema2_dynamic = _five_role_expected_summary_binding(payload, "dynamic")
    if schema2_dynamic is not None:
        _validate_summary_binding(payload, current, "dynamic", errors)
    else:
        _require(
            "PORTFOLIO_BUYBACK_LIVE_COVERAGE_" in str(current.get("source") or "")
            and "DAILY_COVERAGE_20260806" not in str(current.get("source") or ""),
            "current dynamic buyback source is invalid",
            errors,
        )
    _require(bool(str(current.get("generated_at") or "").strip()), "current dynamic buyback generated_at missing", errors)
    compact_dynamic_contract = (
        validation.get("contract") == "PINNED_SCHEMA2_COMPACT_DYNAMIC_ROLE"
    )
    if (
        schema2_dynamic is not None
        and schema_version == 10
        and compact_dynamic_contract
    ):
        _validate_schema2_compact_dynamic_link(
            payload, current, errors, require_clean=require_clean
        )
        return
    _require(bool(str(current.get("live_state_as_of") or "").strip()), "current dynamic buyback live_state_as_of missing", errors)
    _require(current.get("authority") == "REVIEW_ONLY", "current dynamic buyback must remain review-only", errors)
    _require(current.get("broker_mutation_authorized") is False, "current dynamic buyback broker mutation must be false", errors)
    _require(
        "No fixed historical candidate count" in str(current.get("universe_contract") or ""),
        "current dynamic buyback universe must reject fixed historical counts",
        errors,
    )
    scopes = {
        (str(row.get("tenant_session_id") or ""), str(row.get("account_id") or ""))
        for row in current.get("scope", [])
        if isinstance(row, dict)
    }
    _require(scopes == EXPECTED_BUYBACK_SCOPES, "current dynamic buyback scope is incomplete", errors)
    _require(validation.get("status") == "PASSED", "current dynamic buyback validation did not pass", errors)
    _require(validation.get("error_count") == 0 and validation.get("errors") == [], "current dynamic buyback validation has errors", errors)
    _require(governance.get("sessions_verified") is True, "current dynamic buyback sessions were not verified", errors)
    _require(
        governance.get("authorization_off") == {render_scope_text("__PRIMARY_TENANT__"): True, render_scope_text("__SECONDARY_TENANT__"): True},
        "current dynamic buyback authorization must be off for both tenants",
        errors,
    )
    _require(
        governance.get(render_scope_text("__PRIMARY_TENANT___unresolved_position_drift")) == 0
        and governance.get(render_scope_text("__SECONDARY_TENANT___unresolved_position_drift")) == 0,
        "current dynamic buyback position drift must be zero",
        errors,
    )

    row_count = current.get("row_count")
    valid_row_count = isinstance(row_count, int) and row_count > 0
    _require(valid_row_count, "current dynamic buyback row count is invalid", errors)
    _require(summary.get("exact_account_rows") == row_count, "current dynamic buyback exact row count mismatch", errors)
    primary_rows = summary.get(render_scope_text("__PRIMARY_TENANT___rows"))
    secondary_rows = summary.get(render_scope_text("__SECONDARY_TENANT___rows"))
    _require(
        isinstance(primary_rows, int)
        and isinstance(secondary_rows, int)
        and primary_rows >= 0
        and secondary_rows >= 0
        and primary_rows + secondary_rows == row_count,
        "current dynamic buyback account counts do not reconcile",
        errors,
    )
    for field in ("current_one_share_rows", "below_20000_sek_rows", "full_exit_rows"):
        value = summary.get(field)
        _require(
            valid_row_count and isinstance(value, int) and 0 <= value <= row_count,
            f"current dynamic buyback {field} is invalid",
            errors,
        )
    state_counts = summary.get("buyback_coverage_state_counts", {})
    low_counts = summary.get("low_exposure_decision_counts", {})
    _require(
        isinstance(state_counts, dict)
        and set(state_counts).issubset(CURRENT_BUYBACK_STATES)
        and all(isinstance(value, int) and value >= 0 for value in state_counts.values())
        and sum(state_counts.values()) == row_count,
        "current dynamic buyback state counts do not reconcile",
        errors,
    )
    _require(
        isinstance(low_counts, dict)
        and set(low_counts).issubset(CURRENT_LOW_EXPOSURE_STATES)
        and all(isinstance(value, int) and value >= 0 for value in low_counts.values())
        and sum(low_counts.values()) == row_count,
        "current dynamic low-exposure counts do not reconcile",
        errors,
    )
    supported = summary.get("percentage_ladders_with_supported_stages")
    percentage_not_set = summary.get("percentage_not_set_rows")
    _require(
        isinstance(supported, int)
        and isinstance(percentage_not_set, int)
        and supported + percentage_not_set == row_count,
        "current dynamic percentage coverage does not reconcile",
        errors,
    )
    pending_cleanup = summary.get("pending_r6a_cleanup_rows")
    _require(isinstance(pending_cleanup, int) and pending_cleanup >= 0, "current dynamic cleanup count is invalid", errors)
    hold_statuses: dict[str, Any] = {}
    if schema_version >= 9:
        hold_required = summary.get("small_hold_revalidation_required_rows")
        hold_statuses = summary.get("small_hold_revalidation_status_counts", {})
        expected_statuses = {"CURRENT", "EXPIRED", "MISSING", "INVALID"}
        _require(
            isinstance(hold_required, int) and 0 <= hold_required <= row_count,
            "current dynamic small-hold revalidation count is invalid",
            errors,
        )
        _require(
            isinstance(hold_statuses, dict)
            and set(hold_statuses).issubset(expected_statuses)
            and all(isinstance(value, int) and value >= 0 for value in hold_statuses.values())
            and isinstance(hold_required, int)
            and sum(hold_statuses.values()) == hold_required,
            "current dynamic small-hold revalidation statuses do not reconcile",
            errors,
        )
    if require_clean:
        _require(
            schema_version >= 9,
            "completed goal lacks the structured five-session small-hold revalidation contract",
            errors,
        )
        _require(state_counts.get("REPAIR_REQUIRED", 0) == 0, "completed goal retains buyback REPAIR_REQUIRED rows", errors)
        _require(low_counts.get("REPAIR_REQUIRED", 0) == 0, "completed goal retains low-exposure REPAIR_REQUIRED rows", errors)
        _require(pending_cleanup == 0, "completed goal retains pending buyback cleanup rows", errors)
        if schema_version >= 9 and isinstance(hold_statuses, dict):
            _require(
                sum(
                    int(hold_statuses.get(status, 0) or 0)
                    for status in ("EXPIRED", "MISSING", "INVALID")
                )
                == 0,
                "completed goal retains stale or invalid small-hold revalidation rows",
                errors,
            )


def _artifact_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _is_nonnegative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_positive_int(value: Any) -> bool:
    return _is_nonnegative_int(value) and value > 0


def _is_sha256(value: Any) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _is_nonnegative_decimal(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return False
    return parsed.is_finite() and parsed >= 0


def _nonnegative_decimal(value: Any) -> Decimal | None:
    if not _is_nonnegative_decimal(value):
        return None
    return Decimal(str(value))


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


def _schema2_atomic_key(row: dict[str, Any]) -> tuple[str, str, str, str] | None:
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
        return None
    return key  # type: ignore[return-value]


def _validate_strategy_count_parity(
    payload: dict[str, Any],
    errors: list[str],
) -> tuple[int | None, int | None]:
    """Validate strategy coverage from its current row-derived identity contract."""

    strategy = payload.get("strategy_coverage", {})
    _require(
        strategy.get("artifact") == "PORTFOLIO_INSTRUMENT_STRATEGY_MASTER",
        "strategy coverage link is missing",
        errors,
    )
    instrument_count = strategy.get("unique_instruments")
    account_count = strategy.get("account_position_rows")
    valid_instruments = _is_positive_int(instrument_count)
    valid_accounts = _is_positive_int(account_count)
    _require(valid_instruments, "strategy instrument count must be a positive row-derived integer", errors)
    _require(valid_accounts, "strategy account-position count must be a positive row-derived integer", errors)
    _require(
        valid_accounts and strategy.get("exact_account_scope_rows") == account_count,
        "strategy exact-account scope count must equal the account-position count",
        errors,
    )
    _require(strategy.get("exact_account_scope_complete") is True, "strategy exact scope must be complete", errors)
    _require(
        valid_instruments and strategy.get("top_level_stop_recovery_rows") == instrument_count,
        "strategy stop/recovery coverage must equal the current instrument count",
        errors,
    )
    _require(
        valid_instruments and strategy.get("top_level_review_schedule_rows") == instrument_count,
        "strategy review-schedule coverage must equal the current instrument count",
        errors,
    )
    _require(
        valid_accounts and strategy.get("account_semantic_rows") == account_count,
        "strategy semantic coverage must equal the current account-position count",
        errors,
    )
    _require(
        valid_accounts and strategy.get("account_semantic_stop_recovery_rows") == account_count,
        "account stop/recovery coverage must equal the current account-position count",
        errors,
    )
    identity = strategy.get("dynamic_identity_contract", {})
    _require(identity.get("schema_version") == 1, "strategy dynamic identity contract is missing", errors)
    _require(
        valid_instruments and identity.get("instrument_count") == instrument_count,
        "strategy dynamic instrument count does not reconcile",
        errors,
    )
    _require(
        valid_accounts and identity.get("account_position_count") == account_count,
        "strategy dynamic account-position count does not reconcile",
        errors,
    )
    _require(
        _is_sha256(identity.get("instrument_identity_sha256")),
        "strategy instrument identity digest is invalid",
        errors,
    )
    _require(
        _is_sha256(identity.get("account_position_identity_sha256")),
        "strategy account-position identity digest is invalid",
        errors,
    )
    _require(
        identity.get("objective_audit_identity_parity") is True,
        "strategy identities do not prove objective-audit parity",
        errors,
    )
    return (
        int(instrument_count) if valid_instruments else None,
        int(account_count) if valid_accounts else None,
    )


def _validate_factor_strategy_parity(
    payload: dict[str, Any],
    errors: list[str],
    instrument_count: int | None,
    account_count: int | None,
) -> None:
    factor = payload.get("portfolio_control_coverage", {}).get("factor", {})
    _require(factor.get("artifact") == "PORTFOLIO_FACTOR_EXPOSURE", "factor coverage link is missing", errors)
    _require(
        instrument_count is not None
        and factor.get("instrument_rows") == instrument_count
        and factor.get("unique_instruments") == instrument_count,
        "factor coverage instrument counts must equal the current strategy universe",
        errors,
    )
    _require(
        account_count is not None and factor.get("account_position_rows") == account_count,
        "factor coverage account-position count must equal the current strategy universe",
        errors,
    )
    _require(
        account_count is not None and factor.get("exact_account_scope_rows") == account_count,
        "factor exact-account scope count must equal the current strategy universe",
        errors,
    )


def _validate_current_source_transition_link(
    link: dict[str, Any], parity: dict[str, Any], errors: list[str]
) -> dict[str, dict[str, Any]]:
    """Check current BUY identities and durable transitions without historical IDs."""

    evidence = link.get("source_transition_evidence")
    summary = link.get("source_transition")
    expected = parity.get("source_transition")
    if (
        not isinstance(evidence, dict)
        or evidence.get("schema_version") != 1
        or not isinstance(summary, dict)
        or summary != expected
    ):
        errors.append("five-role source-transition evidence or parity is missing")
        return {}
    fields = (
        ("replacement_events", "replacement_event_count", "replacement_set_sha256"),
        ("durable_fill_events", "durable_fill_event_count", "durable_fill_set_sha256"),
        ("native_active_buy_sources", "native_active_buy_source_count", "native_active_buy_set_sha256"),
    )
    for array_name, count_name, digest_name in fields:
        rows = evidence.get(array_name)
        _require(
            isinstance(rows, list)
            and all(isinstance(row, dict) for row in rows)
            and summary.get(count_name) == len(rows)
            and evidence.get(digest_name) == _payload_sha256(rows)
            and summary.get(digest_name) == evidence.get(digest_name),
            f"five-role source-transition {array_name} count or digest differs",
            errors,
        )
    native_rows = evidence.get("native_active_buy_sources")
    if not isinstance(native_rows, list):
        return {}
    native: dict[str, dict[str, Any]] = {}
    for row in native_rows:
        if not isinstance(row, dict):
            continue
        source_id = str(row.get("source_id") or "")
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        quantity = _nonnegative_decimal(row.get("quantity_exact"))
        _require(
            bool(source_id)
            and source_id not in native
            and scope in FIVE_ROLE_NATIVE_SCOPE
            and bool(str(row.get("orderbook_id") or ""))
            and row.get("status") == "ACTIVE"
            and row.get("side") == "BUY"
            and quantity is not None
            and quantity > 0,
            "five-role native active BUY identity is invalid",
            errors,
        )
        if source_id:
            native[source_id] = row
    replacements = evidence.get("replacement_events")
    fills = evidence.get("durable_fill_events")
    if not isinstance(replacements, list) or not isinstance(fills, list):
        return native
    old_ids: set[str] = set()
    new_ids: set[str] = set()
    durable_ids: set[str] = set()
    for row in replacements:
        if not isinstance(row, dict):
            continue
        old = str(row.get("old_source_id") or "")
        new = str(row.get("replacement_source_id") or "")
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        quantity = _nonnegative_decimal(row.get("quantity_exact"))
        successor = native.get(new)
        _require(
            bool(old)
            and bool(new)
            and old != new
            and old not in old_ids
            and new not in new_ids
            and old not in native
            and scope in FIVE_ROLE_NATIVE_SCOPE
            and bool(str(row.get("orderbook_id") or ""))
            and row.get("source_class")
            in {"RECOVERY", "INDEPENDENT_TARGET_BUILD"}
            and quantity is not None
            and quantity > 0
            and successor is not None
            and all(
                row.get(field) == successor.get(field)
                for field in ("tenant_session_id", "account_id", "orderbook_id")
            )
            and _nonnegative_decimal(successor.get("quantity_exact")) == quantity,
            "five-role replacement source identity is invalid",
            errors,
        )
        old_ids.add(old)
        new_ids.add(new)
    for row in fills:
        if not isinstance(row, dict):
            continue
        parent = str(row.get("parent_source_id") or "")
        durable = str(row.get("durable_source_id") or "")
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        quantity = _nonnegative_decimal(row.get("quantity_exact"))
        _require(
            bool(parent)
            and bool(durable)
            and durable not in durable_ids
            and parent not in native
            and durable not in native
            and scope in FIVE_ROLE_NATIVE_SCOPE
            and bool(str(row.get("orderbook_id") or ""))
            and bool(str(row.get("target_sale_lot_id") or ""))
            and quantity is not None
            and quantity > 0,
            "five-role durable fill source identity is invalid",
            errors,
        )
        durable_ids.add(durable)
    return native


def _validate_independent_target_build_link(
    link: dict[str, Any],
    parity: dict[str, Any],
    native: dict[str, dict[str, Any]],
    errors: list[str],
) -> None:
    """Require each independent target BUY to match the current active source."""

    rows = link.get("independent_target_build_sources")
    pinned_rows = parity.get("independent_target_build_sources")
    if not isinstance(rows, list) or not isinstance(pinned_rows, list):
        errors.append("five-role independent target-build source set is missing")
        return
    _require(
        rows == pinned_rows,
        "five-role independent target-build source parity differs",
        errors,
    )
    _require(
        parity.get("independent_target_build_source_count") == len(rows),
        "five-role independent target-build source cardinality differs",
        errors,
    )
    seen: set[str] = set()
    quantity_total = Decimal("0")
    for row in rows:
        if not isinstance(row, dict):
            errors.append("five-role independent target-build source is invalid")
            continue
        source_id = str(row.get("source_id") or "")
        scope = (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        quantity = _nonnegative_decimal(row.get("quantity_antal"))
        native_row = native.get(source_id)
        native_quantity = (
            _nonnegative_decimal(native_row.get("quantity_exact"))
            if isinstance(native_row, dict)
            else None
        )
        _require(
            bool(source_id)
            and source_id not in seen
            and scope in FIVE_ROLE_NATIVE_SCOPE
            and bool(str(row.get("orderbook_id") or ""))
            and row.get("classification")
            == INDEPENDENT_TARGET_BUILD_CLASSIFICATION
            and quantity is not None
            and quantity > 0
            and native_row is not None
            and native_quantity == quantity
            and all(
                row.get(field) == native_row.get(field)
                for field in ("tenant_session_id", "account_id", "orderbook_id")
            )
            and row.get("counts_for_factor_capacity_duplicate_risk") is True,
            "five-role independent target-build identity is stale",
            errors,
        )
        seen.add(source_id)
        if quantity is not None:
            quantity_total += quantity
        for field in (
            "sold_lot_allocation_antal",
            "planning_credit_antal",
            "economic_restoration_credit_antal",
            "executed_recovery_credit_antal",
        ):
            _require(
                _nonnegative_decimal(row.get(field)) == 0,
                f"independent target-build source must have zero {field}",
                errors,
            )
        _require(
            row.get("target_allocations") == [],
            "independent target-build source must not allocate to a sold lot",
            errors,
        )
    _require(
        _nonnegative_decimal(
            parity.get("independent_target_build_source_quantity_antal")
        ) == quantity_total,
        "five-role independent target-build quantity parity differs",
        errors,
    )
    _require(
        link.get("independent_target_build")
        == (rows[0] if len(rows) == 1 else None)
        == parity.get("independent_target_build"),
        "five-role independent target-build singleton parity differs",
        errors,
    )


def _validate_five_role_current_release(
    payload: dict[str, Any],
    errors: list[str],
    *,
    require_present: bool,
    require_clean: bool,
) -> None:
    """Validate the schema-2 link to one immutable current publication.

    This rejects a syntactically complete audit assembled from independently
    selected roles.  The CLI additionally reads the publication's current
    pointer before accepting a completed audit.
    """

    link = payload.get("current_five_role_release")
    if not isinstance(link, dict) or not link:
        if require_present:
            errors.append("schema-2 current five-role release link is missing")
        return

    _require(
        link.get("artifact") == FIVE_ROLE_ARTIFACT
        and link.get("schema_version") == 2,
        "schema-2 current five-role release link contract is invalid",
        errors,
    )
    release_id = str(link.get("release_id") or "")
    publication_root = Path(str(link.get("publication_root") or ""))
    current_pointer = Path(str(link.get("current_pointer") or ""))
    release_dir = Path(str(link.get("release_dir") or ""))
    _require(_is_sha256(release_id), "five-role release id is invalid", errors)
    _require(
        current_pointer == publication_root / "current",
        "five-role current-pointer binding is invalid",
        errors,
    )
    _require(
        release_dir == publication_root / "releases" / release_id,
        "five-role immutable release-directory binding is invalid",
        errors,
    )

    receipt = link.get("receipt", {})
    _require(
        receipt.get("artifact") == "FULL_GOVERNANCE_ATOMIC_PUBLICATION"
        and receipt.get("schema_version") == 2,
        "five-role publication receipt contract is invalid",
        errors,
    )
    for field in (
        "raw_sha256",
        "payload_sha256",
        "publication_evidence_sha256",
        "source_binding_sha256",
    ):
        _require(
            _is_sha256(receipt.get(field)),
            f"five-role publication receipt {field} is invalid",
            errors,
        )
    publication_evidence = receipt.get("publication_evidence")
    _require(
        isinstance(publication_evidence, dict)
        and receipt.get("publication_evidence_sha256")
        == _payload_sha256(publication_evidence),
        "five-role publication evidence digest mismatch",
        errors,
    )

    common_binding = link.get("governance_binding")
    _require(
        isinstance(common_binding, dict)
        and set(common_binding) == set(FIVE_ROLE_BINDING_FIELDS),
        "five-role common governance binding fields are invalid",
        errors,
    )
    common_binding = common_binding if isinstance(common_binding, dict) else {}
    _require(
        bool(str(common_binding.get("generation_id") or "").strip()),
        "five-role generation id is missing",
        errors,
    )
    _require(
        bool(str(common_binding.get("native_mcp_generation_id") or "").strip()),
        "five-role native-MCP generation id is missing",
        errors,
    )
    for field in FIVE_ROLE_BINDING_FIELDS:
        if field in {"generation_id", "native_mcp_generation_id"}:
            continue
        _require(
            _is_sha256(common_binding.get(field)),
            f"five-role common {field} is invalid",
            errors,
        )

    roles = link.get("roles")
    _require(
        isinstance(roles, dict) and set(roles) == set(FIVE_ROLE_TARGETS),
        "five-role release must contain exactly canonical/remediation/dynamic/path/mirror",
        errors,
    )
    seen_filenames: set[str] = set()
    for role, (artifact, schema_version) in FIVE_ROLE_TARGETS.items():
        row = roles.get(role, {}) if isinstance(roles, dict) else {}
        filename = str(row.get("filename") or "")
        _require(
            bool(filename)
            and Path(filename).name == filename
            and filename not in seen_filenames,
            f"five-role {role} filename is invalid or duplicated",
            errors,
        )
        seen_filenames.add(filename)
        _require(
            row.get("artifact") == artifact
            and row.get("schema_version") == schema_version,
            f"five-role {role} artifact or schema is stale/mixed",
            errors,
        )
        _require(
            _is_sha256(row.get("raw_sha256"))
            and _is_sha256(row.get("payload_sha256"))
            and _is_sha256(row.get("semantic_projection_sha256"))
            and row.get("semantic_projection_sha256")
            == row.get("normalized_graph_projection_sha256"),
            f"five-role {role} raw, payload, or semantic projection digest is invalid",
            errors,
        )
        _require(
            row.get("governance_binding") == common_binding,
            f"five-role {role} graph/generation/source binding is mixed",
            errors,
        )

    summary_bindings = link.get("summary_bindings")
    _require(
        isinstance(summary_bindings, dict)
        and set(summary_bindings) == set(FIVE_ROLE_TARGETS),
        "five-role summary binding set is incomplete",
        errors,
    )
    if isinstance(summary_bindings, dict) and isinstance(roles, dict):
        for role, metadata in roles.items():
            expected = {
                "release_id": release_id,
                "release_dir": str(release_dir),
                "role": role,
                "source": str(release_dir / str(metadata.get("filename") or "")),
                "filename": metadata.get("filename"),
                "raw_sha256": metadata.get("raw_sha256"),
                "payload_sha256": metadata.get("payload_sha256"),
                "generation_id": common_binding.get("generation_id"),
                "native_mcp_generation_id": common_binding.get(
                    "native_mcp_generation_id"
                ),
            }
            _require(
                summary_bindings.get(role) == expected,
                f"five-role {role} summary binding differs from its pinned role",
                errors,
            )
    role_projections = link.get("role_projections")
    _require(
        isinstance(role_projections, dict)
        and set(role_projections) == set(FIVE_ROLE_TARGETS)
        and _payload_sha256(role_projections)
        == common_binding.get("role_projection_set_sha256"),
        "five-role normalized role projection set is incomplete or stale",
        errors,
    )
    if isinstance(role_projections, dict) and isinstance(roles, dict):
        for role, projection in role_projections.items():
            _require(
                isinstance(projection, dict)
                and projection.get("role") == role
                and projection.get("normalized_graph_sha256")
                == common_binding.get("normalized_graph_sha256")
                and projection.get("projection_sha256")
                == roles.get(role, {}).get("semantic_projection_sha256"),
                f"five-role {role} normalized graph projection is stale",
                errors,
            )

    source_bindings = link.get("source_bindings")
    valid_source_rows = isinstance(source_bindings, list) and bool(source_bindings)
    source_keys: list[tuple[str, str, str, str]] = []
    source_identities: list[tuple[str, str]] = []
    if valid_source_rows:
        for row in source_bindings:
            if not isinstance(row, dict):
                valid_source_rows = False
                continue
            key = (
                str(row.get("role") or ""),
                str(row.get("path") or ""),
                str(row.get("raw_sha256") or ""),
                str(row.get("payload_sha256") or ""),
            )
            if (
                not key[0]
                or not key[1]
                or not _is_sha256(key[2])
                or not _is_sha256(key[3])
            ):
                valid_source_rows = False
            source_keys.append(key)
            source_identities.append(key[:2])
    _require(valid_source_rows, "five-role source binding rows are invalid", errors)
    _require(
        len(source_keys) == len(set(source_keys))
        and source_keys == sorted(source_keys),
        "five-role source binding rows are duplicated or not canonical",
        errors,
    )
    _require(
        len(source_identities) == len(set(source_identities)),
        "five-role source role/path identity is duplicated",
        errors,
    )
    _require(
        isinstance(source_bindings, list)
        and receipt.get("source_binding_sha256") == _payload_sha256(source_bindings),
        "five-role source binding digest mismatch",
        errors,
    )
    _require(
        receipt.get("source_binding_sha256")
        == common_binding.get("pinned_input_set_sha256"),
        "five-role pinned input and source binding digests differ",
        errors,
    )

    graph_evaluated = _aware_timestamp(link.get("evaluated_at"))
    audit_evaluated = _aware_timestamp(link.get("audit_evaluated_at"))
    payload_evaluated = _aware_timestamp(payload.get("generated_at"))
    _require(
        graph_evaluated is not None
        and audit_evaluated is not None
        and payload_evaluated == audit_evaluated
        and graph_evaluated <= audit_evaluated
        and audit_evaluated - graph_evaluated
        <= timedelta(seconds=FIVE_ROLE_NATIVE_MAX_AGE_SECONDS),
        "five-role graph/audit evaluation window is invalid or stale",
        errors,
    )

    native = link.get("native_source_generation")
    native_evidence = (
        publication_evidence.get("native_source_generation")
        if isinstance(publication_evidence, dict)
        else None
    )
    _require(
        isinstance(native_evidence, dict)
        and native_evidence.get("schema_version") == 1,
        "five-role native source-generation publication evidence is missing",
        errors,
    )
    _require(
        isinstance(native, dict)
        and native.get("schema_version") == 1
        and native.get("generation_id")
        == common_binding.get("native_mcp_generation_id")
        and native.get("declared_source_set_sha256")
        == common_binding.get("native_mcp_declared_source_set_sha256")
        and native.get("consumer_binding_set_sha256")
        == common_binding.get("native_mcp_consumer_binding_set_sha256"),
        "five-role native source-generation binding differs from its release",
        errors,
    )
    if isinstance(native, dict) and isinstance(native_evidence, dict):
        for field in (
            "generation_id",
            "declared_source_set_sha256",
            "consumer_binding_set_sha256",
            "receipt_source_binding",
            "bundle_source_binding",
            "exact_scopes",
            "max_age_seconds",
        ):
            _require(
                native.get(field) == native_evidence.get(field),
                f"five-role native source-generation {field} summary is stale",
                errors,
            )
        native_scopes = {
            (
                str(row.get("tenant_session_id") or ""),
                str(row.get("account_id") or ""),
            )
            for row in native.get("exact_scopes", [])
            if isinstance(row, dict)
        }
        expected_semantics = sorted(
            (tenant, account, source)
            for tenant, account in FIVE_ROLE_NATIVE_SCOPE
            for source in FIVE_ROLE_NATIVE_SEMANTIC_SOURCES
        )
        semantic_rows = native_evidence.get("semantic_bindings")
        _require(
            native_scopes == FIVE_ROLE_NATIVE_SCOPE
            and len(native.get("exact_scopes", [])) == len(FIVE_ROLE_NATIVE_SCOPE),
            "five-role native exact scope is incomplete or duplicated",
            errors,
        )
        _require(
            native.get("semantic_source_count") == len(expected_semantics)
            and native.get("semantic_source_set_sha256")
            == _payload_sha256(expected_semantics)
            and native.get("semantic_binding_set_sha256")
            == _payload_sha256(semantic_rows),
            "five-role native semantic source set is incomplete or stale",
            errors,
        )
        observed_semantics = [
            (
                str(row.get("tenant_session_id") or ""),
                str(row.get("account_id") or ""),
                str(row.get("semantic_source") or ""),
            )
            for row in semantic_rows or []
            if isinstance(row, dict)
        ]
        _require(
            isinstance(semantic_rows, list)
            and len(observed_semantics) == len(semantic_rows)
            and sorted(observed_semantics) == expected_semantics,
            "five-role native publication evidence semantic sources differ from the exact contract",
            errors,
        )
        native_started = _aware_timestamp(native.get("evidence_started_at"))
        native_completed = _aware_timestamp(native.get("evidence_completed_at"))
        max_age_seconds = native.get("max_age_seconds")
        _require(
            graph_evaluated is not None
            and native_started is not None
            and native_completed is not None
            and isinstance(max_age_seconds, int)
            and 0 < max_age_seconds <= FIVE_ROLE_NATIVE_MAX_AGE_SECONDS
            and native_started <= native_completed <= graph_evaluated
            and graph_evaluated - native_started
            <= timedelta(seconds=max_age_seconds),
            "five-role native source evidence chronology or freshness is invalid",
            errors,
        )
        _require(
            native.get("transaction_chronology_complete") is True
            and native.get("authorization_off")
            == {render_scope_text("__PRIMARY_TENANT__"): True, render_scope_text("__SECONDARY_TENANT__"): True}
            and native.get("validation_status") == "PASSED",
            "five-role native transaction/auth validation did not pass",
            errors,
        )
        for field in ("receipt_source_binding", "bundle_source_binding"):
            reference = native.get(field)
            _require(
                isinstance(reference, dict)
                and reference in (source_bindings or []),
                f"five-role native {field} is not an exact release input",
                errors,
            )

    account_bindings = link.get("native_mcp_account_bindings")
    account_scopes = {
        (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
        )
        for row in account_bindings or []
        if isinstance(row, dict)
    }
    _require(
        isinstance(account_bindings, list)
        and len(account_bindings) == len(FIVE_ROLE_NATIVE_SCOPE)
        and account_scopes == FIVE_ROLE_NATIVE_SCOPE
        and _payload_sha256(account_bindings)
        == common_binding.get("native_mcp_account_bindings_sha256"),
        "five-role native account bindings are incomplete or stale",
        errors,
    )
    if isinstance(account_bindings, list):
        source_by_identity = {
            (str(item.get("role") or ""), str(item.get("path") or "")): item
            for item in source_bindings or []
            if isinstance(item, dict)
        }
        for row in account_bindings:
            semantic_bindings = (
                row.get("semantic_source_bindings")
                if isinstance(row, dict)
                else None
            )
            source_binding = (
                source_by_identity.get(
                    (
                        str(row.get("binding_role") or ""),
                        str(row.get("path") or ""),
                    )
                )
                if isinstance(row, dict)
                else None
            )
            account_generated = (
                _aware_timestamp(row.get("generated_at"))
                if isinstance(row, dict)
                else None
            )
            observed_roles = [
                str(item.get("semantic_role") or "")
                for item in semantic_bindings or []
                if isinstance(item, dict)
            ]
            semantic_rows_valid = (
                isinstance(semantic_bindings, list)
                and len(semantic_bindings)
                == len(FIVE_ROLE_NATIVE_ACCOUNT_SEMANTIC_ROLES)
                and len(observed_roles) == len(semantic_bindings)
                and len(set(observed_roles)) == len(semantic_bindings)
                and set(observed_roles)
                == set(FIVE_ROLE_NATIVE_ACCOUNT_SEMANTIC_ROLES)
                and all(
                    isinstance(item.get("source_index"), int)
                    and item.get("source_index") >= 0
                    and str(item.get("tool") or "")
                    and _is_sha256(item.get("args_sha256"))
                    and _is_sha256(item.get("payload_sha256"))
                    for item in semantic_bindings
                )
            )
            _require(
                isinstance(row, dict)
                and isinstance(row.get("source_count"), int)
                and row.get("source_count", 0) > 0
                and row.get("successful_source_count") == row.get("source_count")
                and row.get("authorization_off") is True
                and source_binding is not None
                and row.get("raw_sha256") == source_binding.get("raw_sha256")
                and row.get("payload_sha256")
                == source_binding.get("payload_sha256")
                and _is_sha256(row.get("raw_sha256"))
                and _is_sha256(row.get("payload_sha256"))
                and graph_evaluated is not None
                and account_generated is not None
                and account_generated <= graph_evaluated
                and graph_evaluated - account_generated
                <= timedelta(seconds=FIVE_ROLE_NATIVE_MAX_AGE_SECONDS)
                and row.get("semantic_source_roles")
                == list(FIVE_ROLE_NATIVE_ACCOUNT_SEMANTIC_ROLES)
                and semantic_rows_valid
                and row.get("semantic_source_binding_set_sha256")
                == _payload_sha256(semantic_bindings),
                "five-role native account binding contains incomplete evidence",
                errors,
            )

    role_parity = link.get("role_semantic_parity")
    _require(
        isinstance(role_parity, dict)
        and set(role_parity) == set(FIVE_ROLE_TARGETS),
        "five-role semantic parity set is incomplete",
        errors,
    )
    if isinstance(role_parity, dict) and isinstance(roles, dict):
        for role, row in role_parity.items():
            native_rows_digest = (
                row.get("native_rows_sha256") if isinstance(row, dict) else None
            )
            _require(
                isinstance(row, dict)
                and row.get("status") == "PASSED"
                and row.get("complete_sale_lot_parity") is True
                and row.get("semantic_projection_sha256")
                == roles.get(role, {}).get("semantic_projection_sha256")
                and isinstance(row.get("referenced_sale_lot_count"), int)
                and row.get("referenced_sale_lot_count", -1) >= 0
                and (
                    _is_sha256(native_rows_digest)
                    if role != "canonical"
                    else native_rows_digest is None
                    or _is_sha256(native_rows_digest)
                ),
                f"five-role {role} semantic parity did not pass",
                errors,
            )

    parity = link.get("current_parity", {})
    _require(
        parity.get("sold_lot_parity") is True
        and parity.get("current_source_parity") is True,
        "five-role current sold-lot or source parity did not pass",
        errors,
    )
    _require(
        _is_positive_int(parity.get("sold_lot_count"))
        and _is_positive_int(parity.get("current_source_count")),
        "five-role current sold-lot or source cardinality is invalid",
        errors,
    )
    for field in (
        "duplicate_source_count",
        "omitted_source_count",
        "overallocation_count",
        "mismatch_count",
    ):
        _require(
            parity.get(field) == 0,
            f"five-role current parity retains {field}",
            errors,
        )
    component_sha256 = parity.get("component_sha256")
    _require(
        isinstance(component_sha256, dict)
        and bool(component_sha256)
        and all(str(key).strip() and _is_sha256(value) for key, value in component_sha256.items()),
        "five-role current parity component digests are invalid",
        errors,
    )
    active_unfilled = link.get("active_unfilled_sources")
    _require(
        isinstance(active_unfilled, dict)
        and _is_nonnegative_int(active_unfilled.get("source_count"))
        and _is_nonnegative_decimal(active_unfilled.get("source_quantity_antal"))
        and _is_nonnegative_decimal(
            active_unfilled.get("economic_restoration_credit_antal")
        )
        and Decimal(
            str(active_unfilled.get("economic_restoration_credit_antal"))
        )
        == 0
        and _is_nonnegative_decimal(
            active_unfilled.get("executed_recovery_credit_antal")
        )
        and Decimal(str(active_unfilled.get("executed_recovery_credit_antal")))
        == 0
        and active_unfilled.get("all_sources_explicit_zero_credit") is True
        and _is_sha256(active_unfilled.get("source_set_sha256"))
        and _is_sha256(active_unfilled.get("source_ids_sha256")),
        "active unfilled sources receive execution or economic-restoration credit",
        errors,
    )
    if isinstance(active_unfilled, dict):
        _require(
            parity.get("sold_lot_recovery_source_count")
            == active_unfilled.get("source_count")
            and str(parity.get("sold_lot_recovery_source_quantity_antal"))
            == str(active_unfilled.get("source_quantity_antal"))
            and parity.get("active_unfilled_credit_mismatch_count") == 0
            and component_sha256.get("active_recovery_sources")
            == active_unfilled.get("source_set_sha256"),
            "active unfilled source summary differs from current parity",
            errors,
        )

    native_buy_sources = _validate_current_source_transition_link(link, parity, errors)
    _validate_independent_target_build_link(
        link, parity, native_buy_sources, errors
    )

    withdrawal = link.get("terminal_withdrawal", {})
    event_count = withdrawal.get("event_count")
    sale_lot_count = withdrawal.get("sale_lot_count")
    _require(
        _is_nonnegative_int(event_count)
        and _is_nonnegative_int(sale_lot_count)
        and int(event_count or 0) >= int(sale_lot_count or 0),
        "terminal-withdrawal event or sale-lot count is invalid",
        errors,
    )
    _require(
        _is_nonnegative_decimal(withdrawal.get("withdrawal_antal"))
        and _is_nonnegative_decimal(withdrawal.get("current_credit_antal"))
        and Decimal(str(withdrawal.get("current_credit_antal"))) == 0,
        "elapsed terminal decisions retain current credit",
        errors,
    )
    _require(
        withdrawal.get("history_preserved") is True
        and withdrawal.get("expired_credit_removed") is True,
        "elapsed terminal decisions must be withdrawn while immutable history remains",
        errors,
    )
    _require(
        _is_sha256(withdrawal.get("event_set_sha256")),
        "terminal-withdrawal event-set digest is invalid",
        errors,
    )

    readback = link.get("cas_readback", {})
    _require(
        readback
        == {
            "status": "COMMITTED",
            "current_pointer_resolved_once": True,
            "pointer_release_id": release_id,
            "receipt_and_all_roles_verified": True,
            "source_hashes_rechecked_before_swap": True,
        },
        "five-role CAS/current-pointer readback did not prove a committed release",
        errors,
    )
    validation = link.get("validation", {})
    _require(
        validation.get("status") == "PASSED"
        and validation.get("error_count") == 0
        and validation.get("errors") == [],
        "five-role release link validation did not pass",
        errors,
    )
    _require(
        link.get("authority")
        == {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
            "tracked_repository_mutation": False,
        },
        "five-role release link must remain read-only",
        errors,
    )
    _require(
        link.get("objective_complete") is False,
        "five-role publication evidence cannot self-authorize completion",
        errors,
    )
    _require(
        payload.get("current_live_reconciliation", {}).get(
            "current_five_role_release"
        )
        == link,
        "current live reconciliation does not preserve the exact five-role release link",
        errors,
    )

    path_governance = payload.get("current_path_governance")
    path_binding = (
        summary_bindings.get("path")
        if isinstance(summary_bindings, dict)
        else None
    )
    _require(
        isinstance(path_governance, dict)
        and path_governance.get("artifact")
        == FIVE_ROLE_TARGETS["path"][0]
        and path_governance.get("schema_version")
        == FIVE_ROLE_TARGETS["path"][1]
        and path_governance.get("source_binding") == path_binding
        and isinstance(path_binding, dict)
        and path_governance.get("source") == path_binding.get("source")
        and path_governance.get("payload_sha256")
        == path_binding.get("payload_sha256"),
        "current path governance is not derived from the pinned path role",
        errors,
    )
    _require(
        payload.get("current_live_reconciliation", {}).get(
            "current_path_governance"
        )
        == path_governance,
        "current live reconciliation does not preserve pinned path governance",
        errors,
    )
    if isinstance(path_governance, dict):
        path_blockers = path_governance.get("completion_blocker_codes")
        _require(
            isinstance(path_blockers, list)
            and path_blockers == sorted(set(path_blockers)),
            "current path governance blocker codes are invalid",
            errors,
        )
        if require_clean:
            _require(
                path_blockers == []
                and path_governance.get("validation", {}).get("status")
                == "PASSED",
                "completed goal retains current path governance blockers",
                errors,
            )

    blocker_codes = link.get("completion_blocker_codes")
    _require(
        isinstance(blocker_codes, list)
        and blocker_codes == sorted(set(blocker_codes))
        and all(isinstance(code, str) and code.strip() for code in blocker_codes),
        "five-role completion blocker codes are invalid",
        errors,
    )
    _require(
        link.get("structural_status") == "PASSED",
        "five-role structural publication validation did not pass",
        errors,
    )
    if require_clean:
        _require(
            blocker_codes == [],
            "completed goal retains five-role completion blocker codes",
            errors,
        )


def _validate_full_history_governance_link(
    payload: dict[str, Any],
    errors: list[str],
    *,
    require_present: bool,
    require_clean: bool,
) -> None:
    """Validate legacy full-history evidence only when schema 2 is absent.

    A current five-role release owns canonical/mirror completion authority.  A
    schema-1 link may remain in the audit for diagnostics, but its presence,
    shape, or stale contents cannot independently pass or block schema-2
    completion.
    """

    schema2_canonical = _five_role_expected_summary_binding(payload, "canonical")
    schema2_mirror = _five_role_expected_summary_binding(payload, "mirror")
    if schema2_canonical is not None and schema2_mirror is not None:
        link = payload.get("full_history_governance")
        # This schema-1 container is diagnostic under schema 2, so absence and
        # its legacy counters cannot block completion. When the goal artifact
        # copies current canonical/mirror summaries into it, however, their
        # source and digest must still resolve to the immutable schema-2 roles.
        if isinstance(link, dict) and link:
            canonical = link.get("canonical")
            mirror = link.get("dynamic_mirror")
            if isinstance(canonical, dict):
                _validate_summary_binding(payload, canonical, "canonical", errors)
            if isinstance(mirror, dict):
                _validate_summary_binding(payload, mirror, "mirror", errors)
        return

    link = payload.get("full_history_governance")
    if not isinstance(link, dict) or not link:
        if require_present:
            errors.append("full-history governance link is missing")
        return

    _require(
        link.get("artifact") == "PORTFOLIO_FULL_HISTORY_GOVERNANCE_LINK"
        and link.get("schema_version") == 1,
        "full-history governance link contract is invalid",
        errors,
    )
    canonical = link.get("canonical", {})
    mirror = link.get("dynamic_mirror", {})
    official = link.get("official_close", {})
    boundary = link.get("raw_boundary", {})
    validation = link.get("validation", {})
    authority = link.get("authority", {})

    _require(
        canonical.get("artifact") == "PORTFOLIO_FULL_HISTORY_CANONICAL"
        and "PORTFOLIO_FULL_HISTORY_CANONICAL_" in str(canonical.get("source") or ""),
        "full-history canonical source is invalid",
        errors,
    )
    _require(
        mirror.get("artifact") == "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR"
        and "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_" in str(mirror.get("source") or ""),
        "full-history dynamic mirror source is invalid",
        errors,
    )
    _require(
        "OFFICIAL_CLOSE_REACHABILITY" in str(official.get("artifact") or "")
        and "OFFICIAL_CLOSE_REACHABILITY_" in str(official.get("source") or ""),
        "official-close reachability source is invalid",
        errors,
    )
    _require(
        "FULL_RAW_BOUNDARY" in str(boundary.get("artifact") or "")
        and "FULL_RAW_BOUNDARY" in str(boundary.get("source") or ""),
        "full-history raw boundary source is invalid",
        errors,
    )
    for label, row in (
        ("canonical", canonical),
        ("dynamic mirror", mirror),
        ("official close", official),
        ("raw boundary", boundary),
    ):
        _require(_artifact_time(row.get("generated_at")) is not None, f"full-history {label} timestamp is invalid", errors)
        _require(_is_sha256(row.get("payload_sha256")), f"full-history {label} payload digest is invalid", errors)

    source_count = canonical.get("source_identity_count")
    lineage_count = canonical.get("effective_lineage_count")
    lot_count = canonical.get("immutable_sale_lot_count")
    unique_transaction_count = canonical.get("unique_sale_transaction_id_count")
    open_lot_count = canonical.get("open_sale_lot_count")
    open_quantity = canonical.get("open_sale_quantity_exact")
    _require(_is_positive_int(source_count), "full-history source-identity count is invalid", errors)
    _require(
        _is_positive_int(lineage_count)
        and _is_positive_int(source_count)
        and lineage_count <= source_count,
        "full-history effective-lineage count is invalid",
        errors,
    )
    _require(_is_positive_int(lot_count), "full-history immutable sale-lot count is invalid", errors)
    _require(
        _is_positive_int(lot_count) and unique_transaction_count == lot_count,
        "full-history sale-lot and transaction identities do not reconcile",
        errors,
    )
    _require(
        _is_nonnegative_int(open_lot_count)
        and _is_positive_int(lot_count)
        and open_lot_count <= lot_count,
        "full-history open sale-lot count is invalid",
        errors,
    )
    no_cross_instrument_total = canonical.get(
        "cross_instrument_antal_total_not_economic_metric"
    ) is True
    _require(
        open_quantity is None if no_cross_instrument_total else _is_nonnegative_decimal(open_quantity),
        "full-history open quantity is invalid",
        errors,
    )

    dynamic_count = mirror.get("dynamic_row_count")
    repair_count = mirror.get("repair_required_row_count")
    _require(_is_positive_int(dynamic_count), "full-history dynamic row count is invalid", errors)
    _require(
        mirror.get("mirrored_effective_lineage_count") == lineage_count,
        "full-history mirror lineage count mismatch",
        errors,
    )
    _require(
        mirror.get("mirrored_source_identity_count") == source_count,
        "full-history mirror source-identity count mismatch",
        errors,
    )
    _require(
        mirror.get("mirrored_immutable_sale_lot_count") == lot_count,
        "full-history mirror sale-lot count mismatch",
        errors,
    )
    _require(
        _is_nonnegative_int(repair_count)
        and _is_positive_int(dynamic_count)
        and repair_count <= dynamic_count,
        "full-history mirror repair count is invalid",
        errors,
    )

    official_rows = official.get("row_count")
    official_states = official.get("state_counts")
    _require(_is_positive_int(official_rows), "official-close reachability row count is invalid", errors)
    _require(
        isinstance(official_states, dict)
        and bool(official_states)
        and all(str(key).strip() and _is_nonnegative_int(value) for key, value in official_states.items())
        and _is_positive_int(official_rows)
        and sum(official_states.values()) == official_rows,
        "official-close reachability states do not reconcile",
        errors,
    )
    _require(
        official.get("later_rebound_erases_crossing") is False,
        "official-close reachability must preserve earlier unserved crossings",
        errors,
    )
    _require(boundary.get("truncation_risk") is False, "full-history raw boundary retains truncation risk", errors)
    _require(
        validation.get("status") == "PASSED"
        and validation.get("error_count") == 0
        and validation.get("errors") == [],
        "full-history canonical or mirror validation did not pass",
        errors,
    )
    _require(
        authority
        == {"trade_authority": False, "broker_mutation": False, "paper_mutation": False},
        "full-history governance link must remain read-only",
        errors,
    )
    _require(link.get("objective_complete") is False, "full-history evidence cannot self-authorize completion", errors)
    _require(
        payload.get("current_live_reconciliation", {}).get("full_history_governance") == link,
        "current live reconciliation does not preserve the exact full-history governance link",
        errors,
    )
    if require_clean:
        _require(repair_count == 0, "completed goal retains full-history REPAIR_REQUIRED rows", errors)


def _sold_marker_has_open_work(payload: dict[str, Any]) -> bool:
    current = payload.get("current_sold_marker_recovery", {})
    if (
        _five_role_expected_summary_binding(payload, "remediation") is not None
        and current.get("schema_version") == 6
        and current.get("dynamic_reconciliation", {}).get("contract")
        == "PINNED_SCHEMA2_COMPACT_ROLE_PARITY"
    ):
        summary = current.get("summary", {})
        remaining = _nonnegative_decimal(
            summary.get("remaining_open_quantity_across_material_rows_exact")
        )
        economic = _nonnegative_decimal(
            summary.get("economic_unrestored_quantity_exact")
        )
        blocker_count = summary.get("atomic_completion_blocker_count")
        return (
            remaining is None
            or economic is None
            or remaining > 0
            or economic > 0
            or not _is_nonnegative_int(blocker_count)
            or blocker_count > 0
        )
    reconciliation_rows = current.get("dynamic_reconciliation", {}).get("rows")
    if isinstance(reconciliation_rows, list):
        return bool(sold_marker_governance_gap_rows(reconciliation_rows))
    summary = current.get("summary", {})
    return any(
        int(summary.get(field, 0) or 0) > 0
        for field in ("repair_required_missed_path_rows", "percentage_not_set_open_rows")
    )


def _validate_r19_narrative_parity(payload: dict[str, Any], errors: list[str]) -> None:
    """Reject a stale headline after R19 mixed-lot reconciliation."""

    current_buyback = payload.get("current_buyback_coverage", {})
    try:
        dynamic_schema = int(current_buyback.get("schema_version", 0) or 0)
    except (TypeError, ValueError):
        dynamic_schema = 0
    if dynamic_schema < 7:
        return

    recovery = payload.get("current_sold_marker_recovery", {})
    summary = recovery.get("summary", {})
    schema2_dynamic = _five_role_expected_summary_binding(payload, "dynamic")
    if (
        schema2_dynamic is not None
        and dynamic_schema == 10
        and recovery.get("schema_version") == 6
        and current_buyback.get("validation", {}).get("contract")
        == "PINNED_SCHEMA2_COMPACT_DYNAMIC_ROLE"
        and recovery.get("dynamic_reconciliation", {}).get("contract")
        == "PINNED_SCHEMA2_COMPACT_ROLE_PARITY"
    ):
        fields = (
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
        expected = {field: summary.get(field) for field in fields}
        checkpoint = payload.get("current_live_reconciliation", {})
        _require(
            checkpoint.get("dynamic_buyback_schema_version") == 10
            and checkpoint.get("sold_marker_schema_version") == 6,
            "current live reconciliation does not identify compact schema-2 roles",
            errors,
        )
        _require(
            checkpoint.get("sold_marker_summary") == expected,
            "current live reconciliation compact sold-marker totals are stale",
            errors,
        )
        _require(
            checkpoint.get("source") == schema2_dynamic.get("source"),
            "current live reconciliation does not name the pinned schema-2 dynamic source",
            errors,
        )
        return
    expected = {
        field: summary.get(field)
        for field in (
            "exact_account_rows_with_prior_same_account_sales",
            "modeled_sale_lots",
            "open_material_rows",
            "remaining_open_quantity_across_material_rows",
            "repair_required_missed_path_rows",
            "material_path_open_rows",
            "named_exception_path_review_rows",
            "explicit_no_reentry_rows",
        )
    }
    for field, value in expected.items():
        _require(
            isinstance(value, int) and not isinstance(value, bool) and value >= 0,
            f"current sold-marker summary field is invalid: {field}",
            errors,
        )
    checkpoint = payload.get("current_live_reconciliation", {})
    _require(
        checkpoint.get("dynamic_buyback_schema_version") == dynamic_schema,
        "current live reconciliation does not identify the current R19 dynamic buyback source",
        errors,
    )
    _require(
        checkpoint.get("sold_marker_schema_version") == recovery.get("schema_version"),
        "current live reconciliation sold-marker schema is stale",
        errors,
    )
    _require(
        checkpoint.get("sold_marker_summary") == expected,
        "current live reconciliation sold-marker totals are stale",
        errors,
    )
    source = str(checkpoint.get("source") or "")
    if schema2_dynamic is not None:
        _require(
            source == schema2_dynamic.get("source"),
            "current live reconciliation does not name the pinned schema-2 dynamic source",
            errors,
        )
    else:
        _require(
            "R19" in source and "R18" not in source,
            "current live reconciliation still names a pre-R19 source",
            errors,
        )

    full_history_link = payload.get("full_history_governance", {})
    full_history_current = (
        _five_role_expected_summary_binding(payload, "canonical") is not None
        and _five_role_expected_summary_binding(payload, "mirror") is not None
    ) or (
        isinstance(full_history_link, dict)
        and full_history_link.get("validation", {}).get("status") == "PASSED"
    )
    requirements = {
        str(row.get("id") or ""): row
        for row in payload.get("requirements", [])
        if isinstance(row, dict)
    }
    for requirement_id in ("R3", "R4", "R7"):
        row = requirements.get(requirement_id, {})
        evidence = str(row.get("evidence") or "")
        revision_label_ok = requirement_id == "R4" or "R19" in evidence
        current_state_label_ok = requirement_id == "R7" or "R18" not in evidence
        expected_revision = (
            "R390_DYNAMIC_FULL_HISTORY"
            if requirement_id == "R3" and full_history_current
            else "R19_MIXED_LOT"
        )
        _require(
            row.get("governance_revision") == expected_revision
            and revision_label_ok
            and current_state_label_ok,
            f"requirement {requirement_id} retains stale pre-R19 evidence",
            errors,
        )

    r3_evidence = str(requirements.get("R3", {}).get("evidence") or "")
    formatted = {
        field: f"{value:,}" if isinstance(value, int) and not isinstance(value, bool) else str(value)
        for field, value in expected.items()
    }
    full_history = payload.get("full_history_governance", {})
    full_canonical = full_history.get("canonical", {}) if isinstance(full_history, dict) else {}
    full_mirror = full_history.get("dynamic_mirror", {}) if isinstance(full_history, dict) else {}
    if full_canonical:
        full_history_phrases = (
            f"{int(full_canonical.get('source_identity_count', 0) or 0):,} source identities",
            f"{int(full_canonical.get('effective_lineage_count', 0) or 0):,} effective lineages",
            f"{int(full_canonical.get('immutable_sale_lot_count', 0) or 0):,} immutable sale lots",
            f"across {int(full_mirror.get('dynamic_row_count', 0) or 0):,} dynamic rows",
        )
    else:
        full_history_phrases = (f"{formatted['modeled_sale_lots']} immutable sale lots",)
    open_row_label = "inner remediation rows" if full_canonical else "rows"
    phrases = full_history_phrases + (
        (
            f"{formatted['open_material_rows']} {open_row_label} totaling "
            f"{formatted['remaining_open_quantity_across_material_rows']} shares remain open"
        ),
        f"{formatted['repair_required_missed_path_rows']} missed-path repairs",
        f"{formatted['material_path_open_rows']} unsupported material gaps",
        f"{formatted['named_exception_path_review_rows']} named-exception reviews",
    )
    for phrase in phrases:
        _require(phrase in r3_evidence, f"requirement R3 evidence is missing current total: {phrase}", errors)

    r4_evidence = str(requirements.get("R4", {}).get("evidence") or "")
    r4_phrases = (
        f"{formatted['repair_required_missed_path_rows']} missed-path repairs",
        f"{formatted['material_path_open_rows']} unsupported material gaps",
    )
    for phrase in r4_phrases:
        _require(phrase in r4_evidence, f"requirement R4 evidence is missing current total: {phrase}", errors)


def _validate_position_audit_evidence(
    row: dict[str, Any],
    errors: list[str],
    *,
    require_fresh: bool,
    require_complete: bool,
) -> None:
    """Do not promote filtered or cached audit results to account-wide proof."""

    pending = [("audit", row)]
    seen: set[int] = set()
    while pending:
        path, evidence = pending.pop()
        if id(evidence) in seen:
            continue
        seen.add(id(evidence))
        label = f"position audit {row.get('tenant_session_id')} {path}"
        scope = evidence.get("audit_scope")
        if "audit_scope" in evidence:
            _require(
                isinstance(scope, str) and scope in {"ACCOUNT", "INSTRUMENT"},
                f"{label} audit_scope is invalid",
                errors,
            )
        for flag in ("cached", "from_cache"):
            if flag in evidence:
                _require(isinstance(evidence[flag], bool), f"{label} {flag} must be a boolean", errors)
                if require_fresh:
                    _require(evidence[flag] is False, f"{label} {flag} evidence cannot prove a fresh audit", errors)
        for flag in ("ok", "isError", "available", "complete", "governance_complete"):
            if flag not in evidence:
                continue
            _require(isinstance(evidence[flag], bool), f"{label} {flag} must be a boolean", errors)
            if flag in {"complete", "governance_complete"}:
                if require_complete:
                    _require(evidence[flag] is True, f"{label} {flag} must be true for completion evidence", errors)
            elif require_fresh or require_complete:
                expected = flag != "isError"
                _require(
                    evidence[flag] is expected,
                    f"{label} {flag} indicates failed or unavailable audit evidence",
                    errors,
                )
        if require_fresh or require_complete:
            for key in ("error", "errors"):
                _require(
                    not evidence.get(key),
                    f"{label} {key} cannot prove a fresh or complete audit",
                    errors,
                )
        if require_fresh:
            if "audit_scope" in evidence:
                _require(scope == "ACCOUNT", f"{label} must be ACCOUNT-scoped", errors)
            if "requested_orderbook_ids" in evidence:
                _require(
                    evidence["requested_orderbook_ids"] is None,
                    f"{label} instrument filter cannot prove whole-account coverage",
                    errors,
                )
            for selector in ("orderbook_id", "orderbook_ids"):
                _require(
                    selector not in evidence,
                    f"{label} {selector} instrument filter cannot prove whole-account coverage",
                    errors,
                )
            for flag in ("refresh_requested", "refresh"):
                if flag in evidence:
                    _require(evidence[flag] is True, f"{label} {flag} must be true for fresh evidence", errors)
            if "account_audit_complete" in evidence:
                _require(
                    isinstance(evidence["account_audit_complete"], bool)
                    and (not require_complete or evidence["account_audit_complete"] is True),
                    f"{label} account_audit_complete is invalid for account-wide evidence",
                    errors,
                )
            if "governance_review_eligible" in evidence:
                _require(
                    isinstance(evidence["governance_review_eligible"], bool)
                    and (not require_complete or evidence["governance_review_eligible"] is True),
                    f"{label} governance_review_eligible is invalid for completion evidence",
                    errors,
                )
        if "sources" in evidence:
            sources = evidence["sources"]
            _require(isinstance(sources, dict), f"{label} sources must be a mapping", errors)
            if isinstance(sources, dict):
                for name, source in sources.items():
                    _require(isinstance(source, dict), f"{label} source {name} must be an object", errors)
                    if isinstance(source, dict):
                        pending.append((f"{path}.sources.{name}", source))
        # Inspect every wrapper: outer success flags cannot mask an inner disqualifier.
        for key in ("result", "payload", "metadata", "request", "arguments"):
            value = evidence.get(key)
            if isinstance(value, dict):
                pending.append((f"{path}.{key}", value))


def _validate_sold_marker_strategy_reconciliation(
    payload: dict[str, Any],
    errors: list[str],
    *,
    require_clean: bool,
) -> None:
    audit = payload.get("strategy_audit_coverage", {})
    for row in audit.get("audits", []):
        if isinstance(row, dict) and row.get("tool") == "avanza_position_strategy_audit":
            _validate_position_audit_evidence(
                row,
                errors,
                require_fresh=audit.get("live_refresh_verified") is True or require_clean,
                require_complete=require_clean,
            )
    if audit.get("live_refresh_verified") is not True:
        return
    position_rows = {
        str(row.get("tenant_session_id") or ""): row
        for row in audit.get("audits", [])
        if isinstance(row, dict) and row.get("tool") == "avanza_position_strategy_audit"
    }
    for tenant in (render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__SECONDARY_TENANT__")):
        row = position_rows.get(tenant, {})
        actual = sorted(str(value) for value in row.get("protection_repair_required_orderbook_ids", []))
        _require(
            row.get("protection_repair_required_count") == len(actual),
            f"{tenant} position repair count is internally inconsistent",
            errors,
        )
        _require(
            len(actual) == len(set(actual)) and all(value for value in actual),
            f"{tenant} position repair identities must be unique and non-empty",
            errors,
        )
        if require_clean:
            _require(
                not actual,
                f"{tenant} position protection repairs must be zero before completion",
                errors,
            )


def _validate_schema2_compact_remediation_link(
    payload: dict[str, Any],
    current: dict[str, Any],
    errors: list[str],
    *,
    require_clean: bool,
) -> None:
    """Validate exact Decimal parity for the pinned compact remediation role."""

    rows = current.get("rows")
    reconciliation = current.get("dynamic_reconciliation", {})
    reconciliation_rows = reconciliation.get("rows")
    summary = current.get("summary", {})
    _require(
        isinstance(rows, list) and bool(rows),
        "pinned compact remediation rows are missing",
        errors,
    )
    _require(
        isinstance(reconciliation_rows, list),
        "pinned compact remediation reconciliation rows are missing",
        errors,
    )
    if not isinstance(rows, list) or not isinstance(reconciliation_rows, list):
        return
    reconciliation_by_key = {
        _schema2_atomic_key(row): row
        for row in reconciliation_rows
        if isinstance(row, dict) and _schema2_atomic_key(row) is not None
    }
    _require(
        len(reconciliation_by_key) == len(reconciliation_rows),
        "pinned compact remediation reconciliation identities are invalid",
        errors,
    )
    keys: set[tuple[str, str, str, str]] = set()
    total_lots = 0
    open_rows = 0
    economic_rows = 0
    remaining_total = Decimal("0")
    economic_total = Decimal("0")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append(f"pinned compact remediation row {index} is not an object")
            continue
        key = _schema2_atomic_key(row)
        _require(
            key is not None and key not in keys,
            f"pinned compact remediation row {index} identity is missing or duplicated",
            errors,
        )
        if key is None or key in keys:
            continue
        keys.add(key)
        lots = row.get("sale_lots")
        if not isinstance(lots, list) or not lots:
            errors.append(f"pinned compact remediation row {index} sale lots are missing")
            continue
        lot_ids: list[str] = []
        totals = {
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
            if not isinstance(lot, dict):
                errors.append(
                    f"pinned compact remediation row {index} lot {lot_index} is not an object"
                )
                continue
            lot_id = str(lot.get("sale_lot_id") or "")
            _require(
                bool(lot_id) and lot_id not in lot_ids,
                f"pinned compact remediation row {index} lot id is missing or duplicated",
                errors,
            )
            if not lot_id or lot_id in lot_ids:
                continue
            lot_ids.append(lot_id)
            values = {
                field: _nonnegative_decimal(lot.get(field))
                for field in lot_fields.values()
            }
            _require(
                all(value is not None for value in values.values()),
                f"pinned compact remediation lot quantity is malformed: {lot_id}",
                errors,
            )
            if any(value is None for value in values.values()):
                continue
            assert all(value is not None for value in values.values())
            sold = values["sold_quantity"]
            assert sold is not None
            component_total = sum(
                (
                    values["qualifying_filled_quantity"],
                    values["active_recovery_quantity"],
                    values["closed_no_reentry_quantity"],
                    values["remaining_open_quantity"],
                ),
                Decimal("0"),
            )
            _require(
                sold == component_total,
                f"pinned compact remediation lot parity failed: {lot_id}",
                errors,
            )
            for aggregate_field, lot_field in lot_fields.items():
                value = values[lot_field]
                if value is not None:
                    totals[aggregate_field] += value
        for field, expected in totals.items():
            _require(
                _nonnegative_decimal(row.get(field)) == expected,
                f"pinned compact remediation row {index} {field} aggregate differs",
                errors,
            )
        for field in (
            "current_planning_credit_quantity",
            "current_economic_restoration_credit_quantity",
        ):
            _require(
                _nonnegative_decimal(row.get(field)) == 0,
                f"pinned compact remediation row {index} grants or omits {field}",
                errors,
            )
        reconciliation_row = reconciliation_by_key.get(key)
        _require(
            isinstance(reconciliation_row, dict)
            and reconciliation_row.get("sale_lot_ids") == lot_ids
            and reconciliation_row.get("dynamic_row_found") is True
            and reconciliation_row.get("semantic_parity") == "PASSED"
            and _nonnegative_decimal(
                reconciliation_row.get("remaining_open_quantity_exact")
            )
            == totals["remaining_open_quantity"]
            and _nonnegative_decimal(
                reconciliation_row.get("economic_unrestored_quantity_exact")
            )
            == totals["economic_unrestored_quantity_exact"]
            and _nonnegative_decimal(
                reconciliation_row.get("sale_attributed_active_buy_quantity_exact")
            )
            == totals["sale_attributed_active_buy_quantity"]
            and _nonnegative_decimal(
                reconciliation_row.get("current_planning_credit_quantity_exact")
            )
            == 0
            and _nonnegative_decimal(
                reconciliation_row.get(
                    "current_economic_restoration_credit_quantity_exact"
                )
            )
            == 0,
            f"pinned compact remediation reconciliation differs for {key}",
            errors,
        )
        total_lots += len(lot_ids)
        remaining = totals["remaining_open_quantity"]
        economic = totals["economic_unrestored_quantity_exact"]
        open_rows += remaining > 0
        economic_rows += economic > 0
        remaining_total += remaining
        economic_total += economic
    _require(keys == set(reconciliation_by_key), "pinned compact remediation row sets differ", errors)
    blocker_codes = payload.get("current_five_role_release", {}).get(
        "completion_blocker_codes", []
    )
    expected_summary = {
        "exact_account_rows_with_prior_same_account_sales": len(rows),
        "modeled_sale_lots": total_lots,
        "open_material_rows": open_rows,
        "remaining_open_quantity_across_material_rows_exact": _decimal_text(
            remaining_total
        ),
        "economically_unrestored_rows": economic_rows,
        "economic_unrestored_quantity_exact": _decimal_text(economic_total),
        "current_planning_credit_quantity_exact": "0",
        "current_economic_restoration_credit_quantity_exact": "0",
        "atomic_completion_blocker_count": len(blocker_codes),
        "atomic_completion_blocker_codes": blocker_codes,
        "legacy_strategy_classification": "SUPERSEDED_BY_PINNED_SCHEMA2_PATH_ROLE",
    }
    _require(summary == expected_summary, "pinned compact remediation summary is stale", errors)
    _require(
        reconciliation.get("status") == "PASSED"
        and reconciliation.get("contract")
        == "PINNED_SCHEMA2_COMPACT_ROLE_PARITY"
        and reconciliation.get("error_count") == 0
        and reconciliation.get("errors") == []
        and reconciliation.get("row_count") == len(rows)
        and reconciliation.get("source")
        == payload.get("current_buyback_coverage", {}).get("source"),
        "pinned compact remediation reconciliation did not pass",
        errors,
    )
    _require(
        current.get("authority")
        == {"trade_authority": False, "broker_mutation": False, "paper_mutation": False},
        "pinned compact remediation authority is not read-only",
        errors,
    )
    if require_clean:
        _require(
            remaining_total == 0 and economic_total == 0 and not blocker_codes,
            "completed goal retains compact recovery quantities or atomic blocker codes",
            errors,
        )


def _validate_sold_marker_recovery_link(
    payload: dict[str, Any],
    errors: list[str],
    *,
    require_clean: bool,
) -> None:
    """Require complete-path recovery evidence to supersede a rebound snapshot."""

    current = payload.get("current_sold_marker_recovery", {})
    summary = current.get("summary", {})
    authority = current.get("authority", {})
    rows = current.get("rows", [])
    reconciliation = current.get("dynamic_reconciliation", {})
    controls = current.get("controls", [])

    schema2_remediation = _five_role_expected_summary_binding(
        payload, "remediation"
    )
    try:
        schema_version = int(current.get("schema_version", 1) or 1)
    except (TypeError, ValueError):
        schema_version = 1

    compact_remediation_contract = (
        isinstance(reconciliation, dict)
        and reconciliation.get("contract")
        == "PINNED_SCHEMA2_COMPACT_ROLE_PARITY"
    )
    if (
        schema2_remediation is not None
        and schema_version == 6
        and compact_remediation_contract
    ):
        _validate_summary_binding(payload, current, "remediation", errors)
        _validate_schema2_compact_remediation_link(
            payload, current, errors, require_clean=require_clean
        )
        return

    _require(
        current.get("artifact") == "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
        "current sold-marker recovery link is missing",
        errors,
    )
    if schema2_remediation is not None:
        _validate_summary_binding(payload, current, "remediation", errors)
    else:
        _require(
            "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_" in str(current.get("source") or ""),
            "current sold-marker recovery source is invalid",
            errors,
        )
    _require(bool(str(current.get("generated_at") or "").strip()), "current sold-marker recovery generated_at missing", errors)
    _require(bool(str(current.get("path_snapshot_at") or "").strip()), "current sold-marker path snapshot missing", errors)
    _require(authority.get("broker_mutation") is False, "current sold-marker broker mutation must be false", errors)
    _require(authority.get("paper_mutation") is False, "current sold-marker paper mutation must be false", errors)
    _require(authority.get("trade_authority") is False, "current sold-marker trade authority must be false", errors)
    _require(
        any("PORTFOLIO_SOLD_MARKER_FULL_PATH_AUDIT_" in str(source) for source in current.get("sources", [])),
        "current sold-marker recovery must cite complete-path evidence",
        errors,
    )
    _require(isinstance(rows, list), "current sold-marker recovery rows must be a list", errors)
    if not isinstance(rows, list):
        return
    _require(current.get("row_count") == len(rows), "current sold-marker recovery row count mismatch", errors)

    keys = [
        (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
            str(row.get("orderbook_id") or ""),
        )
        for row in rows
        if isinstance(row, dict)
    ]
    _require(len(keys) == len(rows), "current sold-marker recovery contains a non-object row", errors)
    _require(len(keys) == len(set(keys)), "current sold-marker recovery contains duplicate rows", errors)
    repair_rows = [row for row in rows if str(row.get("state") or "").startswith("REPAIR_REQUIRED")]
    percentage_gap_rows = [row for row in rows if row.get("state") == "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET"]
    partial_rows = [row for row in rows if str(row.get("state") or "").startswith("PARTIAL_SOLD_SLICE_RECOVERY")]
    no_reentry_rows = [row for row in rows if row.get("state") == "EXPLICIT_NO_REENTRY_CURRENT_THESIS"]
    open_rows = [row for row in rows if int(row.get("remaining_open_quantity", 0) or 0) > 0]
    open_percentage_not_set_rows = [
        row
        for row in open_rows
        if row.get("recorded_stage_percentages_below_marker") is None
        or row.get("recorded_stage_percentages_below_marker") == "PERCENTAGE_NOT_SET"
    ]
    remaining = sum(int(row.get("remaining_open_quantity", 0) or 0) for row in rows)
    _require(summary.get("repair_required_missed_path_rows") == len(repair_rows), "current sold-marker repair count mismatch", errors)
    expected_percentage_not_set_rows = (
        len(open_percentage_not_set_rows)
        if schema_version >= 4
        else len(percentage_gap_rows)
    )
    _require(
        summary.get("percentage_not_set_open_rows") == expected_percentage_not_set_rows,
        "current sold-marker unsupported count mismatch",
        errors,
    )
    if schema_version >= 4:
        _require(
            summary.get("material_path_open_rows") == len(percentage_gap_rows),
            "current sold-marker material path count mismatch",
            errors,
        )
    _require(summary.get("partial_sale_attributed_active_rows") == len(partial_rows), "current sold-marker partial count mismatch", errors)
    _require(summary.get("explicit_no_reentry_rows") == len(no_reentry_rows), "current sold-marker no-reentry count mismatch", errors)
    _require(summary.get("open_material_rows") == len(open_rows), "current sold-marker open-row count mismatch", errors)
    _require(summary.get("remaining_open_quantity_across_material_rows") == remaining, "current sold-marker quantity mismatch", errors)
    _require(
        summary.get("all_path_active_buy_attribution_gaps_after_registry_correction") == 0,
        "current sold-marker recovery retains attribution gaps",
        errors,
    )
    _require(
        summary.get("silent_active_buy_attribution_gaps_in_material_rows") == 0,
        "current sold-marker recovery retains silent material gaps",
        errors,
    )
    _require(summary.get("broker_mutations") == 0, "current sold-marker recovery must record zero broker mutations", errors)

    control_text = " ".join(str(control).lower() for control in controls if isinstance(control, str))
    for phrase in (
        "complete authenticated price path",
        "rebound never erases",
        "durable metadata identifies the exact account",
        "percentage_not_set is fail-closed",
        "8 percent sold-marker drawdown is a mandatory review alarm",
        "do not chase a rebound",
        "no-reentry decisions expire",
    ):
        _require(phrase in control_text, f"current sold-marker control missing: {phrase}", errors)

    current_buyback = payload.get("current_buyback_coverage", {})
    _require(
        reconciliation.get("source") == current_buyback.get("source"),
        "sold-marker reconciliation does not use the current dynamic buyback source",
        errors,
    )
    _require(reconciliation.get("status") == "PASSED", "sold-marker dynamic reconciliation did not pass", errors)
    _require(
        reconciliation.get("error_count") == 0 and reconciliation.get("errors") == [],
        "sold-marker dynamic reconciliation has errors",
        errors,
    )
    reconciliation_rows = reconciliation.get("rows", [])
    _require(isinstance(reconciliation_rows, list), "sold-marker dynamic reconciliation rows missing", errors)
    if not isinstance(reconciliation_rows, list):
        return
    _require(reconciliation.get("row_count") == len(rows) == len(reconciliation_rows), "sold-marker reconciliation count mismatch", errors)
    reconciliation_by_key = {
        (
            str(row.get("tenant_session_id") or ""),
            str(row.get("account_id") or ""),
            str(row.get("orderbook_id") or ""),
        ): row
        for row in reconciliation_rows
        if isinstance(row, dict)
    }
    _require(set(reconciliation_by_key) == set(keys), "sold-marker reconciliation identities mismatch", errors)
    governance_gaps = sold_marker_governance_gap_rows(reconciliation_rows)
    invalid_no_reentry_rows = [
        row for row in governance_gaps
        if row.get("recovery_state") == "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
    ]
    _require(
        not invalid_no_reentry_rows,
        "current sold-marker no-reentry evidence is missing, expired, or contradicted",
        errors,
    )
    _require(
        not any(
            row.get("dynamic_low_exposure_decision") == "EXIT_OR_NO_REENTRY_REVIEW"
            and isinstance(row.get("dynamic_active_buy_volume"), (int, float))
            and not isinstance(row.get("dynamic_active_buy_volume"), bool)
            and row.get("dynamic_active_buy_volume") > 0
            for row in reconciliation_rows
            if isinstance(row, dict)
        ),
        "current sold-marker exit/no-reentry classification conflicts with active recovery inventory",
        errors,
    )
    for recovery in rows:
        if not isinstance(recovery, dict):
            continue
        key = (
            str(recovery.get("tenant_session_id") or ""),
            str(recovery.get("account_id") or ""),
            str(recovery.get("orderbook_id") or ""),
        )
        dynamic = reconciliation_by_key.get(key, {})
        state = str(recovery.get("state") or "")
        _require(dynamic.get("dynamic_row_found") is True, f"sold-marker dynamic row missing for {key}", errors)
        _require(
            dynamic.get("dynamic_active_buy_volume") == recovery.get("sale_attributed_active_buy_quantity"),
            f"sold-marker dynamic active BUY attribution mismatch for {key}",
            errors,
        )
        if state.startswith("REPAIR_REQUIRED"):
            _require(
                dynamic.get("dynamic_buyback_coverage_state") == "REPAIR_REQUIRED",
                f"sold-marker missed path is not retained as REPAIR_REQUIRED for {key}",
                errors,
            )
        elif state == "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET":
            _require(
                dynamic.get("dynamic_buyback_coverage_state") == "LADDER_GAP"
                and dynamic.get("dynamic_stages_percent_below_sold_marker") == "PERCENTAGE_NOT_SET",
                f"sold-marker unsupported material path is not retained as LADDER_GAP for {key}",
                errors,
            )
        elif state == "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED":
            _require(
                dynamic.get("dynamic_buyback_coverage_state") == "LADDER_GAP"
                and dynamic.get("dynamic_low_exposure_decision") == "NAMED_EXCEPTION"
                and dynamic.get("dynamic_protection_classification") == "NAMED_EXCEPTION",
                f"sold-marker named path is not separately review-blocked for {key}",
                errors,
            )

    current_generated = _artifact_time(current.get("generated_at"))
    dynamic_generated = _artifact_time(reconciliation.get("generated_at"))
    _require(current_generated is not None, "current sold-marker recovery timestamp is invalid", errors)
    _require(dynamic_generated is not None, "sold-marker dynamic reconciliation timestamp is invalid", errors)
    if current_generated is not None and dynamic_generated is not None:
        _require(dynamic_generated >= current_generated, "dynamic buyback coverage predates sold-marker remediation", errors)

    if require_clean:
        _require(
            not governance_gaps,
            "completed goal retains sold-marker governance gaps",
            errors,
        )


def _validate_current_native_review(
    payload: dict[str, Any], errors: list[str]
) -> None:
    """Validate the current native review without promoting missing scopes."""

    review = payload.get("current_native_review")
    link = payload.get("current_five_role_release")
    _require(
        isinstance(review, dict) and review.get("schema_version") == 1,
        "current native review schema-1 evidence is missing",
        errors,
    )
    if not isinstance(review, dict) or not isinstance(link, dict):
        return
    native_generation = link.get("native_source_generation")
    if not isinstance(native_generation, dict):
        native_generation = {}
    source_parity = link.get("current_parity")
    if not isinstance(source_parity, dict):
        source_parity = {}
    _require(
        review.get("publication_release_id") == link.get("release_id")
        and review.get("native_generation_id")
        == native_generation.get("generation_id")
        and review.get("evidence_started_at")
        == native_generation.get("evidence_started_at")
        and review.get("evidence_as_of")
        == native_generation.get("evidence_completed_at")
        and review.get("bundle_source_binding")
        == native_generation.get("bundle_source_binding")
        and review.get("receipt_source_binding")
        == native_generation.get("receipt_source_binding")
        and review.get("active_unfilled_recovery")
        == link.get("active_unfilled_sources")
        and _nonnegative_decimal(
            review.get("economic_restoration_credit_from_unfilled")
        ) == 0,
        "current native review release or generation provenance differs from pinned release",
        errors,
    )
    reviewed_at = _aware_timestamp(review.get("evidence_as_of"))
    audit_at = _aware_timestamp(payload.get("generated_at"))
    _require(
        reviewed_at is not None
        and audit_at is not None
        and reviewed_at <= audit_at
        and review.get("freshness") in {"CURRENT", "STALE"}
        and (
            review.get("freshness") == "STALE"
            or audit_at - reviewed_at
            <= timedelta(seconds=FIVE_ROLE_NATIVE_MAX_AGE_SECONDS)
        ),
        "current native review evidence timestamp or freshness is invalid",
        errors,
    )
    accounts = review.get("accounts")
    expected_scopes = {f"{tenant}:{account}" for tenant, account in FIVE_ROLE_NATIVE_SCOPE}
    _require(
        isinstance(accounts, dict) and set(accounts) == expected_scopes,
        render_scope_text("current native review exact __PRIMARY_TENANT__/__SECONDARY_TENANT__ account scope is incomplete"),
        errors,
    )
    if not isinstance(accounts, dict):
        return
    _require(
        review.get("accounts_sha256") == _payload_sha256(accounts),
        "current native review account digest differs from its facts",
        errors,
    )
    native_bindings = {
        f"{row.get('tenant_session_id')}:{row.get('account_id')}": row
        for row in link.get("native_mcp_account_bindings", [])
        if isinstance(row, dict)
    }
    source_count = 0
    for scope in sorted(expected_scopes):
        account = accounts.get(scope)
        _require(
            isinstance(account, dict),
            f"current native review account is missing: {scope}",
            errors,
        )
        if not isinstance(account, dict):
            continue
        tenant, account_id = scope.split(":", 1)
        binding = native_bindings.get(scope)
        _require(
            account.get("tenant_session_id") == tenant
            and str(account.get("account_id") or "") == account_id
            and account.get("source_binding") == binding,
            f"current native review account source binding or scope differs: {scope}",
            errors,
        )
        account_at = _aware_timestamp(account.get("evidence_as_of"))
        account_result_bindings = account.get("source_result_bindings")
        final_result_binding = (
            account_result_bindings.get("FINAL_AUTHORIZATION_READBACK", {})
            if isinstance(account_result_bindings, dict)
            else {}
        )
        if not isinstance(final_result_binding, dict):
            final_result_binding = {}
        _require(
            account_at is not None
            and reviewed_at is not None
            and account_at <= reviewed_at
            and binding is not None
            and account_at
            == _aware_timestamp(final_result_binding.get("evidence_timestamp")),
            f"current native review account evidence time differs from pinned native bundle: {scope}",
            errors,
        )
        facts = account.get("facts")
        _require(
            isinstance(facts, dict)
            and account.get("facts_sha256") == _payload_sha256(facts),
            f"current native review account fact digest is invalid: {scope}",
            errors,
        )
        if isinstance(facts, dict):
            required_counts = CURRENT_NATIVE_FACT_COUNTS - CURRENT_NATIVE_OPTIONAL_AUDIT_COUNTS
            review_count = facts.get("recent_fill_review_count")
            targeted_count = facts.get("recent_fill_targeted_match_count")
            expected_review_status = (
                "UNKNOWN"
                if review_count is None
                else "REVIEW_REQUIRED"
                if _is_nonnegative_int(review_count) and review_count > 0
                else "NO_REVIEW_ITEMS_IN_THIS_NATIVE_WINDOW"
            )
            _require(
                all(_is_nonnegative_int(facts.get(field)) for field in required_counts)
                and all(
                    facts.get(field) is None or _is_nonnegative_int(facts.get(field))
                    for field in CURRENT_NATIVE_OPTIONAL_AUDIT_COUNTS
                )
                and facts.get("below_20000_count", -1)
                + facts.get("borderline_20000_to_below_25000_count", -1)
                == facts.get("under_25000_count")
                and facts.get("under_25000_count", -1) <= facts.get("position_count", -2)
                and (
                    review_count is None
                    or targeted_count is None
                    or review_count >= targeted_count
                )
                and facts.get("recent_fill_review_status") == expected_review_status
                and all(
                    facts.get(field) is None or isinstance(facts.get(field), bool)
                    for field in CURRENT_NATIVE_OPTIONAL_AUDIT_FLAGS
                )
                and isinstance(facts.get("transaction_chronology_nontruncated"), bool)
                and isinstance(facts.get("authorization_off"), bool)
                and isinstance(facts.get("paper_mode_off"), bool)
                and facts.get("authorization_off") is True
                and facts.get("paper_mode_off") is True,
                f"current native review account facts are incomplete or contradictory: {scope}",
                errors,
            )
            if _is_nonnegative_int(facts.get("active_buy_stop_count")):
                source_count += facts["active_buy_stop_count"]
            under25 = account.get("under25_positions")
            unvalued = account.get("unvalued_orderbook_ids")
            _require(
                isinstance(under25, list)
                and len(under25) == facts.get("under_25000_count")
                and all(
                    isinstance(row, dict)
                    and bool(str(row.get("orderbook_id") or ""))
                    and row.get("approved_target_status") == "TARGET_UNVERIFIED"
                    and row.get("target_evidence_scope")
                    == "NATIVE_ACCOUNT_SOURCE_ONLY; APPROVED_TARGETS_NOT_IN_THIS_SOURCE"
                    and row.get("economic_gap_status") == "UNKNOWN_TARGET_GAP"
                    and row.get("exposure_band")
                    in {"BELOW_20000", "BORDERLINE_20000_TO_BELOW_25000"}
                    and _nonnegative_decimal(row.get("market_value_sek_exact"))
                    is not None
                    for row in under25
                )
                and isinstance(unvalued, list)
                and len(unvalued) == facts.get("unvalued_position_count"),
                f"current native review under-25000 classification is incomplete: {scope}",
                errors,
            )
        result_bindings = account.get("source_result_bindings")
        _require(
            isinstance(result_bindings, dict)
            and set(result_bindings) == CURRENT_NATIVE_RESULT_ROLES,
            f"current native review account result bindings are incomplete: {scope}",
            errors,
        )
        semantic_by_role = {
            row.get("semantic_role"): row
            for row in binding.get("semantic_source_bindings", [])
            if isinstance(row, dict)
        } if isinstance(binding, dict) else {}
        if isinstance(result_bindings, dict):
            for role in CURRENT_NATIVE_RESULT_ROLES:
                row = result_bindings.get(role)
                native_row = semantic_by_role.get(role)
                _require(
                    isinstance(row, dict)
                    and isinstance(native_row, dict)
                    and row.get("key")
                    == f"sources/{native_row.get('source_index')}"
                    and row.get("tool") == native_row.get("tool")
                    and row.get("payload_sha256") == native_row.get("payload_sha256")
                    and _is_sha256(row.get("payload_sha256"))
                    and _aware_timestamp(row.get("evidence_timestamp")) is not None,
                    f"current native review account {role} result provenance differs: {scope}",
                    errors,
                )
    if len(accounts) == len(expected_scopes):
        _require(
            source_count
            == source_parity.get("current_source_count"),
            "current native review BUY source count differs from pinned current parity",
            errors,
        )


def _validate_current_review_sections(
    payload: dict[str, Any], errors: list[str], *, require_complete: bool = False
) -> None:
    sections = payload.get("current_review_sections")
    _require(
        isinstance(sections, dict) and set(sections) == CURRENT_REVIEW_SECTIONS,
        "current review sections are missing or incomplete",
        errors,
    )
    if not isinstance(sections, dict):
        return
    for name in CURRENT_REVIEW_SECTIONS:
        row = sections.get(name)
        _require(
            isinstance(row, dict)
            and row.get("status") in {"UNAVAILABLE", "BLOCKED"},
            f"current review section state is invalid: {name}",
            errors,
        )
        if not isinstance(row, dict):
            continue
        if require_complete and row.get("status") in {"BLOCKED", "UNAVAILABLE"}:
            errors.append(f"current review section remains incomplete: {name}")
        if row.get("status") == "UNAVAILABLE":
            _require(
                row.get("source_binding") is None
                and row.get("evidence_as_of") is None
                and bool(str(row.get("reason") or "").strip()),
                f"unavailable current review section claims evidence: {name}",
                errors,
            )
        elif row.get("status") == "BLOCKED":
            _require(
                bool(str(row.get("reason") or "").strip())
                and isinstance(row.get("source_binding"), dict)
                and _aware_timestamp(row.get("evidence_as_of")) is not None
                and _is_sha256(row.get("source_ids_sha256"))
                and _is_sha256(row.get("review_result_sha256")),
                f"blocked current review section has incomplete provenance: {name}",
                errors,
            )
            binding = row.get("source_binding")
            if not isinstance(binding, dict):
                continue
            section_path = Path(str(binding.get("path") or ""))
            if not section_path.is_absolute():
                section_path = ROOT / section_path
            if section_path.is_symlink() or not section_path.is_file():
                errors.append(f"current review section source is missing or linked: {name}")
                continue
            try:
                raw = section_path.read_bytes()
                source = json.loads(raw)
            except (OSError, ValueError, UnicodeDecodeError):
                errors.append(f"current review section source is unreadable: {name}")
                continue
            link = payload.get("current_five_role_release")
            link = link if isinstance(link, dict) else {}
            native = link.get("native_source_generation")
            native = native if isinstance(native, dict) else {}
            observed = _aware_timestamp(source.get("evidence_as_of")) if isinstance(source, dict) else None
            native_started = _aware_timestamp(native.get("evidence_started_at"))
            evaluated = _aware_timestamp(payload.get("generated_at"))
            source_scopes = {
                (str(item.get("tenant_session_id") or ""), str(item.get("account_id") or ""))
                for item in source.get("exact_scopes", [])
                if isinstance(item, dict)
            } if isinstance(source, dict) else set()
            _require(
                hashlib.sha256(raw).hexdigest() == binding.get("raw_sha256")
                and _payload_sha256(source) == binding.get("payload_sha256")
                and isinstance(source, dict)
                and source.get("artifact") == "PORTFOLIO_CURRENT_REVIEW_SECTION"
                and source.get("schema_version") == 1
                and source.get("section") == name
                and source.get("release_id") == link.get("release_id")
                and source.get("native_generation_id") == native.get("generation_id")
                and source_scopes == FIVE_ROLE_NATIVE_SCOPE
                and len(source.get("exact_scopes", [])) == len(FIVE_ROLE_NATIVE_SCOPE)
                and isinstance(source.get("source_ids"), list)
                and bool(source.get("source_ids"))
                and isinstance(source.get("review_result"), dict)
                and observed is not None
                and native_started is not None
                and evaluated is not None
                and native_started <= observed <= evaluated
                and evaluated - observed <= timedelta(seconds=FIVE_ROLE_NATIVE_MAX_AGE_SECONDS)
                and row.get("evidence_as_of") == source.get("evidence_as_of")
                and row.get("source_ids_sha256") == _payload_sha256(source.get("source_ids"))
                and row.get("review_result_sha256") == _payload_sha256(source.get("review_result"))
                and row.get("reason")
                == "Provenance is bound; section-specific semantic approval remains required",
                f"current review section source contradicts bound review evidence: {name}",
                errors,
            )


def _validate_current_native_account_readback(
    payload: dict[str, Any], errors: list[str]
) -> None:
    """Recompute compact review facts from the hash-bound account bundles."""

    review = payload.get("current_native_review")
    if not isinstance(review, dict):
        return
    accounts = review.get("accounts")
    if not isinstance(accounts, dict):
        return
    for scope, account in accounts.items():
        if not isinstance(account, dict):
            continue
        binding = account.get("source_binding")
        if not isinstance(binding, dict):
            continue
        source_path = Path(str(binding.get("path") or ""))
        if not source_path.is_absolute():
            source_path = ROOT / source_path
        if source_path.is_symlink() or not source_path.is_file():
            errors.append(f"current native account bundle is missing or linked: {scope}")
            continue
        try:
            raw = source_path.read_bytes()
            bundle = json.loads(raw)
        except (OSError, ValueError, UnicodeDecodeError):
            errors.append(f"current native account bundle is unreadable: {scope}")
            continue
        _require(
            hashlib.sha256(raw).hexdigest() == binding.get("raw_sha256")
            and _payload_sha256(bundle) == binding.get("payload_sha256"),
            f"current native account bundle hash differs: {scope}",
            errors,
        )
        sources = bundle.get("sources") if isinstance(bundle, dict) else None
        semantic_rows = binding.get("semantic_source_bindings")
        if not isinstance(sources, list) or not isinstance(semantic_rows, list):
            errors.append(f"current native account bundle source rows are missing: {scope}")
            continue
        by_role = {
            str(row.get("semantic_role") or ""): row
            for row in semantic_rows
            if isinstance(row, dict)
        }
        result_bindings = account.get("source_result_bindings")
        if not isinstance(result_bindings, dict):
            continue
        bodies: dict[str, dict[str, Any]] = {}
        for role in CURRENT_NATIVE_RESULT_ROLES:
            semantic = by_role.get(role)
            if not isinstance(semantic, dict):
                errors.append(f"current native account role is unbound: {scope}/{role}")
                continue
            index = semantic.get("source_index")
            if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(sources):
                errors.append(f"current native account role index is invalid: {scope}/{role}")
                continue
            native_source = sources[index]
            reported = result_bindings.get(role)
            if not isinstance(native_source, dict) or not isinstance(reported, dict):
                errors.append(f"current native account role source is missing: {scope}/{role}")
                continue
            result = native_source.get("result")
            _require(
                native_source.get("ok") is True
                and native_source.get("tool") == semantic.get("tool")
                and isinstance(result, dict)
                and _payload_sha256(result) == semantic.get("payload_sha256")
                and reported
                == {
                    "key": f"sources/{index}",
                    "tool": semantic.get("tool"),
                    "payload_sha256": semantic.get("payload_sha256"),
                    "evidence_timestamp": native_source.get("called_at")
                    or native_source.get("evidence_timestamp"),
                },
                f"current native account role result differs from bound source: {scope}/{role}",
                errors,
            )
            body = result.get("result") if isinstance(result, dict) else None
            if isinstance(body, dict):
                bodies[role] = body
        if set(bodies) != CURRENT_NATIVE_RESULT_ROLES:
            continue
        snapshot = bodies["LIVE_PORTFOLIO_SNAPSHOT"]
        portfolio = snapshot.get("portfolio")
        positions = portfolio.get("positions") if isinstance(portfolio, dict) else None
        position_strategy = bodies["POSITION_STRATEGY_AUDIT"].get("position_strategy")
        stop_strategy = bodies["STOPLOSS_STRATEGY_AUDIT"].get("strategy_metadata")
        ongoing = bodies["ONGOING_ORDER_STATE"]
        raw_open = bodies["RAW_OPEN_ORDER_STATE"]
        raw_failed = bodies["RAW_FAILED_ORDER_VERIFICATION"]
        recent = bodies["RECENT_FILL_PROTECTION"]
        chronology = bodies["TRANSACTION_CHRONOLOGY"]
        final_capability = bodies["FINAL_AUTHORIZATION_READBACK"]
        if (
            not isinstance(positions, list)
            or not isinstance(position_strategy, dict)
            or not isinstance(stop_strategy, dict)
            or not isinstance(ongoing.get("stoplosses"), list)
            or not isinstance(ongoing.get("open_orders"), list)
            or not isinstance(raw_open.get("orders"), list)
            or not isinstance(raw_failed.get("failed_orders"), list)
        ):
            errors.append(f"current native account broker facts are incomplete: {scope}")
            continue
        _, account_id = scope.split(":", 1)
        authorization = final_capability.get("live_authorization")
        _require(
            snapshot.get("account_id") == account_id
            and bodies["POSITION_STRATEGY_AUDIT"].get("account_id") == account_id
            and bodies["STOPLOSS_STRATEGY_AUDIT"].get("account_id") == account_id
            and isinstance(authorization, dict)
            and authorization.get("authorization_state") == "NONE"
            and authorization.get("authorized_accounts") == []
            and authorization.get("authorized_account_count") == 0
            and final_capability.get("selected_account_id") == account_id
            and final_capability.get("can_place_live_orders") is not True
            and final_capability.get("paper_trading_enabled") is False
            and snapshot_paper_mode_off(snapshot),
            f"current native account exact broker scope or authorization differs: {scope}",
            errors,
        )
        under25: list[dict[str, Any]] = []
        unvalued: list[str] = []
        for position in positions:
            if not isinstance(position, dict):
                errors.append(f"current native account position row is invalid: {scope}")
                continue
            value_text = str(position.get("Value") or "").strip()
            value = (
                _nonnegative_decimal(
                    value_text[:-3].strip().replace(",", "").replace(" ", "")
                )
                if value_text.endswith("SEK")
                else None
            )
            orderbook_id = str(position.get("orderbook_id") or position.get("Order Book ID") or "")
            if value is None:
                unvalued.append(orderbook_id)
            elif value < Decimal("25000"):
                under25.append(
                    {
                        "orderbook_id": orderbook_id,
                        "instrument": str(position.get("stock") or position.get("Stock") or ""),
                        "quantity_exact": str(position.get("volume") or position.get("Volume") or ""),
                        "market_value_sek_exact": format(value, "f"),
                        "exposure_band": (
                            "BELOW_20000"
                            if value < Decimal("20000")
                            else "BORDERLINE_20000_TO_BELOW_25000"
                        ),
                        "approved_target_status": "TARGET_UNVERIFIED",
                        "target_evidence_scope": "NATIVE_ACCOUNT_SOURCE_ONLY; APPROVED_TARGETS_NOT_IN_THIS_SOURCE",
                        "economic_gap_status": "UNKNOWN_TARGET_GAP",
                        "execution_lifecycle": "UNKNOWN_WITHOUT_EXACT_TARGET_AND_FILL_ATTRIBUTION",
                    }
                )
        stop_rows = [row for row in ongoing["stoplosses"] if isinstance(row, dict)]
        review_count = recent.get("review_count")
        expected_facts = {
            "position_count": len(positions),
            "below_20000_count": sum(row["exposure_band"] == "BELOW_20000" for row in under25),
            "borderline_20000_to_below_25000_count": sum(
                row["exposure_band"] == "BORDERLINE_20000_TO_BELOW_25000"
                for row in under25
            ),
            "under_25000_count": len(under25),
            "unvalued_position_count": len(unvalued),
            "active_buy_stop_count": sum(row.get("side") == "BUY" for row in stop_rows),
            "active_sell_stop_count": sum(row.get("side") == "SELL" for row in stop_rows),
            "ongoing_open_order_count": len(ongoing["open_orders"]),
            "raw_open_order_count": len(raw_open["orders"]),
            "raw_failed_order_count": len(raw_failed["failed_orders"]),
            "position_strategy_row_count": position_strategy.get("row_count"),
            "position_strategy_recorded_count": position_strategy.get("recorded_count"),
            "position_audit_complete": bodies["POSITION_STRATEGY_AUDIT"].get("account_audit_complete"),
            "position_protection_repair_required_count": position_strategy.get("protection_repair_required_count"),
            "position_protection_classification_complete": position_strategy.get("protection_classification_complete"),
            "position_governance_complete": position_strategy.get("governance_complete"),
            "broker_sell_protected": position_strategy.get("broker_sell_protected"),
            "position_zero_sell_material_count": position_strategy.get("zero_sell_material_position_count"),
            "stop_strategy_row_count": stop_strategy.get("row_count"),
            "stop_strategy_recorded_count": stop_strategy.get("recorded_count"),
            "stop_strategy_complete": stop_strategy.get("complete"),
            "recent_fill_targeted_match_count": recent.get("count"),
            "recent_fill_review_count": review_count,
            "recent_fill_review_status": (
                "REVIEW_REQUIRED"
                if int(review_count or 0) > 0
                else "UNKNOWN" if review_count is None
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
        _require(
            account.get("facts") == expected_facts
            and account.get("under25_positions") == under25
            and account.get("unvalued_orderbook_ids") == unvalued,
            f"current native account facts differ from bound broker source: {scope}",
            errors,
        )


def _validate_current_derived_claims(
    payload: dict[str, Any], errors: list[str]
) -> None:
    """Prevent a partial audit from retaining contradictory current summaries."""

    review = payload.get("current_native_review")
    link = payload.get("current_five_role_release")
    sections = payload.get("current_review_sections")
    if not all(isinstance(value, dict) for value in (review, link, sections)):
        return
    accounts = review.get("accounts")
    if not isinstance(accounts, dict) or set(accounts) != {
        render_scope_text("__PRIMARY_TENANT__:__PRIMARY_ACCOUNT__"), render_scope_text("__SECONDARY_TENANT__:__SECONDARY_ACCOUNT__")
    }:
        return
    account_rows = list(accounts.values())
    if not all(isinstance(row, dict) and isinstance(row.get("facts"), dict) for row in account_rows):
        return
    facts = [row["facts"] for row in account_rows]
    as_of = review.get("evidence_as_of")
    fresh = review.get("freshness") == "CURRENT"
    generated_at = _aware_timestamp(payload.get("generated_at"))
    scope_summary = payload.get("latest_native_review_scope")
    expected_scope_rows = [
        {
            "tenant_session_id": row.get("tenant_session_id"),
            "account_id": row.get("account_id"),
            "positions": row["facts"].get("position_count"),
            "stop_metadata_rows": row["facts"].get("stop_strategy_row_count"),
            "protection_repairs": row["facts"].get("position_protection_repair_required_count"),
            "zero_sell_material_positions": row["facts"].get("position_zero_sell_material_count"),
            "classification_complete": row["facts"].get("position_protection_classification_complete"),
        }
        for row in account_rows
    ]
    _require(
        isinstance(scope_summary, dict)
        and scope_summary.get("as_of") == as_of
        and scope_summary.get("source") == review.get("bundle_source_binding")
        and scope_summary.get("exact_accounts") == expected_scope_rows
        and scope_summary.get("live_authorization_off") is True
        and scope_summary.get("paper_mode_off") is True
        and scope_summary.get("freshness") == review.get("freshness"),
        "current native scope summary differs from exact account review",
        errors,
    )
    control = payload.get("current_control_state")
    next_check = _aware_timestamp(control.get("next_actual_check")) if isinstance(control, dict) else None
    _require(
        isinstance(control, dict)
        and control.get("session") == "UNKNOWN_PENDING_VERIFIED_VENUE_SESSION"
        and control.get("session_verification") == "UNAVAILABLE"
        and control.get("live_state_current") is fresh
        and control.get("live_refresh_required_before_action") is True
        and control.get("last_successful_refresh") == as_of
        and control.get("monitoring_between_invocations") is False
        and control.get("position_governance_complete")
        is all(row.get("position_governance_complete") is True for row in facts)
        and control.get("stop_strategy_metadata_complete")
        is all(row.get("stop_strategy_complete") is True for row in facts)
        and control.get("raw_failed_order_count")
        == sum(int(row.get("raw_failed_order_count") or 0) for row in facts)
        and control.get("raw_failed_count_proves_submission_success") is False
        and control.get("live_checkpoint_status")
        == (
            "CURRENT_EXACT_NATIVE_READBACK_REVIEW_GATES_OPEN"
            if fresh else "STALE_EXACT_NATIVE_READBACK_REQUIRES_REFRESH"
        )
        and generated_at is not None
        and next_check is not None
        and next_check > generated_at,
        "current control summary contradicts pinned native review or next check",
        errors,
    )
    under25_rows = [
        {
            "tenant_session_id": row.get("tenant_session_id"),
            "account_id": row.get("account_id"),
            **position,
        }
        for row in account_rows
        for position in row.get("under25_positions", [])
        if isinstance(position, dict)
    ]
    exposure = payload.get("current_economic_exposure_review")
    _require(
        isinstance(exposure, dict)
        and exposure.get("status") == "TARGET_UNVERIFIED_REVIEW_REQUIRED"
        and exposure.get("as_of_utc") == as_of
        and exposure.get("source_binding") == review.get("bundle_source_binding")
        and exposure.get("exact_account_position_rows_below_25000_sek") == len(under25_rows)
        and exposure.get("below_20000_sek_rows")
        == sum(int(row.get("below_20000_count") or 0) for row in facts)
        and exposure.get("borderline_20000_to_below_25000_rows")
        == sum(int(row.get("borderline_20000_to_below_25000_count") or 0) for row in facts)
        and exposure.get("rows") == under25_rows
        and exposure.get("approved_target_status") == "TARGET_UNVERIFIED"
        and exposure.get("target_evidence_scope")
        == "NATIVE_ACCOUNT_SOURCE_ONLY; APPROVED_TARGETS_NOT_IN_THIS_SOURCE"
        and exposure.get("economic_restoration_proven") is False
        and _nonnegative_decimal(exposure.get("unfilled_recovery_economic_credit_antal")) == 0
        and exposure.get("target_change_evidence") == "UNAVAILABLE",
        "current economic exposure summary differs from exact holdings or credits unfilled orders",
        errors,
    )
    four = payload.get("current_four_results")
    decision = four.get("decision_freshness") if isinstance(four, dict) else None
    execution = four.get("execution_lifecycle") if isinstance(four, dict) else None
    economic = four.get("economic_exposure") if isinstance(four, dict) else None
    accounting = four.get("accounting_integrity") if isinstance(four, dict) else None
    missing = [name for name, row in sections.items() if isinstance(row, dict) and row.get("status") != "CURRENT_VERIFIED"]
    _require(
        isinstance(accounting, dict)
        and accounting.get("status") == "PINNED_STRUCTURAL_PARITY_PASSED_COMPLETION_OPEN"
        and accounting.get("release_id") == link.get("release_id")
        and accounting.get("path_blocker_codes") == link.get("completion_blocker_codes")
        and isinstance(decision, dict)
        and decision.get("status") == "UNAVAILABLE"
        and isinstance(decision.get("missing_sections"), list)
        and sorted(decision["missing_sections"]) == sorted(missing)
        and isinstance(execution, dict)
        and execution.get("status")
        == ("CURRENT_NATIVE_SNAPSHOT_REVIEW_REQUIRED" if fresh else "STALE_SNAPSHOT")
        and execution.get("active_buy_stop_count")
        == sum(int(row.get("active_buy_stop_count") or 0) for row in facts)
        and execution.get("active_sell_stop_count")
        == sum(int(row.get("active_sell_stop_count") or 0) for row in facts)
        and execution.get("raw_failed_order_count")
        == sum(int(row.get("raw_failed_order_count") or 0) for row in facts)
        and execution.get("recent_fill_review_count")
        == sum(int(row.get("recent_fill_review_count") or 0) for row in facts)
        and execution.get("unfilled_orders_count_as_fills") is False
        and isinstance(economic, dict)
        and economic.get("status") == "TARGET_UNVERIFIED_OR_UNDERWEIGHT_REVIEW_REQUIRED"
        and economic.get("under25_rows") == len(under25_rows)
        and _nonnegative_decimal(economic.get("unfilled_recovery_economic_credit_antal")) == 0
        and economic.get("target_change_evidence") == "UNAVAILABLE",
        "current four-result claims contradict pinned native or section evidence",
        errors,
    )
    _require(
        payload.get("freshness_status")
        == (
            "CURRENT_PINNED_NATIVE_PARTIAL_REVIEW_GOAL_INCOMPLETE"
            if fresh else "STALE_PINNED_NATIVE_REQUIRES_NEW_CAPTURE_GOAL_INCOMPLETE"
        ),
        "current freshness claim differs from pinned native review",
        errors,
    )
    for field, section_name in (
        ("current_factor_capacity", "factor_capacity"),
        ("current_rolling_friction", "rolling_20_session_friction"),
        ("scheduler_coverage", "scheduler_catalysts"),
        ("catalyst_coverage", "scheduler_catalysts"),
        ("portfolio_control_coverage", "factor_capacity"),
    ):
        row = payload.get(field)
        section = sections.get(section_name)
        _require(
            isinstance(row, dict)
            and isinstance(section, dict)
            and row.get("status") == section.get("status")
            and row.get("evidence_as_of") == section.get("evidence_as_of")
            and row.get("source_binding") == section.get("source_binding")
            and row.get("current_review_complete") is False
            and row.get("reason") == section.get("reason"),
            f"current {field} claim differs from bound review section",
            errors,
        )
    cleanup = payload.get("current_pending_cleanup")
    _require(
        isinstance(cleanup, dict)
        and cleanup.get("status") == "UNKNOWN_PENDING_EXACT_LIFECYCLE_REVIEW"
        and cleanup.get("as_of") == as_of
        and cleanup.get("source_binding") == review.get("bundle_source_binding")
        and cleanup.get("broker_mutation") is False,
        "current lifecycle cleanup claim differs from pinned native review",
        errors,
    )
    transactions = payload.get("transaction_coverage")
    per_scope = {
        f"{row.get('tenant_session_id')}:{row.get('account_id')}": row["facts"]
        for row in account_rows
    }
    expected_windows = {
        tenant: {
            key: per_scope[f"{tenant}:{account}"].get(key)
            for key in (
                "transaction_window_start",
                "transaction_window_end",
                "transaction_count",
            )
        }
        for tenant, account in FIVE_ROLE_NATIVE_SCOPE
    }
    audit_at = _aware_timestamp(payload.get("generated_at"))
    unproven_windows = sorted(
        scope for scope, row in per_scope.items()
        if audit_at is None or not transaction_window_current(row, audit_at)
    )
    _require(
        isinstance(transactions, dict)
        and audit_at is not None
        and transactions.get("status") == (
            "PINNED_SCHEMA3_TRANSACTION_WINDOW_EVIDENCE_INCOMPLETE" if unproven_windows
            else "PINNED_SCHEMA3_WITH_BOUNDED_NATIVE_TRANSACTION_WINDOWS"
        )
        and transactions.get("unproven_current_window_scopes") == unproven_windows
        and transactions.get("source_binding") == review.get("bundle_source_binding")
        and transactions.get(render_scope_text("__PRIMARY_TENANT___window")) == expected_windows[render_scope_text("__PRIMARY_TENANT__")]
        and transactions.get(render_scope_text("__SECONDARY_TENANT___window")) == expected_windows[render_scope_text("__SECONDARY_TENANT__")]
        and transactions.get("complete_20_session_cost_window") is False
        and transactions.get("native_windows_nontruncated")
        is all(row.get("transaction_chronology_nontruncated") is True for row in facts)
        and transactions.get("historical_full_source_parity")
        == link.get("validation", {}).get("status"),
        "current transaction window claim differs from pinned native review",
        errors,
    )
    strategy = payload.get("strategy_audit_coverage")
    audits = strategy.get("audits") if isinstance(strategy, dict) else None
    audit_by_scope = {
        f"{row.get('tenant_session_id')}:{row.get('account_id')}": row
        for row in audits
        if isinstance(row, dict)
    } if isinstance(audits, list) else {}
    strategy_scopes = {
        (str(row.get("tenant_session_id") or ""), str(row.get("account_id") or ""))
        for row in strategy.get("exact_scopes", [])
        if isinstance(row, dict)
    } if isinstance(strategy, dict) and isinstance(strategy.get("exact_scopes"), list) else set()
    _require(
        isinstance(strategy, dict)
        and strategy.get("artifact") == "PER_ACCOUNT_STRATEGY_AUDIT_COVERAGE"
        and strategy.get("status")
        == ("LIVE_REFRESH_VERIFIED_REVIEW_REQUIRED" if fresh else "STALE_READBACK_REVIEW_REQUIRED")
        and strategy.get("live_refresh_verified") is fresh
        and strategy.get("broker_mutation") is False
        and strategy.get("trade_authority") is False
        and isinstance(audits, list)
        and len(audits) == len(accounts)
        and strategy_scopes == FIVE_ROLE_NATIVE_SCOPE
        and len(strategy.get("exact_scopes", [])) == len(FIVE_ROLE_NATIVE_SCOPE)
        and set(audit_by_scope) == set(accounts),
        "current strategy audit summary omits an exact account or overstates freshness",
        errors,
    )
    for scope, account in accounts.items():
        audit = audit_by_scope.get(scope)
        if not isinstance(audit, dict):
            continue
        fact = account["facts"]
        position = audit.get("position_audit")
        stop = audit.get("stop_audit")
        _require(
            audit.get("source_binding") == account.get("source_binding")
            and isinstance(position, dict)
            and position.get("row_count") == fact.get("position_strategy_row_count")
            and position.get("recorded_count") == fact.get("position_strategy_recorded_count")
            and position.get("governance_complete") == fact.get("position_governance_complete")
            and position.get("classification_complete") == fact.get("position_protection_classification_complete")
            and position.get("zero_sell_material_count") == fact.get("position_zero_sell_material_count")
            and position.get("review_required") == fact.get("recent_fill_review_status")
            and isinstance(stop, dict)
            and stop.get("row_count") == fact.get("stop_strategy_row_count")
            and stop.get("recorded_count") == fact.get("stop_strategy_recorded_count")
            and stop.get("complete") == fact.get("stop_strategy_complete"),
            f"current strategy audit summary differs from bound source: {scope}",
            errors,
        )
    reconciliation = payload.get("current_live_reconciliation")
    _require(
        isinstance(reconciliation, dict)
        and reconciliation.get("as_of") == as_of
        and reconciliation.get("current_five_role_release") == link
        and reconciliation.get("native_accounts_sha256") == review.get("accounts_sha256")
        and reconciliation.get("status")
        == ("CURRENT_SOURCE_BOUND_REVIEW_OPEN" if fresh else "STALE_SOURCE_BOUND_REVIEW_OPEN"),
        "current live reconciliation differs from pinned release or account digest",
        errors,
    )


def _validate_current_incomplete(payload: dict[str, Any]) -> list[str]:
    """Validate a current, honest partial audit without legacy fixed counts."""

    errors: list[str] = []
    _require(
        payload.get("artifact") == "PORTFOLIO_REQUIREMENT_LEVEL_COMPLETION_AUDIT"
        and payload.get("complete") is False
        and payload.get("overall_status") == "INCOMPLETE_CURRENT_REVIEW_GATES_OPEN"
        and payload.get("goal_completion_claim") is False,
        "current audit must remain explicitly incomplete",
        errors,
    )
    _require(
        payload.get("broker_mutation") is False
        and payload.get("registry_mutation") is False,
        "current audit must remain read-only",
        errors,
    )
    control = payload.get("current_control_state")
    _require(
        isinstance(control, dict)
        and control.get("broker_mutation") is False
        and control.get("paper_mutation") is False
        and control.get("trade_authority") is False
        and control.get("live_authorization")
        == {render_scope_text("__PRIMARY_TENANT__"): False, render_scope_text("__SECONDARY_TENANT__"): False},
        "current audit account authority is not off for both exact tenants",
        errors,
    )
    _validate_five_role_current_release(
        payload, errors, require_present=True, require_clean=False
    )
    _validate_current_buyback_link(payload, errors, require_clean=False)
    _validate_sold_marker_recovery_link(payload, errors, require_clean=False)
    _validate_full_history_governance_link(
        payload, errors, require_present=False, require_clean=False
    )
    _validate_current_native_review(payload, errors)
    _validate_current_review_sections(payload, errors)
    _validate_current_derived_claims(payload, errors)
    blockers = payload.get("completion_blockers")
    _require(
        isinstance(blockers, list)
        and bool(blockers)
        and all(
            isinstance(row, dict)
            and bool(str(row.get("id") or "").strip())
            and bool(str(row.get("condition_to_close") or "").strip())
            for row in blockers
        ),
        "current audit blockers must remain explicit",
        errors,
    )
    link = payload.get("current_five_role_release")
    if isinstance(link, dict) and isinstance(blockers, list):
        _require(
            not any(
                row.get("id") == "B9"
                and row.get("type") == "FULL_HISTORY_CANONICAL_PARITY_GAP"
                for row in blockers
                if isinstance(row, dict)
            ),
            "schema-3 pinned canonical/mirror cannot inherit legacy schema-1 B9 diagnostics",
            errors,
        )
        _require(
            any(
                row.get("id") == "B13"
                and row.get("type") == "CURRENT_REVIEW_EVIDENCE_UNAVAILABLE"
                for row in blockers
                if isinstance(row, dict)
            ),
            "current independent review inputs require B13 blocker",
            errors,
        )
    review = payload.get("current_native_review")
    accounts = review.get("accounts") if isinstance(review, dict) else None
    if isinstance(accounts, dict) and isinstance(blockers, list):
        missing_audit_facts = {
            field
            for account in accounts.values()
            if isinstance(account, dict)
            for field in (
                CURRENT_NATIVE_OPTIONAL_AUDIT_COUNTS
                | CURRENT_NATIVE_OPTIONAL_AUDIT_FLAGS
            )
            if isinstance(account.get("facts"), dict)
            and account["facts"].get(field) is None
        }
        b15 = [
            row
            for row in blockers
            if isinstance(row, dict)
            and row.get("id") == "B15"
            and row.get("type") == "CURRENT_NATIVE_AUDIT_FACTS_UNAVAILABLE"
        ]
        _require(
            bool(missing_audit_facts) == bool(b15)
            and len(b15) <= 1
            and (
                not missing_audit_facts
                or all(field in str(b15[0].get("item") or "") for field in missing_audit_facts)
            ),
            "current native unknown audit facts require exact B15 blocker",
            errors,
        )
        stale = review.get("freshness") == "STALE"
        b14 = [
            row
            for row in blockers
            if isinstance(row, dict)
            and row.get("id") == "B14"
            and row.get("type") == "PINNED_NATIVE_SOURCE_STALE"
        ]
        _require(
            stale == bool(b14) and len(b14) <= 1,
            "stale native source requires exact B14 blocker",
            errors,
        )
    requirements = payload.get("requirements")
    _require(
        isinstance(requirements, list)
        and len(requirements) == len(REQUIRED_REQUIREMENTS)
        and {row.get("id") for row in requirements if isinstance(row, dict)}
        == REQUIRED_REQUIREMENTS,
        "current audit requirement coverage must be exactly R1-R8",
        errors,
    )
    if isinstance(requirements, list):
        for row in requirements:
            if not isinstance(row, dict):
                continue
            _require(
                str(row.get("status") or "").upper() not in TERMINAL_STATUSES
                and bool(str(row.get("remaining_proof") or "").strip()),
                f"current audit requirement remains unproven: {row.get('id')}",
                errors,
            )
    return errors


def _validate_completed(payload: dict[str, Any]) -> list[str]:
    """Validate the positive completion contract after live evidence exists."""

    errors: list[str] = []
    _require(payload.get("artifact") == "PORTFOLIO_REQUIREMENT_LEVEL_COMPLETION_AUDIT", "audit artifact id missing", errors)
    _require(payload.get("complete") is True, "completed audit must set complete=true", errors)
    _require(payload.get("overall_status") == "COMPLETE", "completed audit must set overall_status=COMPLETE", errors)
    _require(payload.get("goal_completion_claim") is True, "completed audit must set goal_completion_claim=true", errors)
    _require(payload.get("broker_mutation") is False, "broker mutation must remain false", errors)
    _require(payload.get("registry_mutation") is False, "registry mutation must remain false", errors)

    control = payload.get("current_control_state", {})
    _require(control.get("broker_mutation") is False, "current broker mutation flag must be false", errors)
    _require(control.get("paper_mutation") is False, "current paper mutation flag must be false", errors)
    _require(control.get("trade_authority") is False, "current trade authority flag must be false", errors)
    _require(
        control.get("live_authorization") == {render_scope_text("__PRIMARY_TENANT__"): False, render_scope_text("__SECONDARY_TENANT__"): False},
        "current live authorization must be off for both tenants",
        errors,
    )
    _require(control.get("live_state_current") is True, "completed audit must use current live state", errors)
    _require(
        control.get("live_refresh_required_before_action") is False,
        "completed audit must not retain a live-refresh gate",
        errors,
    )
    _validate_current_buyback_link(payload, errors, require_clean=True)
    _validate_sold_marker_recovery_link(payload, errors, require_clean=True)
    _validate_r19_narrative_parity(payload, errors)
    _validate_five_role_current_release(
        payload,
        errors,
        require_present=True,
        require_clean=True,
    )
    _validate_full_history_governance_link(
        payload,
        errors,
        require_present=True,
        require_clean=True,
    )

    audit_coverage = payload.get("strategy_audit_coverage", {})
    _require(
        audit_coverage.get("artifact") == "PER_ACCOUNT_STRATEGY_AUDIT_COVERAGE",
        "per-account strategy audit coverage link is missing",
        errors,
    )
    _require(
        audit_coverage.get("live_refresh_verified") is True,
        "completed audit requires verified live refresh",
        errors,
    )
    expected_audit_keys = {
        (tool, tenant, account)
        for tool in ("avanza_position_strategy_audit", "avanza_stoploss_strategy_audit")
        for tenant, account in ((render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")), (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")))
    }
    actual_audit_keys = {
        (row.get("tool"), row.get("tenant_session_id"), row.get("account_id"))
        for row in audit_coverage.get("audits", [])
    }
    _require(actual_audit_keys == expected_audit_keys, "completed audit must contain four exact audit calls", errors)
    _require(
        all(row.get("current_run_status") in CURRENT_AUDIT_STATUSES for row in audit_coverage.get("audits", [])),
        "every exact position and stop audit must be recorded with zero relevant drift or error",
        errors,
    )
    _validate_sold_marker_strategy_reconciliation(payload, errors, require_clean=True)

    strategy = payload.get("strategy_coverage", {})
    strategy_instruments, strategy_accounts = _validate_strategy_count_parity(payload, errors)
    _require(strategy.get("generic_recommendation_rows_remaining") == 0, "strategy generic recommendations must be zero", errors)
    _require(
        "0 stop/order error rows" in str(strategy.get("current_drift_or_error_rows", "")),
        "strategy drift summary must report zero stop/order error rows",
        errors,
    )

    controls = payload.get("portfolio_control_coverage", {})
    _validate_factor_strategy_parity(payload, errors, strategy_instruments, strategy_accounts)
    for label, control_payload in controls.items():
        if not isinstance(control_payload, dict):
            continue
        freshness = control_payload.get("freshness", {})
        if label == "buyback":
            _require(
                control_payload.get("role") == "HISTORICAL_STAMPED_SNAPSHOT"
                and control_payload.get("historical_snapshot") is True,
                "historical buyback snapshot role is missing",
                errors,
            )
            _require(
                freshness.get("status") == "STAMPED_REVIEW_SNAPSHOT"
                and freshness.get("live_refresh_verified") is False,
                "historical buyback snapshot must remain stamped and non-current",
                errors,
            )
            continue
        _require(
            freshness.get("live_state_current") is True and freshness.get("live_refresh_verified") is True,
            f"{label} control must be reconciled to current live state",
            errors,
        )
        _require(
            freshness.get("requires_new_scoped_live_refresh_before_action") is False,
            f"{label} control must not retain a live-refresh gate",
            errors,
        )

    buyback = controls.get("buyback", {})
    _require(buyback.get("artifact") == "PORTFOLIO_BUYBACK_DAILY_COVERAGE", "buyback coverage link is missing", errors)
    _require(buyback.get("historical_snapshot") is True, "buyback historical snapshot marker is missing", errors)

    reconciliation = controls.get("artifact_reconciliation", {})
    _require(
        reconciliation.get("status") in {"RECONCILED_CURRENT_COUNTS", "RECONCILED_CURRENT_LIVE_STATE"},
        "cross-artifact reconciliation must be current and reconciled",
        errors,
    )
    delta = reconciliation.get("count_delta_live_minus_pending")
    if isinstance(delta, dict):
        _require(
            all(value == 0 for value in delta.values()),
            "current live and pending order counts must reconcile to zero delta",
            errors,
        )

    forward_kpi = controls.get("forward_kpi", {})
    _require(
        forward_kpi.get("forward_outcome_proven") is True,
        "forward outcome evidence must be proven before completion",
        errors,
    )
    _require(
        forward_kpi.get("completed_forward_scorecard_measures") == forward_kpi.get("scorecard_measure_count"),
        "all forward scorecard measures must be completed",
        errors,
    )

    transaction = payload.get("transaction_coverage", {})
    _require(
        transaction.get("requires_new_scoped_live_refresh_before_action") is False,
        "transaction coverage must not retain a live-refresh gate",
        errors,
    )
    _require(transaction.get("source_raw_rows_available") is True, "raw transaction rows must be available", errors)
    _require(
        transaction.get("same_day_buy_fill_attribution") not in {None, "REQUIRES_NEW_SCOPED_LIVE_REFRESH"},
        "same-day BUY attribution must be proven",
        errors,
    )

    scheduler = payload.get("scheduler_coverage", {})
    _require(
        scheduler.get("requires_new_scoped_live_refresh_before_action") is False,
        "scheduler coverage must not retain a live-refresh gate",
        errors,
    )
    _require(int(scheduler.get("terminal_rows_in_active_section", 0) or 0) == 0, "terminal scheduler rows must be archived", errors)

    catalyst = payload.get("catalyst_coverage", {})
    _require(
        catalyst.get("requires_new_scoped_live_refresh_before_action") is False,
        "catalyst coverage must not retain a live-refresh gate",
        errors,
    )

    blockers = payload.get("completion_blockers")
    _require(blockers == [], "completed audit must have no completion blockers", errors)
    requirements = payload.get("requirements", [])
    _require({row.get("id") for row in requirements if isinstance(row, dict)} == REQUIRED_REQUIREMENTS, "requirement coverage must be exactly R1-R8", errors)
    for row in requirements if isinstance(requirements, list) else []:
        _require(str(row.get("status", "")).upper() in TERMINAL_STATUSES, f"requirement {row.get('id')} is not terminal", errors)
        _require(not str(row.get("remaining_proof") or "").strip(), f"requirement {row.get('id')} retains remaining proof", errors)
    return errors


def _validate_incomplete(payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    _require(payload.get("artifact") == "PORTFOLIO_REQUIREMENT_LEVEL_COMPLETION_AUDIT", "audit artifact id missing", errors)
    _require(payload.get("complete") is False, "objective audit must remain incomplete", errors)
    _require(payload.get("overall_status") == "ACTIVE_NOT_COMPLETE", "audit must remain ACTIVE_NOT_COMPLETE", errors)
    _require(payload.get("goal_completion_claim") is False, "goal completion claim must remain false", errors)
    _require(payload.get("broker_mutation") is False, "broker mutation must remain false", errors)
    _require(payload.get("registry_mutation") is False, "registry mutation must remain false", errors)

    audit_coverage = payload.get("strategy_audit_coverage", {})
    _require(
        audit_coverage.get("artifact") == "PER_ACCOUNT_STRATEGY_AUDIT_COVERAGE",
        "per-account strategy audit coverage link is missing",
        errors,
    )
    audit_is_current = (
        audit_coverage.get("status") == "LIVE_REFRESH_VERIFIED_REVIEW_REQUIRED"
        and audit_coverage.get("live_refresh_verified") is True
    )
    audit_is_unavailable = (
        audit_coverage.get("status") == "REQUIRES_NEW_SCOPED_LIVE_REFRESH"
        and audit_coverage.get("live_refresh_verified") is False
    )
    _require(audit_is_current or audit_is_unavailable, "per-account strategy audit coverage state is invalid", errors)
    expected_audit_keys = {
        (tool, tenant, account)
        for tool in ("avanza_position_strategy_audit", "avanza_stoploss_strategy_audit")
        for tenant, account in ((render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")), (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__")))
    }
    actual_audit_keys = {
        (row.get("tool"), row.get("tenant_session_id"), row.get("account_id"))
        for row in audit_coverage.get("audits", [])
    }
    _require(actual_audit_keys == expected_audit_keys, "per-account audit coverage must contain four exact audit calls", errors)
    if audit_is_unavailable:
        _require(
            all(row.get("current_run_status") == "NOT_RUN_SESSION_UNAVAILABLE" for row in audit_coverage.get("audits", [])),
            "per-account audit coverage must not imply an unexecuted audit passed",
            errors,
        )
    else:
        _require(
            all(
                row.get("tenant_session_id") in {render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__SECONDARY_TENANT__")}
                and row.get("account_id") in {render_scope_text("__PRIMARY_ACCOUNT__"), render_scope_text("__SECONDARY_ACCOUNT__")}
                and row.get("tool") in {"avanza_position_strategy_audit", "avanza_stoploss_strategy_audit"}
                for row in audit_coverage.get("audits", [])
            ),
            "current per-account audit coverage must contain only exact scoped calls",
            errors,
        )
        _require(
            sum(row.get("tool") == "avanza_position_strategy_audit" for row in audit_coverage.get("audits", [])) == 2
            and sum(row.get("tool") == "avanza_stoploss_strategy_audit" for row in audit_coverage.get("audits", [])) == 2,
            "current per-account audit coverage must contain two position and two stop audits",
            errors,
        )
        _require(
            all(row.get("unresolved_mismatch_count", 0) == 0 for row in audit_coverage.get("audits", []) if row.get("tool") == "avanza_position_strategy_audit")
            and all(row.get("error_count", 0) == 0 for row in audit_coverage.get("audits", []) if row.get("tool") == "avanza_stoploss_strategy_audit"),
            "current per-account audits must have no unresolved position mismatch or stop error",
            errors,
        )
        exception_metadata = audit_coverage.get("holding_only_exception_metadata", {})
        _require(
            exception_metadata.get("status") == "COMPLETE"
            and exception_metadata.get("count") == exception_metadata.get("expected_count"),
            "acknowledged holding-only exceptions must have complete metadata",
            errors,
        )
        for entry in exception_metadata.get("entries", []):
            _require(
                entry.get("metadata_status") == "COMPLETE"
                and bool(entry.get("owner"))
                and bool(entry.get("reason"))
                and bool(entry.get("review_due"))
                and entry.get("allowed_mismatches") == ["holding"]
                and entry.get("rebaseline_authorized") is False,
                f"holding-only exception metadata is incomplete for {entry.get('orderbook_id')}",
                errors,
            )
    _validate_sold_marker_strategy_reconciliation(payload, errors, require_clean=False)

    control = payload.get("current_control_state", {})
    _require(control.get("broker_mutation") is False, "current broker mutation flag must be false", errors)
    _require(control.get("paper_mutation") is False, "current paper mutation flag must be false", errors)
    _require(control.get("trade_authority") is False, "current trade authority flag must be false", errors)
    _require(
        control.get("live_authorization") == {render_scope_text("__PRIMARY_TENANT__"): False, render_scope_text("__SECONDARY_TENANT__"): False},
        "current live authorization must be off for both tenants",
        errors,
    )
    _validate_current_buyback_link(payload, errors, require_clean=False)
    _validate_sold_marker_recovery_link(payload, errors, require_clean=False)
    _validate_r19_narrative_parity(payload, errors)
    _validate_five_role_current_release(
        payload,
        errors,
        require_present=False,
        require_clean=False,
    )
    _validate_full_history_governance_link(
        payload,
        errors,
        require_present=False,
        require_clean=False,
    )

    strategy = payload.get("strategy_coverage", {})
    strategy_instruments, strategy_accounts = _validate_strategy_count_parity(payload, errors)
    _require(strategy.get("generic_recommendation_rows_remaining") == 0, "strategy generic recommendations must be zero", errors)
    _require(
        "0 stop/order error rows" in str(strategy.get("current_drift_or_error_rows", "")),
        "strategy drift summary must report zero stop/order error rows",
        errors,
    )

    controls = payload.get("portfolio_control_coverage", {})
    for label, control_payload in controls.items():
        if not isinstance(control_payload, dict):
            continue
        freshness = control_payload.get("freshness", {})
        if label == "buyback":
            _require(
                control_payload.get("role") == "HISTORICAL_STAMPED_SNAPSHOT"
                and control_payload.get("historical_snapshot") is True,
                "historical buyback snapshot role is missing",
                errors,
            )
            _require(
                freshness.get("status") == "STAMPED_REVIEW_SNAPSHOT",
                "historical buyback control freshness must remain stamped",
                errors,
            )
            _require(
                freshness.get("live_refresh_verified") is False
                and freshness.get("requires_new_scoped_live_refresh_before_action") is True,
                "historical buyback control must remain non-current and refresh-gated",
                errors,
            )
            continue
        _require(
            freshness.get("status") == "STAMPED_ANALYSIS_SNAPSHOT",
            f"{label} control freshness must be stamped analysis snapshot",
            errors,
        )
        _require(
            freshness.get("live_state_current") is False
            and freshness.get("live_refresh_verified") is False
            and freshness.get("requires_new_scoped_live_refresh_before_action") is True,
            f"{label} control freshness must remain non-current and refresh-gated",
            errors,
        )
    _validate_factor_strategy_parity(payload, errors, strategy_instruments, strategy_accounts)
    pending = controls.get("pending_order", {})
    historical = governance_expectation("portfolio_controls")
    pending_counts = historical["pending_order_counts"]
    _require(pending.get("artifact") == "PORTFOLIO_PENDING_ORDER_IMPLEMENTATION", "pending-order coverage link is missing", errors)
    _require(pending.get("active_rows") == pending_counts["active_rows"] and pending.get("unique_stop_ids") == pending_counts["active_rows"], "pending-order unique active rows differ from trusted history", errors)
    _require(pending.get("buy_rows") == pending_counts["buy_rows"] and pending.get("sell_rows") == pending_counts["sell_rows"], "pending-order BUY/SELL coverage differs from trusted history", errors)
    _require(pending.get("generic_implementation_rows") == 0, "pending-order generic implementation rows must be zero", errors)
    _require(pending.get("all_strategy_intents_recorded") is True, "pending-order strategy intents must be complete", errors)
    displacement = controls.get("displacement", {})
    _require(displacement.get("artifact") == "PORTFOLIO_CAPITAL_DISPLACEMENT", "displacement coverage link is missing", errors)
    _require(displacement.get("rows") == historical["displacement_rows"], "displacement coverage differs from trusted history", errors)
    _require(displacement.get("candidate_before_cancellation_remains_binding") is True, "candidate-before-cancellation must remain binding", errors)
    risk = controls.get("risk", {})
    _require(risk.get("artifact") == "PORTFOLIO_RISK_GOVERNANCE", "risk coverage link is missing", errors)
    _require(risk.get("authorization") == "ANALYSIS_AND_POLICY_ONLY", "risk coverage must remain analysis-only", errors)
    _require(risk.get("hard_churn_brake_active") is True, "risk coverage must keep hard churn brake active", errors)
    buyback = controls.get("buyback", {})
    _require(buyback.get("artifact") == "PORTFOLIO_BUYBACK_DAILY_COVERAGE", "buyback coverage link is missing", errors)
    _require(buyback.get("historical_snapshot") is True, "buyback historical snapshot marker is missing", errors)
    expected_buyback = governance_expectation("daily_coverage")
    _require(buyback.get("candidate_rows") == expected_buyback["candidate_rows"], "historical buyback snapshot candidate count differs from trusted history", errors)
    _require(
        buyback.get(render_scope_text("__PRIMARY_TENANT___rows")) == expected_buyback["primary_rows"]
        and buyback.get(render_scope_text("__SECONDARY_TENANT___rows")) == expected_buyback["secondary_rows"],
        "historical buyback snapshot account row counts differ from trusted history",
        errors,
    )
    for field in ("one_share_rows", "low_sek_rows", "without_active_buy_rows"):
        _require(buyback.get(field) == expected_buyback[field], f"historical buyback snapshot {field} differs from trusted history", errors)
    _require(
        {
            key: expected_buyback[key]
            for key in ("ladder_dormant", "ledger_only", "ladder_gaps", "repair_required", "named_exceptions")
        }
        == {key: buyback.get(key) for key in ("ladder_dormant", "ledger_only", "ladder_gaps", "repair_required", "named_exceptions")},
        "buyback coverage state counts are incomplete",
        errors,
    )
    buy_governance = controls.get("buy_governance", {})
    _require(
        buy_governance.get("artifact") == "PORTFOLIO_ACTIVE_BUY_GOVERNANCE_AUDIT",
        "active-buy governance coverage link is missing",
        errors,
    )
    _require(
        all(buy_governance.get(key) == value for key, value in historical["buy_governance_counts"].items()),
        "active-buy governance counts are incomplete",
        errors,
    )
    _require(buy_governance.get("validated_ladder_count") == 0, "active-buy governance must report zero validated ladders", errors)
    _require(len(buy_governance.get("relative_child_cap_defects", [])) == historical["relative_child_cap_defects"], "relative-child cap defects must remain explicit", errors)
    forward_kpi = controls.get("forward_kpi", {})
    _require(
        forward_kpi.get("artifact") == "PORTFOLIO_FORWARD_KPI_COVERAGE_AUDIT",
        "forward KPI coverage link is missing",
        errors,
    )
    _require(
        forward_kpi.get("status") == "INCOMPLETE_OUTCOME_EVIDENCE"
        and forward_kpi.get("scorecard_measure_count") == 12
        and forward_kpi.get("completed_forward_scorecard_measures") == 0
        and forward_kpi.get("forward_outcome_proven") is False,
        "forward KPI outcome proof must remain explicitly incomplete",
        errors,
    )
    _require(
        forward_kpi.get("hard_churn_brake_active") is True
        and forward_kpi.get("freshness", {}).get("live_refresh_verified") is False
        and forward_kpi.get("freshness", {}).get("requires_new_scoped_live_refresh_before_action") is True,
        "forward KPI coverage must remain refresh-gated with hard churn active",
        errors,
    )
    reconciliation = controls.get("artifact_reconciliation", {})
    _require(
        reconciliation.get("artifact") == "PORTFOLIO_CONTROL_ARTIFACT_RECONCILIATION",
        "cross-artifact reconciliation link is missing",
        errors,
    )
    _require(
        reconciliation.get("status") == "BLOCKED_STALE_ARTIFACT_CONTRADICTION",
        "stale active-row contradiction must remain explicitly blocked",
        errors,
    )
    _require(
        reconciliation.get("live_reconciliation_counts") == historical["live_reconciliation_counts"]
        and reconciliation.get("pending_order_counts") == pending_counts
        and reconciliation.get("count_delta_live_minus_pending") == historical["count_delta_live_minus_pending"],
        "stale active-row contradiction counts are not preserved",
        errors,
    )

    transaction = payload.get("transaction_coverage", {})
    _require(
        transaction.get("artifact") == "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT",
        "transaction coverage link is missing",
        errors,
    )
    _require(
        transaction.get("status") in {
            "HISTORICAL_SUMMARY_RECONCILED_RECENT_LIVE_READBACK_REQUIRED",
            "LIVE_SCOPED_REFRESH_RAW_SOURCE_GAP",
            "EXACT_ACCOUNT_RAW_SOURCE_VERIFIED",
        },
        "transaction coverage status is not a recognized fail-closed state",
        errors,
    )
    _require(
        strategy_accounts is not None
        and transaction.get("historical_account_position_rows") == strategy_accounts,
        "transaction coverage account-position count must equal the current strategy universe",
        errors,
    )
    transaction_live = transaction.get("status") == "LIVE_SCOPED_REFRESH_RAW_SOURCE_GAP"
    transaction_raw_verified = transaction.get("status") == "EXACT_ACCOUNT_RAW_SOURCE_VERIFIED"
    _require(
        transaction.get("same_day_buy_fill_attribution")
        == ("PROVEN_SCOPED_RECONCILIATION" if transaction_live or transaction_raw_verified else "REQUIRES_NEW_SCOPED_LIVE_REFRESH"),
        "same-day transaction attribution state is inconsistent",
        errors,
    )
    _require(
        transaction.get("source_raw_rows_available") is transaction_raw_verified,
        "transaction raw-source availability must match the verified evidence state",
        errors,
    )
    _require(
        transaction.get("same_day_buy_fill_review_status")
        == ("PROVEN_SCOPED_RECONCILIATION" if transaction_live or transaction_raw_verified else "NOT_PROVABLE_FROM_STAMPED_SUMMARY"),
        "same-day transaction review status is inconsistent",
        errors,
    )
    if transaction_raw_verified:
        expected_scopes = {(render_scope_text("__PRIMARY_TENANT__"), render_scope_text("__PRIMARY_ACCOUNT__")), (render_scope_text("__SECONDARY_TENANT__"), render_scope_text("__SECONDARY_ACCOUNT__"))}
        raw_accounts = transaction.get("raw_account_coverage", [])
        actual_scopes = {
            (str(row.get("tenant_session_id")), str(row.get("account_id")))
            for row in raw_accounts
            if isinstance(row, dict)
        }
        _require(
            actual_scopes == expected_scopes
            and transaction.get("raw_row_shape_verified") is True
            and all(
                isinstance(row, dict)
                and row.get("exact_account_scope") is True
                and row.get("truncation_risk") is False
                and int(row.get("raw_rows", -1)) == int(row.get("returned_rows", -2))
                for row in raw_accounts
            ),
            "exact-account raw transaction coverage is incomplete or truncated",
            errors,
        )
    actual_manual_exits = {
        (row.get("tenant_session_id"), row.get("account_id"), row.get("ticker")): row.get("quantity")
        for row in transaction.get("manual_exit_rows", [])
    }
    _require(actual_manual_exits == EXPECTED_MANUAL_EXITS, "central audit manual-exit identities or quantities are incomplete", errors)
    refresh_required = any(
        payload.get(section, {}).get("requires_new_scoped_live_refresh_before_action") is True
        for section in ("transaction_coverage", "scheduler_coverage", "catalyst_coverage")
    )
    if refresh_required:
        _require(
            control.get("live_refresh_required_before_action") is True,
            "live refresh requirement must be explicit",
            errors,
        )
        current_scoped_refresh = (
            control.get("live_state_current") is True
            and control.get("live_checkpoint_status") == "CURRENT_SCOPED_LIVE_REFRESH_BUT_OTHER_GATES_OPEN"
        )
        stale_scoped_refresh = (
            control.get("live_state_current") is False
            and control.get("live_checkpoint_status") == "STAMPED_SNAPSHOT_REQUIRES_NEW_SCOPED_REFRESH"
        )
        _require(
            current_scoped_refresh or stale_scoped_refresh,
            "live checkpoint status must accurately describe current or unavailable refresh state",
            errors,
        )

    scheduler = payload.get("scheduler_coverage", {})
    _require(
        scheduler.get("artifact") == "PORTFOLIO_SCHEDULER_COVERAGE_AUDIT",
        "scheduler coverage link is missing",
        errors,
    )
    _require(
        scheduler.get("canonical_approval_c_rows") == historical["canonical_approval_c_rows"],
        "scheduler coverage must report the trusted canonical Approval C row count",
        errors,
    )
    _require(
        scheduler.get("requires_new_scoped_live_refresh_before_action") is True,
        "scheduler coverage must remain pending live refresh",
        errors,
    )
    if int(scheduler.get("terminal_rows_in_active_section", 0) or 0) > 0:
        archive = scheduler.get("archive_proposal", {})
        _require(
            archive.get("status") == "AWAITING_USER_SCHEDULER_AUTHORITY",
            "scheduler archive proposal must remain pending explicit authority",
            errors,
        )
        _require(
            archive.get("destination") == "Completed Archive"
            and archive.get("preserve_planned_action_semantics") is True,
            "scheduler archive proposal must preserve destination and action semantics",
            errors,
        )
        _require(
            len(archive.get("row_ids", [])) == int(scheduler.get("terminal_rows_in_active_section", 0) or 0),
            "scheduler archive proposal must cover every terminal active row",
            errors,
        )

    catalyst = payload.get("catalyst_coverage", {})
    _require(
        catalyst.get("artifact") == "PORTFOLIO_CATALYST_COVERAGE_AUDIT",
        "catalyst coverage link is missing",
        errors,
    )
    _require(
        isinstance(catalyst.get("verified_upcoming_rows"), int)
        and catalyst.get("verified_upcoming_rows") >= 0
        and isinstance(catalyst.get("unverified_upcoming_rows"), int)
        and catalyst.get("unverified_upcoming_rows") >= 0,
        "catalyst coverage counts are invalid",
        errors,
    )
    _require(
        catalyst.get("stale_unverified_rows") == 0
        and catalyst.get("publication_state_current") is True,
        "catalyst publication state retains a stale unverified contradiction",
        errors,
    )
    _require(
        catalyst.get("requires_new_scoped_live_refresh_before_action") is True,
        "catalyst coverage must remain pending live refresh",
        errors,
    )

    blockers = payload.get("completion_blockers", [])
    _require(isinstance(blockers, list) and bool(blockers), "completion blockers must remain explicit", errors)
    for blocker in blockers if isinstance(blockers, list) else []:
        _require(bool(blocker.get("id")), "completion blocker id missing", errors)
        _require(bool(blocker.get("condition_to_close")), "completion blocker close condition missing", errors)
    has_b4 = any(str(blocker.get("id")) == "B4" for blocker in blockers if isinstance(blocker, dict))
    if transaction_raw_verified:
        _require(not has_b4, "transaction evidence blocker B4 must close after exact raw verification", errors)
        _require(
            any(
                str(blocker.get("id")) == "B4"
                for blocker in payload.get("closed_blockers", [])
                if isinstance(blocker, dict)
            ),
            "closed transaction blocker B4 must retain its raw-recapture evidence",
            errors,
        )
    else:
        _require(has_b4, "transaction evidence blocker B4 must remain explicit", errors)
    _require(
        any(str(blocker.get("id")) == "B6" for blocker in blockers if isinstance(blocker, dict)),
        "per-account strategy audit blocker B6 must remain explicit",
        errors,
    )
    if _sold_marker_has_open_work(payload):
        _require(
            any(str(blocker.get("id")) == "B11" for blocker in blockers if isinstance(blocker, dict)),
            "complete-path sold-marker blocker B11 must remain explicit",
            errors,
        )
    if int(scheduler.get("terminal_rows_in_active_section", 0) or 0) > 0:
        _require(
            any(str(blocker.get("id")) == "B5" for blocker in blockers if isinstance(blocker, dict)),
            "scheduler archive blocker B5 must remain explicit",
            errors,
        )

    checks = payload.get("next_required_checks", [])
    _require(isinstance(checks, list) and bool(checks), "next required checks must remain explicit", errors)
    for check in checks if isinstance(checks, list) else []:
        _require(bool(check.get("date")), "next required check date missing", errors)
        _require(bool(check.get("purpose")), "next required check purpose missing", errors)

    requirements = payload.get("requirements", [])
    ids = {row.get("id") for row in requirements if isinstance(row, dict)}
    _require(ids == REQUIRED_REQUIREMENTS, "requirement coverage must be exactly R1-R8", errors)
    for row in requirements if isinstance(requirements, list) else []:
        _require(bool(row.get("requirement")), f"requirement text missing for {row.get('id')}", errors)
        _require(bool(row.get("status")), f"requirement status missing for {row.get('id')}", errors)
        _require(bool(row.get("remaining_proof")), f"remaining proof missing for {row.get('id')}", errors)
        _require(
            str(row.get("status", "")).upper() not in TERMINAL_STATUSES,
            f"requirement {row.get('id')} must not be marked terminal",
            errors,
        )
    return errors


def validate(payload: dict[str, Any]) -> list[str]:
    """Dispatch to the strict incomplete or positive completion contract."""

    if payload.get("complete") is True or payload.get("overall_status") == "COMPLETE":
        return _validate_completed(payload)
    if "current_native_review" in payload or "current_review_sections" in payload:
        return _validate_current_incomplete(payload)
    return _validate_incomplete(payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, help="Existing objective audit (default: newest dated audit).")
    parser.add_argument(
        "--publication-root",
        type=Path,
        help=(
            "Schema-2 five-role publication root. A completed audit must be "
            "read back from this root's current pointer."
        ),
    )
    parser.add_argument("--expected-current-release-id", help="Reject any other published release.")
    parser.add_argument(
        "--require-complete",
        action="store_true",
        help="Fail unless the audit proves the full objective complete.",
    )
    args = parser.parse_args()
    if args.expected_current_release_id is not None and args.publication_root is None:
        parser.error("--expected-current-release-id requires --publication-root")
    path = ROOT / args.audit if args.audit is not None else latest_audit_path()
    if path.is_symlink() or not path.is_file():
        print(f"[goal-audit] missing or linked: {path}")
        return 2
    try:
        payload = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        print(f"[goal-audit] FAIL: cannot read audit: {exc}")
        return 1
    if not isinstance(payload, dict):
        print("[goal-audit] FAIL: audit must be a JSON object")
        return 1
    errors = validate(payload)
    current_review = (
        "current_native_review" in payload or "current_review_sections" in payload
    )
    if args.publication_root is not None and not current_review and payload.get("complete") is not True:
        errors.append("pinned structural verification requires a release-bound current audit, not a historical diagnostic")
    if payload.get("complete") is True or current_review or args.publication_root is not None:
        publication_root = args.publication_root
        if publication_root is None:
            errors.append(
                "current audit requires schema-2 current-pointer readback via --publication-root"
            )
        else:
            if not publication_root.is_absolute():
                publication_root = ROOT / publication_root
            link = payload.get("current_five_role_release", {})
            audit_release_id = link.get("release_id") if isinstance(link, dict) else None
            if not _is_sha256(audit_release_id):
                print("[goal-audit] FAIL: audit has no published release identity")
                return 1
            expected_release_id = args.expected_current_release_id
            if expected_release_id is None:
                expected_release_id = audit_release_id
            elif expected_release_id != audit_release_id:
                print("[goal-audit] FAIL: audit differs from expected current release")
                return 1
            try:
                try:
                    from scripts.enrich_r17_economic_classification import (
                        read_pinned_five_role_governance_release,
                    )
                    from scripts.enrich_goal_completion_transaction_gate import (
                        _five_role_current_release_link,
                        _current_native_review,
                    )
                except ModuleNotFoundError:
                    from enrich_r17_economic_classification import (  # type: ignore[no-redef]
                        read_pinned_five_role_governance_release,
                    )
                    from enrich_goal_completion_transaction_gate import (  # type: ignore[no-redef]
                        _five_role_current_release_link,
                        _current_native_review,
                    )

                pinned = read_pinned_five_role_governance_release(
                    publication_root,
                    expected_release_id=expected_release_id,
                )
                # Reconstructing the compact link validates all five roles and bound sources.
                current_link = _five_role_current_release_link(
                    pinned,
                    publication_root,
                    audit_evaluated_at=payload.get("generated_at"),
                )
                if current_link != link:
                    errors.append(
                        "current audit five-role link does not equal current-pointer readback"
                    )
                if current_review or payload.get("complete") is True:
                    expected_review = _current_native_review(current_link, payload.get("generated_at"))
                    _validate_current_native_account_readback(payload, errors)
                    if payload.get("current_native_review") != expected_review:
                        errors.append(
                            "current native review facts differ from pinned native source readback"
                        )
                now = datetime.now().astimezone()
                if payload.get("complete") is True:
                    validate_pinned_sell_assessment(pinned["roles"]["dynamic"], errors, require_clean=True)
                    if any(
                        not transaction_window_current(row["facts"], now)
                        for row in expected_review["accounts"].values()
                    ):
                        errors.append("completed audit requires current nontruncated exact-account transaction windows")
                    _validate_current_review_sections(payload, errors, require_complete=True)
                if payload.get("complete") is True or payload.get("current_native_review", {}).get("freshness") == "CURRENT":
                    native = current_link["native_source_generation"]
                    started = _aware_timestamp(native.get("evidence_started_at"))
                    audit_at = _aware_timestamp(payload.get("generated_at"))
                    if (
                        started is None or audit_at is None or not started <= audit_at <= now
                        or now - started > timedelta(seconds=native["max_age_seconds"])
                    ):
                        errors.append("current audit native evidence is stale or future-dated")
                require_current_release(publication_root, expected_release_id)
            except Exception as exc:
                errors.append(
                    "current audit current-pointer readback failed: "
                    f"{type(exc).__name__}: {exc}"
                )
    if errors:
        for error in errors:
            print(f"[goal-audit] FAIL: {error}")
        return 1
    if args.require_complete and payload.get("complete") is not True:
        print("[goal-audit] FAIL: objective remains incomplete")
        return 1
    if payload.get("complete") is True:
        print("[goal-audit] PASS: objective completion contract is proven")
    else:
        print("[goal-audit] PASS: objective remains explicitly incomplete and fail-closed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
