"""Synthetic account scenarios; inline dates, quantities and prices are test data.

Public ticker/orderbook values used by legacy contracts are not account holdings.
Explicit private-artifact integration cases retain their ignored-file dependencies.
"""

import copy
import hashlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from scripts.verify_goal_completion_audit import (
    _payload_sha256,
    _validate_position_audit_evidence,
    _validate_sold_marker_strategy_reconciliation,
    main,
    validate,
)
from scripts.enrich_goal_completion_transaction_gate import (
    _classify_native_under25_position,
    _current_native_review,
    _current_review_sections,
    _display_exact_quantity,
    _five_role_current_release_link,
    enrich,
)
from scripts.enrich_r17_economic_classification import (
    _five_role_generated_rows,
    normalize_five_role_governance_graph,
    publish_five_role_governance_release,
    read_pinned_five_role_governance_release,
)
from scripts.verify_buyback_ladder_artifact import (
    validate_five_role_governance_publication,
)


def no_reentry_decision(*, expires_at="2026-08-26T00:08:00+02:00", contradiction_status="NONE"):
    return {
        "decision_id": "secondary-200002-9005-2026-07-13-no-reentry",
        "tenant_session_id": "secondary",
        "account_id": "200002",
        "orderbook_id": "9005",
        "sale_date": "2026-07-13",
        "sold_quantity": 16,
        "closed_quantity": 16,
        "decision_at": "2026-08-18T18:00:00+02:00",
        "last_revalidated_at": "2026-08-19T00:08:00+02:00",
        "expires_at": expires_at,
        "decision_basis": "Current risk-off evidence rejects rebuilding this exact sold slice.",
        "thesis_evidence": "The current crypto-risk thesis remains intentionally risk-off.",
        "event_evidence": "No newer issuer or regulatory event reverses the risk-off decision.",
        "technical_evidence": "Regular-session structure has not passed the required reclaim gate.",
        "path_evidence": "The full authenticated post-sale path and maximum drawdown were reviewed.",
        "newer_evidence_reviewed": True,
        "contradiction_status": contradiction_status,
    }


def current_buyback_coverage():
    return {
        "artifact": "PORTFOLIO_BUYBACK_LIVE_COVERAGE",
        "source": "output/PORTFOLIO_BUYBACK_LIVE_COVERAGE_20260819_0006.json",
        "generated_at": "2026-08-19T00:04:46+02:00",
        "live_state_as_of": "2026-08-19T00:04:46+02:00",
        "authority": "REVIEW_ONLY",
        "broker_mutation_authorized": False,
        "universe_contract": (
            "Dynamic union of current holdings and exact account sales. "
            "No fixed historical candidate count is trusted."
        ),
        "scope": [
            {"tenant_session_id": "primary", "account_id": "100001", "label": "Account A"},
            {"tenant_session_id": "secondary", "account_id": "200002", "label": "Account B"},
        ],
        "live_governance": {
            "sessions_verified": True,
            "primary_unresolved_position_drift": 0,
            "secondary_unresolved_position_drift": 0,
            "authorization_off": {"primary": True, "secondary": True},
        },
        "row_count": 73,
        "summary": {
            "exact_account_rows": 73,
            "primary_rows": 30,
            "secondary_rows": 43,
            "current_one_share_rows": 42,
            "below_20000_sek_rows": 68,
            "full_exit_rows": 2,
            "buyback_coverage_state_counts": {
                "LADDER_ACTIVE": 5,
                "LADDER_DORMANT": 3,
                "LADDER_GAP": 1,
                "LEDGER_ONLY": 58,
                "NAMED_EXCEPTION": 4,
                "REPAIR_REQUIRED": 2,
            },
            "low_exposure_decision_counts": {
                "BUILD_REVIEW": 8,
                "EXIT_OR_NO_REENTRY_REVIEW": 2,
                "INTENTIONAL_MARKER_OR_CORE_HOLD": 55,
                "NAMED_EXCEPTION": 4,
                "NON_STOP_ELIGIBLE": 2,
                "REPAIR_REQUIRED": 2,
            },
            "percentage_ladders_with_supported_stages": 9,
            "percentage_not_set_rows": 64,
            "pending_r6a_cleanup_rows": 0,
        },
        "validation": {"status": "PASSED", "error_count": 0, "errors": []},
    }


def current_sold_marker_recovery():
    rows = [
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "instrument": "Synthetic Semiconductor Co",
            "orderbook_id": "9001",
            "sale_date": "2026-07-02",
            "sold_quantity": 11,
            "sale_attributed_active_buy_quantity": 0,
            "remaining_open_quantity": 11,
            "state": "REPAIR_REQUIRED_HISTORICAL_PATH_MISSED",
        },
        {
            "tenant_session_id": "secondary",
            "account_id": "200002",
            "instrument": "Synthetic Network Co",
            "orderbook_id": "9002",
            "sale_date": "2026-08-10",
            "sold_quantity": 98,
            "sale_attributed_active_buy_quantity": 0,
            "remaining_open_quantity": 98,
            "state": "REPAIR_REQUIRED_RECLAIM_OBSERVED_AWAITING_FULL_PREFLIGHT",
        },
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "instrument": "Synthetic Voice Co",
            "orderbook_id": "9003",
            "sale_date": "2026-07-28",
            "sold_quantity": 316,
            "sale_attributed_active_buy_quantity": 0,
            "remaining_open_quantity": 158,
            "state": "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET",
        },
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "instrument": "Synthetic Processor Co",
            "orderbook_id": "9004",
            "sale_date": "2026-07-28",
            "sold_quantity": 7,
            "sale_attributed_active_buy_quantity": 3,
            "remaining_open_quantity": 4,
            "state": "PARTIAL_SOLD_SLICE_RECOVERY_ACTIVE_DEEP_STAGE",
        },
    ]
    reconciliation_rows = [
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9001",
            "recovery_state": "REPAIR_REQUIRED_HISTORICAL_PATH_MISSED",
            "dynamic_row_found": True,
            "dynamic_buyback_coverage_state": "REPAIR_REQUIRED",
            "dynamic_low_exposure_decision": "REPAIR_REQUIRED",
            "dynamic_protection_classification": "REPAIR_REQUIRED",
            "dynamic_active_buy_volume": 0,
        },
        {
            "tenant_session_id": "secondary",
            "account_id": "200002",
            "orderbook_id": "9002",
            "recovery_state": "REPAIR_REQUIRED_RECLAIM_OBSERVED_AWAITING_FULL_PREFLIGHT",
            "dynamic_row_found": True,
            "dynamic_buyback_coverage_state": "REPAIR_REQUIRED",
            "dynamic_low_exposure_decision": "REPAIR_REQUIRED",
            "dynamic_protection_classification": "REPAIR_REQUIRED",
            "dynamic_active_buy_volume": 0,
        },
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "recovery_state": "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET",
            "dynamic_row_found": True,
            "dynamic_buyback_coverage_state": "LADDER_GAP",
            "dynamic_stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
            "dynamic_active_buy_volume": 0,
        },
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9004",
            "recovery_state": "PARTIAL_SOLD_SLICE_RECOVERY_ACTIVE_DEEP_STAGE",
            "dynamic_row_found": True,
            "dynamic_buyback_coverage_state": "LEDGER_ONLY",
            "dynamic_stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
            "dynamic_active_buy_volume": 3,
        },
    ]
    return {
        "artifact": "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
        "source": "output/PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_20260819_0010.json",
        "generated_at": "2026-08-19T00:10:00+02:00",
        "verified_at": "2026-08-19T00:15:00+02:00",
        "path_snapshot_at": "2026-08-19T00:05:00+02:00",
        "status": "ACTIVE_REPAIR_REQUIRED",
        "authority": {"broker_mutation": False, "paper_mutation": False, "trade_authority": False},
        "sources": ["output/PORTFOLIO_SOLD_MARKER_FULL_PATH_AUDIT_20260819_0005.json"],
        "controls": [
            "Evaluate the complete authenticated price path after every same-account sale.",
            "A rebound never erases a crossed but unserved stage.",
            "Durable metadata identifies the exact account and sale.",
            "PERCENTAGE_NOT_SET is fail-closed.",
            "An 8 percent sold-marker drawdown is a mandatory review alarm.",
            "Do not chase a rebound.",
            "No-reentry decisions expire and require exact-sale revalidation against newer evidence.",
        ],
        "row_count": 4,
        "summary": {
            "repair_required_missed_path_rows": 2,
            "percentage_not_set_open_rows": 1,
            "partial_sale_attributed_active_rows": 1,
            "explicit_no_reentry_rows": 0,
            "open_material_rows": 4,
            "remaining_open_quantity_across_material_rows": 271,
            "all_path_active_buy_attribution_gaps_after_registry_correction": 0,
            "silent_active_buy_attribution_gaps_in_material_rows": 0,
            "broker_mutations": 0,
        },
        "rows": rows,
        "dynamic_reconciliation": {
            "source": "output/PORTFOLIO_BUYBACK_LIVE_COVERAGE_20260819_0006.json",
            "generated_at": "2026-08-19T00:20:00+02:00",
            "row_count": 4,
            "rows": reconciliation_rows,
            "status": "PASSED",
            "error_count": 0,
            "errors": [],
        },
    }


def full_history_governance_link(*, repair_required=0):
    return {
        "artifact": "PORTFOLIO_FULL_HISTORY_GOVERNANCE_LINK",
        "schema_version": 1,
        "canonical": {
            "artifact": "PORTFOLIO_FULL_HISTORY_CANONICAL",
            "source": "output/PORTFOLIO_FULL_HISTORY_CANONICAL_20260903_2030.json",
            "generated_at": "2026-09-03T20:30:00+02:00",
            "payload_sha256": "a" * 64,
            "source_identity_count": 4,
            "effective_lineage_count": 4,
            "immutable_sale_lot_count": 4,
            "unique_sale_transaction_id_count": 4,
            "open_sale_lot_count": 0,
            "open_sale_quantity_exact": "0",
        },
        "dynamic_mirror": {
            "artifact": "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR",
            "source": "output/PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_20260903_2030.json",
            "generated_at": "2026-09-03T20:30:00+02:00",
            "payload_sha256": "b" * 64,
            "dynamic_row_count": 4,
            "mirrored_effective_lineage_count": 4,
            "mirrored_source_identity_count": 4,
            "mirrored_immutable_sale_lot_count": 4,
            "repair_required_row_count": repair_required,
        },
        "official_close": {
            "artifact": "PORTFOLIO_R376_OFFICIAL_CLOSE_REACHABILITY",
            "source": "output/PORTFOLIO_R376_OFFICIAL_CLOSE_REACHABILITY_20260902_2224.json",
            "generated_at": "2026-09-02T22:24:00+02:00",
            "payload_sha256": "c" * 64,
            "row_count": 2,
            "state_counts": {"FIRST_STAGE_NOT_REACHED": 2},
            "later_rebound_erases_crossing": False,
        },
        "raw_boundary": {
            "artifact": "PORTFOLIO_R386_FULL_RAW_BOUNDARY_AFTER_ETH_SETTLEMENT",
            "source": "output/PORTFOLIO_R386_FULL_RAW_BOUNDARY_20260903_1454.json",
            "generated_at": "2026-09-03T14:54:00+02:00",
            "payload_sha256": "d" * 64,
            "truncation_risk": False,
        },
        "validation": {"status": "PASSED", "error_count": 0, "errors": []},
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
        },
        "objective_complete": False,
    }


def five_role_current_release_link(
    *,
    completion_blocker_codes=None,
    target_build_source_id="synthetic-target-build-buy-1",
    target_build_quantity=25,
):
    release_id = "1" * 64
    source_bindings = [
        {
            "role": "native_mcp_bundle",
            "path": "output/current-native-mcp-bundle.json",
            "raw_sha256": "b" * 64,
            "payload_sha256": "c" * 64,
        },
        {
            "role": "native_mcp_receipt",
            "path": "output/current-native-mcp-receipt.json",
            "raw_sha256": "d" * 64,
            "payload_sha256": "e" * 64,
        },
        {
            "role": "terminal_withdrawal",
            "path": "output/current-terminal-withdrawal.json",
            "raw_sha256": "f" * 64,
            "payload_sha256": "0" * 64,
        },
    ]
    evaluation = "2026-10-15T10:00:00+02:00"
    account_semantic_roles = (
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
    account_bindings = [
        {
            "tenant_session_id": tenant,
            "account_id": account,
            "source_count": 13,
            "successful_source_count": 13,
            "authorization_off": True,
            "generated_at": "2026-10-15T09:59:00+02:00",
            "binding_role": "native_mcp_bundle",
            "path": source_bindings[0]["path"],
            "raw_sha256": source_bindings[0]["raw_sha256"],
            "payload_sha256": source_bindings[0]["payload_sha256"],
            "semantic_source_roles": list(account_semantic_roles),
            "semantic_source_bindings": semantic_bindings,
            "semantic_source_binding_set_sha256": _payload_sha256(
                semantic_bindings
            ),
        }
        for tenant, account in (("secondary", "200002"), ("primary", "100001"))
        for semantic_bindings in [[
            {
                "semantic_role": role,
                "tool": f"test_{role.lower()}",
                "source_index": index,
                "args_sha256": ("a" if tenant == "primary" else "b") * 64,
                "payload_sha256": ("c" if tenant == "primary" else "d") * 64,
            }
            for index, role in enumerate(sorted(account_semantic_roles))
        ]]
    ]
    role_contracts = {
        "canonical": ("PORTFOLIO_FULL_HISTORY_CANONICAL", 3),
        "remediation": ("PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE", 6),
        "dynamic": ("PORTFOLIO_BUYBACK_LIVE_COVERAGE", 10),
        "path": ("PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE", 2),
        "mirror": ("PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR", 3),
    }
    projection_hashes = {
        role: chr(ord("a") + index) * 64
        for index, role in enumerate(role_contracts)
    }
    role_projections = {
        role: {
            "schema_version": 1,
            "role": role,
            "normalized_graph_sha256": "2" * 64,
            "fields": {},
            "projection_sha256": projection_hashes[role],
        }
        for role in role_contracts
    }
    common_binding = {
        "generation_id": "generation-current-20261015",
        "normalized_graph_sha256": "2" * 64,
        "pinned_input_set_sha256": _payload_sha256(source_bindings),
        "lifecycle_event_set_sha256": "4" * 64,
        "native_mcp_generation_id": "native-current-20261015",
        "native_mcp_declared_source_set_sha256": "5" * 64,
        "native_mcp_consumer_binding_set_sha256": "6" * 64,
        "native_mcp_account_bindings_sha256": _payload_sha256(account_bindings),
        "role_projection_set_sha256": _payload_sha256(role_projections),
    }
    roles = {
        role: {
            "filename": f"{role}.json",
            "artifact": artifact,
            "schema_version": schema_version,
            "raw_sha256": str(index) * 64,
            "payload_sha256": chr(ord("a") + index) * 64,
            "semantic_projection_sha256": projection_hashes[role],
            "normalized_graph_projection_sha256": projection_hashes[role],
            "governance_binding": copy.deepcopy(common_binding),
        }
        for index, (role, (artifact, schema_version)) in enumerate(
            role_contracts.items(), start=1
        )
    }
    blockers = [] if completion_blocker_codes is None else completion_blocker_codes
    root = "/tmp/current-five-role-publication"
    release_dir = f"{root}/releases/{release_id}"
    summary_bindings = {
        role: {
            "release_id": release_id,
            "release_dir": release_dir,
            "role": role,
            "source": f"{release_dir}/{metadata['filename']}",
            "filename": metadata["filename"],
            "raw_sha256": metadata["raw_sha256"],
            "payload_sha256": metadata["payload_sha256"],
            "generation_id": common_binding["generation_id"],
            "native_mcp_generation_id": common_binding[
                "native_mcp_generation_id"
            ],
        }
        for role, metadata in roles.items()
    }
    semantic_bindings = [
        {
            "tenant_session_id": tenant,
            "account_id": account,
            "semantic_source": semantic_source,
            "source_result_keys": [f"{tenant}_{semantic_source}"],
        }
        for tenant, account in (("secondary", "200002"), ("primary", "100001"))
        for semantic_source in (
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
    ]
    native_evidence = {
        "schema_version": 1,
        "generation_id": common_binding["native_mcp_generation_id"],
        "declared_source_set_sha256": common_binding[
            "native_mcp_declared_source_set_sha256"
        ],
        "consumer_binding_set_sha256": common_binding[
            "native_mcp_consumer_binding_set_sha256"
        ],
        "receipt_source_binding": copy.deepcopy(source_bindings[1]),
        "bundle_source_binding": copy.deepcopy(source_bindings[0]),
        "exact_scopes": [
            {"tenant_session_id": "secondary", "account_id": "200002"},
            {"tenant_session_id": "primary", "account_id": "100001"},
        ],
        "semantic_bindings": semantic_bindings,
        "max_age_seconds": 3600,
    }
    publication_evidence = {"native_source_generation": native_evidence}
    expected_semantics = sorted(
        (
            row["tenant_session_id"],
            row["account_id"],
            row["semantic_source"],
        )
        for row in semantic_bindings
    )
    native_summary = {
        **{key: copy.deepcopy(value) for key, value in native_evidence.items() if key != "semantic_bindings"},
        "semantic_source_count": len(expected_semantics),
        "semantic_source_set_sha256": _payload_sha256(expected_semantics),
        "semantic_binding_set_sha256": _payload_sha256(semantic_bindings),
        "evidence_started_at": "2026-10-15T09:55:00+02:00",
        "evidence_completed_at": "2026-10-15T09:59:00+02:00",
        "evaluated_at": evaluation,
        "transaction_chronology_complete": True,
        "authorization_off": {"primary": True, "secondary": True},
        "validation_status": "PASSED",
    }
    independent_target_build = {
        "source_id": target_build_source_id,
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "791709",
        "classification": "INDEPENDENT_TARGET_BUILD_ACTIVE_BUY",
        "quantity_antal": target_build_quantity,
        "sold_lot_allocation_antal": 0,
        "planning_credit_antal": 0,
        "economic_restoration_credit_antal": 0,
        "executed_recovery_credit_antal": 0,
        "counts_for_factor_capacity_duplicate_risk": True,
        "target_allocations": [],
    }
    native_active_buy_sources = [
        {
            "source_id": f"synthetic-recovery-{index}",
            "tenant_session_id": "primary" if index <= 7 else "secondary",
            "account_id": "100001" if index <= 7 else "200002",
            "orderbook_id": str(200 + index),
            "quantity_exact": "10",
            "status": "ACTIVE",
            "side": "BUY",
        }
        for index in range(1, 14)
    ]
    native_active_buy_sources.append({
        "source_id": target_build_source_id,
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "791709",
        "quantity_exact": str(target_build_quantity),
        "status": "ACTIVE",
        "side": "BUY",
    })
    native_active_buy_sources.sort(key=lambda row: row["source_id"])
    source_transition_evidence = {
        "schema_version": 1,
        "replacement_events": [],
        "durable_fill_events": [],
        "native_active_buy_sources": native_active_buy_sources,
        "replacement_set_sha256": _payload_sha256([]),
        "durable_fill_set_sha256": _payload_sha256([]),
        "native_active_buy_set_sha256": _payload_sha256(native_active_buy_sources),
    }
    source_transition_summary = {
        "replacement_event_count": 0,
        "replacement_set_sha256": _payload_sha256([]),
        "durable_fill_event_count": 0,
        "durable_fill_set_sha256": _payload_sha256([]),
        "native_active_buy_source_count": len(native_active_buy_sources),
        "native_active_buy_set_sha256": _payload_sha256(native_active_buy_sources),
    }
    role_semantic_parity = {
        role: {
            "status": "PASSED",
            "native_row_count": 2,
            "semantic_row_count": 1,
            "referenced_sale_lot_count": 2,
            "complete_sale_lot_parity": True,
            "native_rows_sha256": ("c" if role == "canonical" else "d") * 64,
            "semantic_projection_sha256": projection_hashes[role],
        }
        for role in role_contracts
    }
    link = {
        "artifact": "PORTFOLIO_FIVE_ROLE_CURRENT_RELEASE_LINK",
        "schema_version": 2,
        "publication_root": root,
        "current_pointer": f"{root}/current",
        "release_id": release_id,
        "release_dir": release_dir,
        "receipt": {
            "artifact": "FULL_GOVERNANCE_ATOMIC_PUBLICATION",
            "schema_version": 2,
            "raw_sha256": "7" * 64,
            "payload_sha256": "8" * 64,
            "publication_evidence_sha256": _payload_sha256(publication_evidence),
            "publication_evidence": publication_evidence,
            "source_binding_sha256": _payload_sha256(source_bindings),
        },
        "governance_binding": common_binding,
        "roles": roles,
        "role_projections": role_projections,
        "summary_bindings": summary_bindings,
        "source_bindings": source_bindings,
        "evaluated_at": evaluation,
        "audit_evaluated_at": evaluation,
        "native_source_generation": native_summary,
        "native_mcp_account_bindings": account_bindings,
        "role_semantic_parity": role_semantic_parity,
        "current_parity": {
            "sold_lot_parity": True,
            "current_source_parity": True,
            "sold_lot_count": 2305,
            "current_source_count": 14,
            "sold_lot_recovery_source_count": 13,
            "sold_lot_recovery_source_quantity_antal": "130",
            "independent_target_build_source_count": 1,
            "independent_target_build_source_quantity_antal": str(target_build_quantity),
            "independent_target_build_sources": [
                copy.deepcopy(independent_target_build)
            ],
            "independent_target_build": copy.deepcopy(independent_target_build),
            "source_transition": copy.deepcopy(source_transition_summary),
            "active_unfilled_credit_mismatch_count": 0,
            "duplicate_source_count": 0,
            "omitted_source_count": 0,
            "overallocation_count": 0,
            "mismatch_count": 0,
            "component_sha256": {
                "immutable_sale_lots": "a" * 64,
                "active_recovery_sources": "b" * 64,
            },
        },
        "active_unfilled_sources": {
            "source_count": 13,
            "source_quantity_antal": "130",
            "economic_restoration_credit_antal": "0",
            "executed_recovery_credit_antal": "0",
            "all_sources_explicit_zero_credit": True,
            "source_set_sha256": "b" * 64,
            "source_ids_sha256": "c" * 64,
        },
        "independent_target_build_sources": [
            copy.deepcopy(independent_target_build)
        ],
        "independent_target_build": copy.deepcopy(independent_target_build),
        "source_transition_evidence": source_transition_evidence,
        "source_transition": copy.deepcopy(source_transition_summary),
        "terminal_withdrawal": {
            "event_count": 443,
            "sale_lot_count": 441,
            "withdrawal_antal": 14154,
            "current_credit_antal": 0,
            "event_set_sha256": "c" * 64,
            "history_preserved": True,
            "expired_credit_removed": True,
        },
        "structural_status": "PASSED",
        "completion_blocker_codes": blockers,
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
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
            "tracked_repository_mutation": False,
        },
        "objective_complete": False,
    }
    return link


def pinned_five_role_release(tmp_path, *, fractional_quantity=False):
    evaluation = datetime.now(ZoneInfo("Europe/Stockholm")).replace(
        microsecond=0
    )
    evidence_started = evaluation - timedelta(minutes=5)
    evidence_completed = evaluation - timedelta(minutes=1)
    semantic_sources = (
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
    tool_by_semantic = {
        source: f"avanza_{source}" for source in semantic_sources
    }
    account_source_tools = (
        "avanza_accounts",
        "avanza_capabilities",
        "avanza_live_snapshot",
        "avanza_position_strategy_audit",
        "avanza_stoploss_strategy_audit",
        "avanza_ongoing_orders",
        "avanza_open_orders_raw",
        "avanza_verify_no_raw_failed_orders",
        "avanza_recent_fills_needing_protection",
        "avanza_transactions",
        "avanza_protection_gaps",
        "avanza_recovery_reachability",
        "avanza_status",
    )
    combined_results = {}
    receipt_rows = {}
    semantic_bindings = []
    account_paths = []
    for tenant, account in (("primary", "100001"), ("secondary", "200002")):
        account_calls = []
        recovery_quantity = (
            "130.1" if fractional_quantity and tenant == "primary" else "10"
        )
        stop_rows = [
            {
                "stop_loss_id": "active-1" if tenant == "primary" else "active-2",
                "account_id": account,
                "orderbook_id": "101" if tenant == "primary" else "102",
                "side": "BUY",
                "status": "ACTIVE",
                "volume": recovery_quantity,
            }
        ]
        if tenant == "primary":
            stop_rows.append({
                "stop_loss_id": "synthetic-target-build-buy-1",
                "account_id": account,
                "orderbook_id": "791709",
                "side": "BUY",
                "status": "ACTIVE",
                "volume": 25,
            })
        for semantic_source in semantic_sources:
            key = f"{tenant}_{semantic_source}"
            tool = tool_by_semantic[semantic_source]
            if semantic_source == "exact_raw_transaction_chronology":
                result = {
                    "account_id": account,
                    "executed_only": True,
                    "fetched_count": 0,
                    "returned_count": 0,
                    "truncation_risk": False,
                    "transactions": [],
                    "raw_payload": {"transactions": []},
                }
            elif semantic_source == "live_authorization_status":
                result = {
                    "selected_account_id": account,
                    "live_authorization": {
                        "authorization_state": "NONE",
                        "authorized_account_count": 0,
                        "authorized_accounts": [],
                        "live_trading": False,
                    },
                }
            else:
                result = {"account_id": account, "rows": []}
            wrapper = {"ok": True, "tool": tool, "result": result}
            combined_results[key] = wrapper
            receipt_rows[key] = {
                "scope_kind": "EXACT_ACCOUNT",
                "tenant_session_id": tenant,
                "account_id": account,
                "tool": tool,
                "ok": True,
                "evidence_timestamp": evidence_completed.isoformat(),
                "payload_sha256": _payload_sha256(wrapper),
            }
            semantic_bindings.append({
                "tenant_session_id": tenant,
                "account_id": account,
                "semantic_source": semantic_source,
                "source_result_keys": [key],
            })
        authorization = {
            "authorization_state": "NONE",
            "authorized_account_count": 0,
            "authorized_accounts": [],
            "live_trading": False,
        }
        authorization_surface = {
            "account_id": account,
            "selected_account_id": account,
            "live_authorization": copy.deepcopy(authorization),
            "paper_trading_enabled": False,
            "live_trading_allowed_for_this_session": False,
            "live_trading_allowed_for_account": False,
        }
        result_by_tool = {
            "avanza_accounts": {
                "ok": True,
                "result": [{"ID": account}],
            },
            "avanza_capabilities": copy.deepcopy(authorization_surface),
            "avanza_live_snapshot": {
                "account_id": account,
                "portfolio": {"positions": []},
                "realtime_quotes": [],
                "open_orders": {"orders": []},
                "stoplosses": {"stoplosses": copy.deepcopy(stop_rows)},
                "buying_power": {"available": 1},
                "capabilities": copy.deepcopy(authorization_surface),
                "live_trading_allowed_for_this_session": False,
                "live_trading_allowed_for_account": False,
            },
            "avanza_position_strategy_audit": {
                "account_id": account,
                "position_strategy": {"rows": []},
                "stoploss_strategy": {"rows": []},
            },
            "avanza_stoploss_strategy_audit": {
                "account_id": account,
                "stoplosses": [],
            },
            "avanza_ongoing_orders": {
                "account_id": account,
                "open_orders": [],
                "stoplosses": copy.deepcopy(stop_rows),
            },
            "avanza_open_orders_raw": {
                "account_id": account,
                "orders": [],
                "raw": {},
            },
            "avanza_verify_no_raw_failed_orders": {
                "account_id": account,
                "failed_orders": [],
                "failed_order_count": 0,
            },
            "avanza_recent_fills_needing_protection": {
                "account_id": account,
                "items": [],
                "review_items": [],
            },
            "avanza_transactions": {
                "account_id": account,
                "executed_only": True,
                "include_raw": True,
                "max_elements": 1000,
                "fetched_count": 0,
                "returned_count": 0,
                "truncation_risk": False,
                "transactions": [],
                "raw_payload": {"transactions": []},
                "raw_scope": {
                    "exact_account_scope": True,
                    "account_id": account,
                    "foreign_rows_filtered": 0,
                },
            },
            "avanza_protection_gaps": {
                "account_id": account,
                "gaps": [],
            },
            "avanza_recovery_reachability": {
                "account_id": account,
                "rows": [],
            },
            "avanza_status": copy.deepcopy(authorization_surface),
        }
        for tool in account_source_tools:
            args = {
                "tenant_session_id": tenant,
                "account_id": account,
            }
            if tool == "avanza_accounts":
                args.pop("account_id")
            if tool == "avanza_transactions":
                args.update({
                    "include_raw": True,
                    "executed_only": True,
                    "max_elements": 1000,
                    "types": ["BUY", "SELL"],
                })
            result = result_by_tool[tool]
            row = {
                "ok": True,
                "tool": tool,
                "args": args,
                "result": result,
                "evidence_timestamp": evidence_completed.isoformat(),
                "payload_sha256": _payload_sha256(result),
            }
            account_calls.append(row)
        account_payload = {
            "artifact": "TEST_EXACT_ACCOUNT_NATIVE_MCP_BUNDLE",
            "schema_version": 1,
            "generation_id": "native-generation-current",
            "generated_at": evidence_completed.isoformat(),
            "scope": {"tenant_session_id": tenant, "account_id": account},
            "source_count": 13,
            "successful_source_count": 13,
            "failed_sources": 0,
            "sources": account_calls,
            "live_authorization_state": {
                "authorization_state": "NONE",
                "authorized_account_count": 0,
                "authorized_accounts": [],
                "live_trading": False,
                "paper_trading_enabled": False,
                "live_trading_allowed_for_this_session": False,
                "live_trading_allowed_for_account": False,
                "can_place_live_orders": False,
                "can_cancel_live_orders": False,
            },
            "safety_state": {
                "paper_trading_enabled": False,
                "can_place_live_orders": False,
                "can_cancel_live_orders": False,
            },
        }
        account_path = tmp_path / f"{tenant}-native-account.json"
        account_path.write_text(
            json.dumps(account_payload, indent=2) + "\n", encoding="utf-8"
        )
        account_paths.append((tenant, account_path))

    generation_id = "native-generation-current"
    bundle_path = tmp_path / "native-generation-bundle.json"
    native_bundle = {
        "artifact": "TEST_NATIVE_MCP_GENERATION_BUNDLE",
        "schema_version": 1,
        "generation_id": generation_id,
        "generated_at": evidence_completed.isoformat(),
        "evidence_started_at": evidence_started.isoformat(),
        "evidence_completed_at": evidence_completed.isoformat(),
        "scope": [
            {"tenant_session_id": "primary", "account_id": "100001"},
            {"tenant_session_id": "secondary", "account_id": "200002"},
        ],
        "source_results": combined_results,
    }
    bundle_path.write_text(
        json.dumps(native_bundle, indent=2) + "\n", encoding="utf-8"
    )
    bundle_raw_sha256 = hashlib.sha256(bundle_path.read_bytes()).hexdigest()
    declared_sources = sorted(receipt_rows)
    declared_source_set_sha256 = _payload_sha256(declared_sources)
    consumer_binding_set_sha256 = _payload_sha256(receipt_rows)
    native_receipt = {
        "artifact": "TEST_NATIVE_MCP_GENERATION_RECEIPT",
        "schema_version": 1,
        "generation_id": generation_id,
        "generated_at": evidence_completed.isoformat(),
        "evidence_started_at": evidence_started.isoformat(),
        "evidence_completed_at": evidence_completed.isoformat(),
        "bundle_path": str(bundle_path.resolve()),
        "bundle_file_sha256": bundle_raw_sha256,
        "source_bindings": receipt_rows,
        "identity_bindings": {
            "declared_source_set": declared_sources,
            "declared_source_set_sha256": declared_source_set_sha256,
            "consumer_binding_set_sha256": consumer_binding_set_sha256,
        },
        "assertions": {
            "primary_live_authorization_state": "NONE",
            "primary_authorized_accounts": [],
            "secondary_live_authorization_state": "NONE",
            "secondary_authorized_accounts": [],
        },
    }
    receipt_path = tmp_path / "native-generation-receipt.json"
    receipt_path.write_text(
        json.dumps(native_receipt, indent=2) + "\n", encoding="utf-8"
    )

    lots = []
    lineages = []
    active_sources = []
    active_allocations = []
    for index, (tenant, account) in enumerate(
        (("primary", "100001"), ("secondary", "200002")), start=1
    ):
        quantity = "130.1" if fractional_quantity and index == 1 else "10"
        lot_id = f"lot-{index}"
        lineage_id = f"lineage-{index}"
        lots.append({
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": str(100 + index),
            "recovery_cycle_id": f"cycle-{index}",
            "sale_lot_id": lot_id,
            "effective_lineage_id": lineage_id,
            "sale_transaction_id": f"sell-{index}",
            "sale_timestamp": "2026-10-14T16:00:00+02:00",
            "normalized_sold_quantity_exact": quantity,
            "qualifying_filled_quantity_exact": "0",
            "active_recovery_quantity_exact": quantity,
            "terminal_closure_quantity_exact": "0",
            "remaining_open_quantity_exact": "0",
            "economic_unrestored_quantity_exact": quantity,
            "explicit_current_target_reduction_quantity_exact": "0",
            "parity_delta_exact": "0",
        })
        lineages.append({
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": str(100 + index),
            "recovery_cycle_id": f"cycle-{index}",
            "effective_lineage_id": lineage_id,
            "sale_lot_ids": [lot_id],
        })
        source_id = f"active-{index}"
        active_sources.append({
            "source_id": source_id,
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": str(100 + index),
            "effective_lineage_id": lineage_id,
            "source_quantity_exact": quantity,
            "allocated_recovery_quantity_exact": quantity,
            "unattributed_quantity_exact": "0",
        })
        active_allocations.append({
            "allocation_id": f"allocation-{index}",
            "source_id": source_id,
            "sale_lot_id": lot_id,
            "effective_lineage_id": lineage_id,
            "quantity_exact": quantity,
        })
    graph_input = {
        "effective_lineages": lineages,
        "immutable_sale_lots": lots,
        "buy_sources": [],
        "qualifying_fill_allocations": [],
        "active_recovery_sources": active_sources + [{
            "source_id": "synthetic-target-build-buy-1",
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "791709",
            "classification": "INDEPENDENT_TARGET_BUILD_ACTIVE_BUY",
            "source_quantity_exact": "25",
            "allocated_recovery_quantity_exact": "0",
        }],
        "active_recovery_allocations": active_allocations,
        "current_terminal_closures": [],
        "historical_terminal_closures": [],
        "terminal_withdrawal_events": [],
        "immutable_terminal_withdrawal_history": [],
    }
    normalized = normalize_five_role_governance_graph(
        graph_input,
        generation_id="goal-test-generation",
        evaluated_at=evaluation.isoformat(),
        source_bindings=[
            *[
                {"role": f"native_mcp_{tenant}_account", "path": str(path)}
                for tenant, path in account_paths
            ],
            {"role": "native_mcp_bundle", "path": str(bundle_path)},
            {"role": "native_mcp_receipt", "path": str(receipt_path)},
        ],
        native_mcp_binding={
            "generation_id": generation_id,
            "declared_source_set_sha256": declared_source_set_sha256,
            "consumer_binding_set_sha256": consumer_binding_set_sha256,
        },
    )
    preimage = normalized["normalized_graph_preimage"]
    path_lots = []
    for lot in preimage["immutable_sale_lots"]:
        path_lots.append({
            **{
                field: lot[field]
                for field in (
                    "tenant_session_id",
                    "account_id",
                    "orderbook_id",
                    "recovery_cycle_id",
                    "sale_lot_id",
                    "effective_lineage_id",
                    "sale_transaction_id",
                    "sale_timestamp",
                    "normalized_sold_quantity_exact",
                    "qualifying_filled_quantity_exact",
                    "economic_unrestored_quantity_exact",
                )
            },
            "active_unfilled_reservation_quantity_exact": lot[
                "active_recovery_quantity_exact"
            ],
            "terminal_current_credit_quantity_exact": "0",
            "accounting_unreserved_quantity_exact": "0",
            "unfilled_reservation_economic_credit_quantity_exact": "0",
            "exclusive_post_sale_start": True,
            "first_completed_session": "2026-10-14",
            "last_completed_session": "2026-10-14",
            "expected_session_dates": ["2026-10-14"],
            "observed_session_dates": ["2026-10-14"],
            "minimum_low": 90,
            "minimum_low_date": "2026-10-14",
            "maximum_positive_drop_percent": 10,
            "latest_completed_close": 95,
            "current_quote_separate": True,
            "rebound_from_trailing_low": 5,
            "recorded_stages": [],
            "raw_transaction_chronology": {
                "tool": "avanza_instrument_transactions",
                "exact_account_scope": True,
                "tenant_session_id": lot["tenant_session_id"],
                "account_id": lot["account_id"],
                "orderbook_id": lot["orderbook_id"],
                "sale_transaction_ids": [lot["sale_transaction_id"]],
                "complete": True,
                "truncation_risk": False,
                "raw_payload_sha256": "1" * 64,
            },
            "active_order_stop_evidence": {
                "order_tool": "avanza_instrument_open_orders",
                "stop_tool": "avanza_instrument_stoplosses",
                "tenant_session_id": lot["tenant_session_id"],
                "account_id": lot["account_id"],
                "orderbook_id": lot["orderbook_id"],
                "active_order_source_ids": [],
                "active_stop_source_ids": [],
                "complete": True,
                "order_payload_sha256": "2" * 64,
                "stop_payload_sha256": "3" * 64,
            },
            "native_chart_evidence": {
                "tool": "avanza_instrument_chart",
                "tenant_session_id": lot["tenant_session_id"],
                "account_id": lot["account_id"],
                "orderbook_id": lot["orderbook_id"],
                "resolution": "DAY",
                "point_count": 1,
                "truncation_risk": False,
                "chart_payload_sha256": "4" * 64,
                "chart_point_set_sha256": "5" * 64,
            },
            "exchange_calendar": {
                "calendar_id": "TEST_XSTO",
                "timezone": "Europe/Stockholm",
                "expected_session_dates": ["2026-10-14"],
                "observed_session_dates": ["2026-10-14"],
                "missing_session_dates": [],
                "unexpected_session_dates": [],
                "early_close_dates": [],
                "halt_dates": [],
                "calendar_payload_sha256": "6" * 64,
            },
            "adjustment_corporate_action_basis": {
                "status": "NO_ADJUSTMENT_REQUIRED",
                "corporate_action_status": "NONE",
                "quantity_normalization_factor": "1",
                "price_adjustment_factor": "1",
                "corporate_action_event_ids": [],
                "basis_payload_sha256": "7" * 64,
            },
            "path_boundary": {
                "start_exclusive": lot["sale_timestamp"],
                "exclusive": True,
                "sale_session_observations_included": False,
                "end_inclusive": evaluation.isoformat(),
                "boundary_payload_sha256": "8" * 64,
            },
            "session_coverage": {
                "expected_session_dates": ["2026-10-14"],
                "observed_session_dates": ["2026-10-14"],
                "missing_session_dates": [],
                "unexpected_session_dates": [],
                "gap_explanations": [],
                "truncation_risk": False,
                "complete": True,
            },
            "price_path": {
                "sale_marker": "100",
                "post_sale_low": "90",
                "maximum_drop_below_sale_percent": "10",
                "completed_close": "95",
                "current_price": "96",
                "post_sale_low_at": "2026-10-14T17:00:00+02:00",
                "completed_close_at": "2026-10-14T17:30:00+02:00",
                "current_price_as_of": evaluation.isoformat(),
                "values_are_separate_observations": True,
            },
            "session_set_status": "COMPLETE",
            "strict_schema2_status": "COMPLETE",
            "path_governance_state": "COMPLETE",
            "blocker_codes": [],
            "first_8pct_review_alarm": {
                "threshold_drop_percent": "8",
                "crossed": True,
                "review_alarm_only": True,
                "creates_order_stage": False,
                "first_crossing_at": "2026-10-14T17:00:00+02:00",
            },
            "eight_percent_alarm_creates_stage": False,
        })
    role_payloads = {
        "canonical": {
            "artifact": "PORTFOLIO_FULL_HISTORY_CANONICAL",
            "schema_version": 3,
        },
        "remediation": {
            "artifact": "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
            "schema_version": 6,
            "rows": _five_role_generated_rows("remediation", preimage),
        },
        "dynamic": {
            "artifact": "PORTFOLIO_BUYBACK_LIVE_COVERAGE",
            "schema_version": 10,
            "rows": _five_role_generated_rows("dynamic", preimage),
        },
        "path": {
            "artifact": "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE",
            "schema_version": 2,
            "lots": path_lots,
            "current_accounting_open_lot_ids": [],
            "current_economically_unrestored_lot_ids": ["lot-1", "lot-2"],
            "completion_blocker_codes": [],
        },
        "mirror": {
            "artifact": "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR",
            "schema_version": 3,
            "rows": _five_role_generated_rows("mirror", preimage),
        },
    }
    normalized_bindings = normalized["source_bindings"]
    publication_evidence = {
        "native_source_generation": {
            "schema_version": 1,
            "generation_id": generation_id,
            "declared_source_set_sha256": declared_source_set_sha256,
            "consumer_binding_set_sha256": consumer_binding_set_sha256,
            "receipt_source_binding": copy.deepcopy(next(
                row for row in normalized_bindings
                if row["role"] == "native_mcp_receipt"
            )),
            "bundle_source_binding": copy.deepcopy(next(
                row for row in normalized_bindings
                if row["role"] == "native_mcp_bundle"
            )),
            "exact_scopes": [
                {"tenant_session_id": "primary", "account_id": "100001"},
                {"tenant_session_id": "secondary", "account_id": "200002"},
            ],
            "semantic_bindings": semantic_bindings,
            "max_age_seconds": 3600,
        }
    }
    root = tmp_path / "publication"
    published = publish_five_role_governance_release(
        root,
        normalized,
        role_payloads,
        expected_current_release_id="ABSENT",
        publication_evidence=publication_evidence,
    )
    pinned = read_pinned_five_role_governance_release(
        root, expected_release_id=published["release_id"]
    )
    assert validate_five_role_governance_publication(
        pinned, expected_release_id=published["release_id"]
    ) == []
    return root, pinned


def complete_payload():
    return {
        "artifact": "PORTFOLIO_REQUIREMENT_LEVEL_COMPLETION_AUDIT",
        "complete": False,
        "overall_status": "ACTIVE_NOT_COMPLETE",
        "goal_completion_claim": False,
        "broker_mutation": False,
        "registry_mutation": False,
        "current_buyback_coverage": current_buyback_coverage(),
        "current_sold_marker_recovery": current_sold_marker_recovery(),
        "strategy_audit_coverage": {
            "artifact": "PER_ACCOUNT_STRATEGY_AUDIT_COVERAGE",
            "status": "REQUIRES_NEW_SCOPED_LIVE_REFRESH",
            "live_refresh_verified": False,
            "audits": [
                {"tool": tool, "tenant_session_id": tenant, "account_id": account, "current_run_status": "NOT_RUN_SESSION_UNAVAILABLE"}
                for tool in ("avanza_position_strategy_audit", "avanza_stoploss_strategy_audit")
                for tenant, account in (("primary", "100001"), ("secondary", "200002"))
            ],
        },
        "current_control_state": {
            "broker_mutation": False,
            "paper_mutation": False,
            "trade_authority": False,
            "live_authorization": {"primary": False, "secondary": False},
            "live_state_current": False,
            "live_refresh_required_before_action": True,
            "live_checkpoint_status": "STAMPED_SNAPSHOT_REQUIRES_NEW_SCOPED_REFRESH",
        },
        "strategy_coverage": {
            "artifact": "PORTFOLIO_INSTRUMENT_STRATEGY_MASTER",
            "unique_instruments": 65,
            "account_position_rows": 107,
            "exact_account_scope_rows": 107,
            "exact_account_scope_complete": True,
            "generic_recommendation_rows_remaining": 0,
            "current_drift_or_error_rows": "3 holding-drift rows; 0 stop/order error rows",
            "top_level_stop_recovery_rows": 65,
            "top_level_review_schedule_rows": 65,
            "account_semantic_rows": 107,
            "account_semantic_stop_recovery_rows": 107,
            "dynamic_identity_contract": {
                "schema_version": 1,
                "instrument_count": 65,
                "account_position_count": 107,
                "instrument_identity_sha256": "e" * 64,
                "account_position_identity_sha256": "f" * 64,
                "objective_audit_identity_parity": True,
            },
        },
        "portfolio_control_coverage": {
            "factor": {"artifact": "PORTFOLIO_FACTOR_EXPOSURE", "instrument_rows": 65, "unique_instruments": 65, "account_position_rows": 107, "exact_account_scope_rows": 107, "freshness": {"status": "STAMPED_ANALYSIS_SNAPSHOT", "live_state_current": False, "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True}},
            "pending_order": {"artifact": "PORTFOLIO_PENDING_ORDER_IMPLEMENTATION", "active_rows": 5, "unique_stop_ids": 5, "buy_rows": 4, "sell_rows": 1, "generic_implementation_rows": 0, "all_strategy_intents_recorded": True, "freshness": {"status": "STAMPED_ANALYSIS_SNAPSHOT", "live_state_current": False, "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True}},
            "displacement": {"artifact": "PORTFOLIO_CAPITAL_DISPLACEMENT", "rows": 2, "candidate_before_cancellation_remains_binding": True, "freshness": {"status": "STAMPED_ANALYSIS_SNAPSHOT", "live_state_current": False, "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True}},
            "risk": {"artifact": "PORTFOLIO_RISK_GOVERNANCE", "authorization": "ANALYSIS_AND_POLICY_ONLY", "hard_churn_brake_active": True, "freshness": {"status": "STAMPED_ANALYSIS_SNAPSHOT", "live_state_current": False, "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True}},
            "buyback": {"artifact": "PORTFOLIO_BUYBACK_DAILY_COVERAGE", "role": "HISTORICAL_STAMPED_SNAPSHOT", "historical_snapshot": True, "candidate_rows": 6, "primary_rows": 2, "secondary_rows": 4, "one_share_rows": 3, "low_sek_rows": 5, "without_active_buy_rows": 2, "ladder_dormant": 2, "ledger_only": 1, "ladder_gaps": 0, "repair_required": 2, "named_exceptions": 1, "freshness": {"status": "STAMPED_REVIEW_SNAPSHOT", "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True}},
            "artifact_reconciliation": {"artifact": "PORTFOLIO_CONTROL_ARTIFACT_RECONCILIATION", "status": "BLOCKED_STALE_ARTIFACT_CONTRADICTION", "live_reconciliation_counts": {"active_rows": 8, "buy_rows": 6, "sell_rows": 2}, "pending_order_counts": {"active_rows": 5, "buy_rows": 4, "sell_rows": 1}, "count_delta_live_minus_pending": {"active_rows": 3, "buy_rows": 2, "sell_rows": 1}, "freshness": {"status": "STAMPED_ANALYSIS_SNAPSHOT", "live_state_current": False, "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True}},
            "buy_governance": {"artifact": "PORTFOLIO_ACTIVE_BUY_GOVERNANCE_AUDIT", "active_buy_rows": 4, "active_sell_rows": 1, "fixed_monetary_buy_rows": 2, "relative_buy_rows": 2, "validated_ladder_count": 0, "relative_child_cap_defects": [{}, {}], "freshness": {"status": "STAMPED_ANALYSIS_SNAPSHOT", "live_state_current": False, "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True}},
            "forward_kpi": {"artifact": "PORTFOLIO_FORWARD_KPI_COVERAGE_AUDIT", "status": "INCOMPLETE_OUTCOME_EVIDENCE", "scorecard_measure_count": 12, "completed_forward_scorecard_measures": 0, "forward_outcome_proven": False, "hard_churn_brake_active": True, "freshness": {"status": "STAMPED_ANALYSIS_SNAPSHOT", "live_state_current": False, "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True}},
        },
        "transaction_coverage": {
            "artifact": "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT",
            "status": "HISTORICAL_SUMMARY_RECONCILED_RECENT_LIVE_READBACK_REQUIRED",
            "historical_account_position_rows": 107,
            "same_day_buy_fill_attribution": "REQUIRES_NEW_SCOPED_LIVE_REFRESH",
            "source_raw_rows_available": False,
            "same_day_buy_fill_review_status": "NOT_PROVABLE_FROM_STAMPED_SUMMARY",
            "manual_exit_rows": [
                {"tenant_session_id": "primary", "account_id": "100001", "ticker": "SYNTH_A", "quantity": 3},
                {"tenant_session_id": "secondary", "account_id": "200002", "ticker": "SYNTH_B", "quantity": 7},
            ],
        },
        "scheduler_coverage": {
            "artifact": "PORTFOLIO_SCHEDULER_COVERAGE_AUDIT",
            "canonical_approval_c_rows": 4,
            "terminal_rows_in_active_section": 5,
            "requires_new_scoped_live_refresh_before_action": True,
            "archive_proposal": {
                "status": "AWAITING_USER_SCHEDULER_AUTHORITY",
                "destination": "Completed Archive",
                "preserve_planned_action_semantics": True,
                "row_ids": ["A", "B", "C", "D", "E"],
            },
        },
        "catalyst_coverage": {
            "artifact": "PORTFOLIO_CATALYST_COVERAGE_AUDIT",
            "verified_upcoming_rows": 21,
            "unverified_upcoming_rows": 0,
            "stale_unverified_rows": 0,
            "publication_state_current": True,
            "requires_new_scoped_live_refresh_before_action": True,
        },
        "completion_blockers": [
            {"id": "B1", "condition_to_close": "refresh"},
            {"id": "B4", "condition_to_close": "refresh transactions"},
            {"id": "B5", "condition_to_close": "archive"},
            {"id": "B6", "condition_to_close": "run audits"},
            {"id": "B11", "condition_to_close": "close complete-path sold-marker gaps"},
        ],
        "next_required_checks": [{"date": "2026-08-06", "purpose": "review"}],
        "requirements": [
            {"id": f"R{index}", "requirement": "field", "status": "OPEN", "remaining_proof": "evidence"}
            for index in range(1, 9)
        ],
    }


def test_completion_audit_passes_only_when_open_work_is_explicit():
    assert validate(complete_payload()) == []


def test_goal_audit_require_complete_rejects_a_valid_fail_closed_audit(tmp_path, monkeypatch, capsys):
    path = tmp_path / "audit.json"
    path.write_text(json.dumps(complete_payload()), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["verify_goal_completion_audit.py", "--audit", str(path)])
    assert main() == 0
    monkeypatch.setattr(
        sys,
        "argv",
        ["verify_goal_completion_audit.py", "--audit", str(path), "--require-complete"],
    )
    assert main() == 1
    assert "objective remains incomplete" in capsys.readouterr().out


def _apply_schema7_r19_parity(payload):
    buyback = payload["current_buyback_coverage"]
    buyback["schema_version"] = 7
    recovery = payload["current_sold_marker_recovery"]
    recovery["schema_version"] = 5
    recovery["summary"].update({
        "exact_account_rows_with_prior_same_account_sales": 4,
        "modeled_sale_lots": 4,
        "percentage_not_set_open_rows": 4,
        "material_path_open_rows": 1,
        "named_exception_path_review_rows": 0,
    })
    summary = recovery["summary"]
    payload["current_live_reconciliation"] = {
        "source": "Exact-scoped MCP plus the approved R19 schema-7 dynamic buyback and sold-marker artifacts",
        "dynamic_buyback_schema_version": 7,
        "sold_marker_schema_version": 5,
        "sold_marker_summary": {
            field: summary[field]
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
        },
    }
    requirements = {row["id"]: row for row in payload["requirements"]}
    for requirement_id in ("R3", "R4", "R7"):
        requirements[requirement_id]["governance_revision"] = "R19_MIXED_LOT"
        requirements[requirement_id]["evidence"] = "Approved R19 mixed-lot evidence is current."
    requirements["R3"]["evidence"] = (
        "Approved R19 mixed-lot evidence models 4 immutable sale lots; "
        "4 rows totaling 271 shares remain open, with 2 missed-path repairs, "
        "1 unsupported material gaps, and 0 named-exception reviews."
    )
    requirements["R4"]["evidence"] = (
        "Current exact-account audits retain 2 missed-path repairs and "
        "1 unsupported material gaps under fail-closed review."
    )


def test_schema7_audit_rejects_stale_pre_r19_headline():
    payload = complete_payload()
    _apply_schema7_r19_parity(payload)
    payload["current_live_reconciliation"]["source"] = "Approved R18 schema-6 snapshot"
    payload["requirements"][2]["governance_revision"] = "R18_SEMANTIC_REPAIR"

    errors = validate(payload)

    assert "current live reconciliation still names a pre-R19 source" in errors
    assert "requirement R3 retains stale pre-R19 evidence" in errors


def test_schema7_audit_accepts_current_r19_machine_and_narrative_parity():
    payload = complete_payload()
    _apply_schema7_r19_parity(payload)

    assert validate(payload) == []


def test_enrichment_refreshes_r19_checkpoint_for_new_dynamic_schema():
    payload = complete_payload()
    _apply_schema7_r19_parity(payload)
    buyback = current_buyback_coverage()
    buyback["schema_version"] = 8
    recovery = current_sold_marker_recovery()
    recovery["schema_version"] = 5
    recovery["summary"].update(
        {
            "exact_account_rows_with_prior_same_account_sales": 105,
            "modeled_sale_lots": 1980,
            "material_path_open_rows": 23,
            "named_exception_path_review_rows": 2,
        }
    )

    enriched = enrich(
        payload,
        {},
        live_strategy_audit={"generated_at": "2026-08-28T13:55:24+02:00", "scopes": []},
        current_buyback=buyback,
        current_buyback_source="output/PORTFOLIO_BUYBACK_LIVE_COVERAGE_20260828_1348.json",
        sold_marker_recovery=recovery,
        sold_marker_recovery_source=(
            "output/PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_20260828_1348.json"
        ),
    )

    checkpoint = enriched["current_live_reconciliation"]
    assert checkpoint["dynamic_buyback_schema_version"] == 8
    assert checkpoint["sold_marker_schema_version"] == 5
    assert checkpoint["dynamic_buyback_source"].endswith("20260828_1348.json")
    assert checkpoint["sold_marker_source"].endswith("20260828_1348.json")
    assert checkpoint["sold_marker_summary"]["modeled_sale_lots"] == 1980
    assert "R19 schema-8 dynamic buyback" in checkpoint["source"]
    assert enriched["current_live_audit"].endswith("2026-08-28T13:55:24+02:00")
    assert enriched["current_live_governance_overlay"].endswith("20260828_1348.json")
    refreshed_r3 = {row["id"]: row for row in enriched["requirements"]}["R3"]
    assert "1,980 immutable sale lots" in refreshed_r3["evidence"]
    assert "4 inner remediation rows totaling 271 shares remain open" in refreshed_r3["evidence"]
    assert "2 missed-path repairs" in refreshed_r3["evidence"]
    assert "23 unsupported material gaps" in refreshed_r3["evidence"]
    assert "2 named-exception reviews" in refreshed_r3["evidence"]
    assert "99,999" not in refreshed_r3["evidence"]


def test_schema7_audit_rejects_stale_r4_machine_totals():
    payload = complete_payload()
    _apply_schema7_r19_parity(payload)
    requirements = {row["id"]: row for row in payload["requirements"]}
    requirements["R4"]["evidence"] = (
        "Current exact-account audits retain 9 missed-path repairs and "
        "8 unsupported material gaps under fail-closed review."
    )

    errors = validate(payload)

    assert "requirement R4 evidence is missing current total: 2 missed-path repairs" in errors
    assert "requirement R4 evidence is missing current total: 1 unsupported material gaps" in errors


def test_schema4_sold_cycle_repair_does_not_rewrite_position_protection_class():
    payload = complete_payload()
    recovery = payload["current_sold_marker_recovery"]
    recovery["schema_version"] = 4
    recovery["summary"].update({
        "percentage_not_set_open_rows": 4,
        "material_path_open_rows": 1,
    })
    for row in recovery["dynamic_reconciliation"]["rows"]:
        if str(row.get("recovery_state") or "").startswith("REPAIR_REQUIRED"):
            row["dynamic_protection_classification"] = "CORE_HOLD_EXCEPTION"

    assert validate(payload) == []


def test_incomplete_audit_rejects_promoting_the_historical_buyback_snapshot():
    payload = complete_payload()
    payload["portfolio_control_coverage"]["buyback"]["freshness"] = {
        "status": "CURRENT_LIVE_REFRESH",
        "live_state_current": True,
        "live_refresh_verified": True,
        "requires_new_scoped_live_refresh_before_action": False,
    }

    errors = validate(payload)

    assert "historical buyback control freshness must remain stamped" in errors


def test_incomplete_audit_accepts_a_different_dynamic_live_universe_size():
    payload = complete_payload()
    current = payload["current_buyback_coverage"]
    current["row_count"] = 81
    current["summary"].update({
        "exact_account_rows": 81,
        "primary_rows": 33,
        "secondary_rows": 48,
        "current_one_share_rows": 47,
        "below_20000_sek_rows": 76,
        "percentage_not_set_rows": 72,
    })
    current["summary"]["buyback_coverage_state_counts"]["LEDGER_ONLY"] = 66
    current["summary"]["low_exposure_decision_counts"]["INTENTIONAL_MARKER_OR_CORE_HOLD"] = 63

    assert validate(payload) == []


def test_incomplete_audit_accepts_current_scoped_refresh_with_open_gates():
    payload = complete_payload()
    payload["current_control_state"].update({
        "live_state_current": True,
        "live_refresh_required_before_action": True,
        "live_checkpoint_status": "CURRENT_SCOPED_LIVE_REFRESH_BUT_OTHER_GATES_OPEN",
    })
    payload["strategy_audit_coverage"].update({
        "status": "LIVE_REFRESH_VERIFIED_REVIEW_REQUIRED",
        "live_refresh_verified": True,
    })
    payload["strategy_audit_coverage"]["audits"] = [
        {
            "tool": "avanza_position_strategy_audit",
            "tenant_session_id": "primary",
            "account_id": "100001",
            "unresolved_mismatch_count": 0,
            "protection_repair_required_count": 0,
            "protection_repair_required_orderbook_ids": [],
        },
        {
            "tool": "avanza_stoploss_strategy_audit",
            "tenant_session_id": "primary",
            "account_id": "100001",
            "error_count": 0,
        },
        {
            "tool": "avanza_position_strategy_audit",
            "tenant_session_id": "secondary",
            "account_id": "200002",
            "unresolved_mismatch_count": 0,
            "protection_repair_required_count": 0,
            "protection_repair_required_orderbook_ids": [],
        },
        {
            "tool": "avanza_stoploss_strategy_audit",
            "tenant_session_id": "secondary",
            "account_id": "200002",
            "error_count": 0,
        },
    ]
    payload["strategy_audit_coverage"]["holding_only_exception_metadata"] = {
        "status": "COMPLETE",
        "expected_count": 3,
        "count": 3,
        "entries": [
            {
                "orderbook_id": orderbook_id,
                "metadata_status": "COMPLETE",
                "owner": "user",
                "reason": "Intentional holding-only drift.",
                "review_due": "NEXT_LIFECYCLE_REVIEW",
                "allowed_mismatches": ["holding"],
                "rebaseline_authorized": False,
            }
            for orderbook_id in ("41567", "3968", "564535")
        ],
    }

    assert validate(payload) == []


def test_position_protection_repairs_are_independent_from_sold_cycle_repairs():
    payload = {
        "strategy_audit_coverage": {
            "live_refresh_verified": True,
            "audits": [
                {
                    "tool": "avanza_position_strategy_audit",
                    "tenant_session_id": "primary",
                    "protection_repair_required_count": 1,
                    "protection_repair_required_orderbook_ids": ["3674"],
                },
                {
                    "tool": "avanza_position_strategy_audit",
                    "tenant_session_id": "secondary",
                    "protection_repair_required_count": 1,
                    "protection_repair_required_orderbook_ids": ["9005"],
                },
            ],
        },
        "current_sold_marker_recovery": {
            "summary": {"unmodeled_prior_sale_identity_count": 0},
            "rows": [],
        },
    }
    errors: list[str] = []

    _validate_sold_marker_strategy_reconciliation(payload, errors, require_clean=False)

    assert errors == []


def test_incomplete_audit_accepts_exact_raw_transaction_recovery_with_other_gates_open():
    payload = complete_payload()
    payload["transaction_coverage"].update({
        "source": "output/PORTFOLIO_RAW_TRANSACTION_RECOVERY_20260820_1046.json",
        "status": "EXACT_ACCOUNT_RAW_SOURCE_VERIFIED",
        "source_raw_rows_available": True,
        "same_day_buy_fill_attribution": "PROVEN_SCOPED_RECONCILIATION",
        "same_day_buy_fill_review_status": "PROVEN_SCOPED_RECONCILIATION",
        "requires_new_scoped_live_refresh_before_action": False,
        "raw_row_shape_verified": True,
        "raw_account_coverage": [
            {
                "tenant_session_id": "primary",
                "account_id": "100001",
                "exact_account_scope": True,
                "raw_rows": 492,
                "returned_rows": 492,
                "truncation_risk": False,
            },
            {
                "tenant_session_id": "secondary",
                "account_id": "200002",
                "exact_account_scope": True,
                "raw_rows": 720,
                "returned_rows": 720,
                "truncation_risk": False,
            },
        ],
    })
    payload["completion_blockers"] = [
        row for row in payload["completion_blockers"] if row["id"] != "B4"
    ]
    payload["closed_blockers"] = [
        {"id": "B4", "evidence": "Exact raw rows recaptured for both accounts."}
    ]

    assert validate(payload) == []


def test_live_enrichment_removes_obsolete_unavailable_audit_claims():
    payload = complete_payload()
    payload["requirements"][0]["evidence"] = (
        "Historical summary transaction coverage is separately reconciled to 107 exact account-position rows, "
        "but raw/recent scoped rows remain open."
    )
    payload["requirements"][3]["evidence"] = (
        "Separate per-account position and stop audit calls are represented as a required control, but the current "
        "bridge session is unavailable and the four exact audits have not run."
    )
    live = {
        "scopes": [
            {"tool": "avanza_position_strategy_audit", "tenant_session_id": "primary", "account_id": "100001"},
            {"tool": "avanza_stoploss_strategy_audit", "tenant_session_id": "primary", "account_id": "100001"},
            {"tool": "avanza_position_strategy_audit", "tenant_session_id": "secondary", "account_id": "200002"},
            {"tool": "avanza_stoploss_strategy_audit", "tenant_session_id": "secondary", "account_id": "200002"},
        ],
        "reconciliation": {"next_gate": "retain exceptions"},
    }
    transaction = {
        "status": "LIVE_SCOPED_REFRESH_RAW_SOURCE_GAP",
        "validation": {"historical_account_position_rows": 107, "source_raw_rows_available": False},
        "recent_transaction_evidence": {"manual_exit_rows": []},
        "same_day_buy_fill_review": {"status": "OPEN"},
    }
    enriched = enrich(payload, transaction, live_strategy_audit=live)
    r1 = next(row for row in enriched["requirements"] if row["id"] == "R1")
    r4 = next(row for row in enriched["requirements"] if row["id"] == "R4")
    assert "but raw/recent scoped rows remain open" not in r1["evidence"]
    assert "current bridge session is unavailable" not in r4["evidence"]
    assert "historical raw source remains unavailable" in r1["evidence"]
    assert "Separate per-account position and stop audits were run" in r4["evidence"]
    assert r1["remaining_proof"].count("Complete raw-source recovery") == 1
    assert r4["remaining_proof"].count("Run and reconcile both audit tools") == 0
    assert ";;z" not in r1["remaining_proof"]
    assert "  " not in r4["evidence"]
    assert r4["evidence"].count("Separate per-account position and stop audits were run") == 1


def test_live_manual_exit_reconciliation_is_linked_to_transaction_coverage():
    payload = complete_payload()
    transaction = {
        "artifact": "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT",
        "status": "LIVE_SCOPED_REFRESH_RAW_SOURCE_GAP",
        "validation": {
            "historical_account_position_rows": 107,
            "recent_manual_exit_rows": 2,
            "source_raw_rows_available": False,
            "same_day_buy_fill_attribution": "PROVEN_SCOPED_RECONCILIATION",
        },
        "recent_transaction_evidence": {
            "manual_exit_rows": [{"ticker": "SYNTH_A"}, {"ticker": "SYNTH_B"}]
        },
        "same_day_buy_fill_review": {"status": "PROVEN_SCOPED_RECONCILIATION"},
    }
    live_exit = {
        "artifact": "PORTFOLIO_MANUAL_EXIT_LIVE_RECONCILIATION",
        "as_of": "2026-08-06 19:36 CEST",
        "transaction_window": {"source_raw_rows_available": False},
        "exits": [
            {"current_holding": 1, "active_buy_quantity": 6, "active_sell_quantity": 0},
            {"current_holding": 1, "active_buy_quantity": 0, "active_sell_quantity": 0},
        ],
    }
    enriched = enrich(payload, transaction, manual_exit_live_reconciliation=live_exit)
    linked = enriched["transaction_coverage"]["live_instrument_reconciliation"]
    assert linked["artifact"] == "PORTFOLIO_MANUAL_EXIT_LIVE_RECONCILIATION"
    assert linked["exit_count"] == 2
    assert linked["current_holding_readback_complete"] is True
    assert linked["active_order_state_readback_complete"] is True
    assert linked["source_raw_rows_available"] is False
    exception_metadata = enriched["strategy_audit_coverage"]["holding_only_exception_metadata"]
    assert exception_metadata["status"] == "COMPLETE"
    assert exception_metadata["expected_count"] == 0
    assert exception_metadata["count"] == 0


def test_raw_transaction_recovery_closes_b4_without_hiding_other_blockers():
    payload = complete_payload()
    transaction = {
        "artifact": "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT",
        "status": "LIVE_SCOPED_REFRESH_RAW_SOURCE_GAP",
        "validation": {
            "historical_account_position_rows": 107,
            "source_raw_rows_available": False,
        },
    }
    raw_recovery = {
        "artifact": "PORTFOLIO_RAW_TRANSACTION_RECOVERY",
        "status": "COMPLETE_EXACT_ACCOUNT_RAW_SOURCE_RECAPTURED",
        "verified_raw_row_shape": ["id", "tradeDate", "account"],
        "accounts": [
            {
                "tenant_session_id": "primary",
                "account_id": "100001",
                "exact_account_scope": True,
                "raw_rows": 492,
                "returned_rows": 492,
                "truncation_risk": False,
            },
            {
                "tenant_session_id": "secondary",
                "account_id": "200002",
                "exact_account_scope": True,
                "raw_rows": 720,
                "returned_rows": 720,
                "truncation_risk": False,
            },
        ],
        "manual_exit_raw_proof": [
            {
                "tenant_session_id": tenant,
                "account_id": account,
                "ticker": ticker,
                "orderbook_id": "1",
                "trade_date": "2026-08-04",
                "sell_quantity": quantity,
                "same_day_buy_quantity": 0,
                "raw_transaction_id": f"{tenant}-{ticker}",
                "cancelled": False,
            }
            for (tenant, account, ticker), quantity in {
                ("primary", "100001", "SYNTH_A"): 3,
                ("secondary", "200002", "SYNTH_B"): 7,
            }.items()
        ],
    }
    payload["closed_blockers"] = [{"id": "B4", "evidence": "Raw recovery."}]

    enriched = enrich(
        payload,
        transaction,
        raw_transaction_recovery=raw_recovery,
        raw_transaction_recovery_source="output/PORTFOLIO_RAW_TRANSACTION_RECOVERY_20260820_1046.json",
    )

    assert enriched["transaction_coverage"]["status"] == "EXACT_ACCOUNT_RAW_SOURCE_VERIFIED"
    assert enriched["transaction_coverage"]["source_raw_rows_available"] is True
    assert all(row["id"] != "B4" for row in enriched["completion_blockers"])
    assert any(row["id"] == "B6" for row in enriched["completion_blockers"])
    r1 = next(row for row in enriched["requirements"] if row["id"] == "R1")
    assert "Exact-account raw BUY/SELL history is recaptured" in r1["evidence"]
    assert "Complete raw-source recovery" not in r1["remaining_proof"]


def test_completion_audit_rejects_false_completion_or_authority():
    payload = complete_payload()
    payload["complete"] = True
    payload["current_control_state"]["trade_authority"] = True

    errors = validate(payload)

    assert "completed audit must set overall_status=COMPLETE" in errors
    assert "current trade authority flag must be false" in errors


def completed_contract_payload():
    payload = complete_payload()
    _apply_schema7_r19_parity(payload)
    payload.update({
        "complete": True,
        "overall_status": "COMPLETE",
        "goal_completion_claim": True,
    })
    payload["current_control_state"].update({
        "live_state_current": True,
        "live_refresh_required_before_action": False,
    })
    payload["strategy_audit_coverage"].update({
        "status": "CURRENT_SCOPED_LIVE_REFRESH",
        "live_refresh_verified": True,
    })
    for row in payload["strategy_audit_coverage"]["audits"]:
        row["current_run_status"] = "RECORDED_WITH_ZERO_RELEVANT_DRIFT_OR_ERROR"
        if row["tool"] == "avanza_position_strategy_audit":
            row["protection_repair_required_count"] = 0
            row["protection_repair_required_orderbook_ids"] = []
    for name, control in payload["portfolio_control_coverage"].items():
        if name == "buyback":
            continue
        control["freshness"].update({
            "live_state_current": True,
            "live_refresh_verified": True,
            "requires_new_scoped_live_refresh_before_action": False,
        })
    payload["portfolio_control_coverage"]["forward_kpi"].update({
        "completed_forward_scorecard_measures": 12,
        "forward_outcome_proven": True,
    })
    payload["portfolio_control_coverage"]["artifact_reconciliation"].update({
        "status": "RECONCILED_CURRENT_LIVE_STATE",
        "count_delta_live_minus_pending": {"active_rows": 0, "buy_rows": 0, "sell_rows": 0},
    })
    payload["transaction_coverage"].update({
        "requires_new_scoped_live_refresh_before_action": False,
        "source_raw_rows_available": True,
        "same_day_buy_fill_attribution": "PROVEN_SCOPED_RECONCILIATION",
    })
    payload["scheduler_coverage"].update({
        "requires_new_scoped_live_refresh_before_action": False,
        "terminal_rows_in_active_section": 0,
    })
    payload["catalyst_coverage"]["requires_new_scoped_live_refresh_before_action"] = False
    payload["current_buyback_coverage"]["summary"]["buyback_coverage_state_counts"].update({
        "LADDER_GAP": 0,
        "LEDGER_ONLY": 61,
        "REPAIR_REQUIRED": 0,
    })
    payload["current_buyback_coverage"]["summary"]["low_exposure_decision_counts"].update({
        "INTENTIONAL_MARKER_OR_CORE_HOLD": 57,
        "REPAIR_REQUIRED": 0,
    })
    payload["current_buyback_coverage"]["schema_version"] = 10
    payload["current_buyback_coverage"]["summary"].update({
        "small_hold_revalidation_required_rows": 57,
        "small_hold_revalidation_status_counts": {
            "CURRENT": 57,
            "EXPIRED": 0,
            "MISSING": 0,
            "INVALID": 0,
        },
    })
    payload["current_sold_marker_recovery"]["status"] = "COMPLETE"
    payload["current_sold_marker_recovery"]["rows"] = []
    payload["current_sold_marker_recovery"]["row_count"] = 0
    payload["current_sold_marker_recovery"]["summary"].update({
        "repair_required_missed_path_rows": 0,
        "percentage_not_set_open_rows": 0,
        "partial_sale_attributed_active_rows": 0,
        "explicit_no_reentry_rows": 0,
        "open_material_rows": 0,
        "material_path_open_rows": 0,
        "named_exception_path_review_rows": 0,
        "remaining_open_quantity_across_material_rows": 0,
    })
    payload["current_sold_marker_recovery"]["dynamic_reconciliation"].update({
        "row_count": 0,
        "rows": [],
    })
    sold_summary = payload["current_sold_marker_recovery"]["summary"]
    payload["current_live_reconciliation"].update({
        "source": "Exact-scoped MCP plus the approved R19 schema-9 dynamic buyback and sold-marker artifacts",
        "dynamic_buyback_schema_version": 9,
        "sold_marker_summary": {
            field: sold_summary[field]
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
        },
    })
    full_history = full_history_governance_link()
    five_role = five_role_current_release_link()
    payload["generated_at"] = five_role["audit_evaluated_at"]
    payload["current_buyback_coverage"].update({
        "source": five_role["summary_bindings"]["dynamic"]["source"],
        "source_binding": copy.deepcopy(
            five_role["summary_bindings"]["dynamic"]
        ),
        "payload_sha256": five_role["roles"]["dynamic"]["payload_sha256"],
    })
    payload["current_sold_marker_recovery"].update({
        "schema_version": 6,
        "source": five_role["summary_bindings"]["remediation"]["source"],
        "source_binding": copy.deepcopy(
            five_role["summary_bindings"]["remediation"]
        ),
        "payload_sha256": five_role["roles"]["remediation"]["payload_sha256"],
    })
    payload["current_sold_marker_recovery"]["dynamic_reconciliation"][
        "source"
    ] = five_role["summary_bindings"]["dynamic"]["source"]
    payload["current_live_reconciliation"].update({
        "source": five_role["summary_bindings"]["dynamic"]["source"],
        "dynamic_buyback_schema_version": 10,
        "sold_marker_schema_version": 6,
    })
    full_history["canonical"].update({
        "source": five_role["summary_bindings"]["canonical"]["source"],
        "source_binding": copy.deepcopy(
            five_role["summary_bindings"]["canonical"]
        ),
        "payload_sha256": five_role["roles"]["canonical"]["payload_sha256"],
    })
    full_history["dynamic_mirror"].update({
        "source": five_role["summary_bindings"]["mirror"]["source"],
        "source_binding": copy.deepcopy(
            five_role["summary_bindings"]["mirror"]
        ),
        "payload_sha256": five_role["roles"]["mirror"]["payload_sha256"],
    })
    full_history["legacy_schema1_role"] = (
        "DIAGNOSTIC_ONLY_SUPERSEDED_BY_SCHEMA2"
    )
    payload["full_history_governance"] = full_history
    payload["current_live_reconciliation"]["full_history_governance"] = copy.deepcopy(
        full_history
    )
    payload["current_five_role_release"] = five_role
    payload["current_live_reconciliation"]["current_five_role_release"] = copy.deepcopy(
        five_role
    )
    path_binding = five_role["summary_bindings"]["path"]
    payload["current_path_governance"] = {
        "artifact": "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE",
        "schema_version": 2,
        "source": path_binding["source"],
        "generated_at": five_role["evaluated_at"],
        "row_count": 2305,
        "current_accounting_open_lot_ids": [],
        "current_economically_unrestored_lot_ids": [],
        "completion_blocker_codes": [],
        "source_binding": copy.deepcopy(path_binding),
        "payload_sha256": path_binding["payload_sha256"],
        "validation": {"status": "PASSED", "error_count": 0, "errors": []},
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
        },
    }
    payload["current_live_reconciliation"]["current_path_governance"] = copy.deepcopy(
        payload["current_path_governance"]
    )
    requirements = {row["id"]: row for row in payload["requirements"]}
    requirements["R3"]["governance_revision"] = "R390_DYNAMIC_FULL_HISTORY"
    requirements["R3"]["evidence"] = (
        "Approved R19 mixed-lot evidence models 4 source identities, 4 effective lineages, "
        "and 4 immutable sale lots across 4 dynamic rows; "
        "0 inner remediation rows totaling 0 shares remain open, with 0 missed-path repairs, "
        "0 unsupported material gaps, and 0 named-exception reviews."
    )
    requirements["R4"]["evidence"] = (
        "Current exact-account audits retain 0 missed-path repairs and "
        "0 unsupported material gaps under fail-closed review."
    )
    payload["completion_blockers"] = []
    for row in payload["requirements"]:
        row["status"] = "COMPLETED"
        row["remaining_proof"] = ""
    return payload


def sync_completed_r19_checkpoint(payload):
    summary = payload["current_sold_marker_recovery"]["summary"]
    checkpoint = payload["current_live_reconciliation"]
    checkpoint["sold_marker_summary"] = {
        field: summary[field]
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
    requirements = {row["id"]: row for row in payload["requirements"]}
    full_history = payload.get("full_history_governance", {})
    canonical = full_history.get("canonical", {}) if isinstance(full_history, dict) else {}
    mirror = full_history.get("dynamic_mirror", {}) if isinstance(full_history, dict) else {}
    full_prefix = (
        f"{canonical['source_identity_count']} source identities, "
        f"{canonical['effective_lineage_count']} effective lineages, and "
        f"{canonical['immutable_sale_lot_count']} immutable sale lots across "
        f"{mirror['dynamic_row_count']} dynamic rows"
        if canonical
        else f"{summary['modeled_sale_lots']} immutable sale lots"
    )
    open_row_label = "inner remediation rows" if canonical else "rows"
    requirements["R3"]["governance_revision"] = (
        "R390_DYNAMIC_FULL_HISTORY" if canonical else "R19_MIXED_LOT"
    )
    requirements["R3"]["evidence"] = (
        f"Approved R19 mixed-lot evidence models {full_prefix}; "
        f"{summary['open_material_rows']} {open_row_label} totaling "
        f"{summary['remaining_open_quantity_across_material_rows']} shares remain open, with "
        f"{summary['repair_required_missed_path_rows']} missed-path repairs, "
        f"{summary['material_path_open_rows']} unsupported material gaps, and "
        f"{summary['named_exception_path_review_rows']} named-exception reviews."
    )
    requirements["R4"]["evidence"] = (
        f"Current exact-account audits retain {summary['repair_required_missed_path_rows']} "
        f"missed-path repairs and {summary['material_path_open_rows']} unsupported material gaps "
        "under fail-closed review."
    )


def add_governed_dormant_sold_marker_ladder(payload):
    recovery = {
        "tenant_session_id": "primary",
        "account_id": "100001",
        "instrument": "Synthetic Voice Co",
        "orderbook_id": "9003",
        "sale_date": "2026-07-28",
        "sold_quantity": 316,
        "sale_attributed_active_buy_quantity": 0,
        "remaining_open_quantity": 158,
        "recorded_stage_percentages_below_marker": [8.2, 15.3],
        "recorded_stage_quantities": [79, 79],
        "state": "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED",
    }
    reconciliation = {
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "9003",
        "recovery_state": "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED",
        "remaining_open_quantity": 158,
        "sale_attributed_active_buy_quantity": 0,
        "recovery_recorded_stage_percentages_below_marker": [8.2, 15.3],
        "recovery_recorded_stage_quantities": [79, 79],
        "dynamic_row_found": True,
        "dynamic_buyback_coverage_state": "LADDER_DORMANT",
        "dynamic_low_exposure_decision": "BUILD_REVIEW",
        "dynamic_protection_classification": "CORE_HOLD_EXCEPTION",
        "dynamic_active_buy_volume": 0,
        "dynamic_target_rebuild_quantity": 158,
        "dynamic_stages_percent_below_sold_marker": [8.2, 15.3],
        "dynamic_stage_quantities": [79, 79],
        "dynamic_coverage_reason": "Stock-specific dormant review ladder for the remaining same-sale slice.",
    }
    current = payload["current_sold_marker_recovery"]
    current.update({"rows": [recovery], "row_count": 1})
    current["summary"].update({
        "repair_required_missed_path_rows": 0,
        "percentage_not_set_open_rows": 0,
        "partial_sale_attributed_active_rows": 0,
        "explicit_no_reentry_rows": 0,
        "open_material_rows": 1,
        "remaining_open_quantity_across_material_rows": 158,
    })
    current["dynamic_reconciliation"].update({"rows": [reconciliation], "row_count": 1})
    sync_completed_r19_checkpoint(payload)
    return recovery, reconciliation


def add_valid_no_reentry_sold_marker_decision(payload, *, decision=None):
    decision = decision or no_reentry_decision()
    recovery = {
        "tenant_session_id": "secondary",
        "account_id": "200002",
        "instrument": "Synthetic Exchange Co",
        "orderbook_id": "9005",
        "sale_date": "2026-07-13",
        "sold_quantity": 16,
        "closed_no_reentry_quantity": 16,
        "sale_attributed_active_buy_quantity": 0,
        "remaining_open_quantity": 0,
        "state": "EXPLICIT_NO_REENTRY_CURRENT_THESIS",
        "no_reentry_decision": decision,
    }
    reconciliation = {
        "tenant_session_id": "secondary",
        "account_id": "200002",
        "orderbook_id": "9005",
        "sale_date": "2026-07-13",
        "sold_quantity": 16,
        "closed_no_reentry_quantity": 16,
        "remaining_open_quantity": 0,
        "sale_attributed_active_buy_quantity": 0,
        "recovery_state": "EXPLICIT_NO_REENTRY_CURRENT_THESIS",
        "recovery_artifact_generated_at": "2026-08-19T00:10:00+02:00",
        "recovery_artifact_verified_at": "2026-08-19T00:15:00+02:00",
        "recovery_no_reentry_decision": decision,
        "dynamic_row_found": True,
        "dynamic_buyback_coverage_state": "LEDGER_ONLY",
        "dynamic_low_exposure_decision": "EXIT_OR_NO_REENTRY_REVIEW",
        "dynamic_protection_classification": "MARKER_EXCEPTION",
        "dynamic_active_buy_volume": 0,
        "dynamic_target_rebuild_quantity": None,
        "dynamic_latest_recent_sale_date": "2026-07-13",
        "dynamic_stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
        "dynamic_stage_quantities": None,
        "dynamic_coverage_reason": "Explicit no-reentry decision closes the exact sold slice under current evidence.",
        "dynamic_artifact_generated_at": "2026-08-19T00:20:00+02:00",
        "dynamic_no_reentry_decision": decision,
    }
    current = payload["current_sold_marker_recovery"]
    current.update({"rows": [recovery], "row_count": 1})
    current["summary"].update({
        "repair_required_missed_path_rows": 0,
        "percentage_not_set_open_rows": 0,
        "partial_sale_attributed_active_rows": 0,
        "explicit_no_reentry_rows": 1,
        "open_material_rows": 0,
        "remaining_open_quantity_across_material_rows": 0,
    })
    current["dynamic_reconciliation"].update({"rows": [reconciliation], "row_count": 1})
    sync_completed_r19_checkpoint(payload)
    return recovery, reconciliation


def test_completion_audit_accepts_a_proven_current_live_contract():
    assert validate(completed_contract_payload()) == []


def test_goal_enricher_links_one_pinned_schema2_five_role_release(tmp_path):
    root, pinned = pinned_five_role_release(tmp_path)

    link = _five_role_current_release_link(pinned, root)

    assert link["release_id"] == pinned["release_id"]
    assert set(link["roles"]) == {
        "canonical",
        "remediation",
        "dynamic",
        "path",
        "mirror",
    }
    assert link["independent_target_build"]["source_id"] == (
        "synthetic-target-build-buy-1"
    )
    assert str(link["terminal_withdrawal"]["current_credit_antal"]) == "0"
    assert link["cas_readback"]["status"] == "COMMITTED"


def test_current_native_review_binds_both_exact_accounts_and_zero_unfilled_credit(
    tmp_path,
):
    root, pinned = pinned_five_role_release(tmp_path)
    link = _five_role_current_release_link(pinned, root)

    review = _current_native_review(link, pinned["receipt"]["evaluated_at"])

    assert review["schema_version"] == 1
    assert review["publication_release_id"] == link["release_id"]
    assert review["native_generation_id"] == link["native_source_generation"][
        "generation_id"
    ]
    assert review["freshness"] == "CURRENT"
    assert set(review["accounts"]) == {"primary:100001", "secondary:200002"}
    assert review["active_unfilled_recovery"] == link["active_unfilled_sources"]
    assert review["economic_restoration_credit_from_unfilled"] == "0"
    assert review["accounts"]["primary:100001"]["facts"]["active_buy_stop_count"] == 2
    assert review["accounts"]["secondary:200002"]["facts"]["active_buy_stop_count"] == 1
    for account in review["accounts"].values():
        assert account["facts"]["authorization_off"] is True
        assert account["facts"]["paper_mode_off"] is True
        assert account["source_binding"] in link["native_mcp_account_bindings"]
        assert all(
            row["key"].startswith("sources/")
            for row in account["source_result_bindings"].values()
        )


def _pinned_current_audit_fixture(tmp_path):
    root, pinned = pinned_five_role_release(tmp_path)
    evaluated_at = pinned["receipt"]["evaluated_at"]
    prior = complete_payload()
    prior["generated_at"] = "2026-10-04T20:00:00+02:00"
    enriched = enrich(
        prior,
        {},
        official_close_reachability={
            "artifact": "TEST_OFFICIAL_CLOSE_REACHABILITY",
            "generated_at": evaluated_at,
            "rows": [],
        },
        current_raw_boundary={
            "artifact": "TEST_FULL_RAW_BOUNDARY",
            "generated_at": evaluated_at,
            "current_boundary": {"truncation_risk": False},
        },
        pinned_five_role_release=pinned,
        five_role_publication_root=root,
        generated_at=evaluated_at,
    )
    return root, pinned, prior, enriched


def test_pinned_current_audit_keeps_stale_claims_historical_and_session_unknown(
    tmp_path,
):
    _, pinned, prior, enriched = _pinned_current_audit_fixture(tmp_path)
    prior_control = copy.deepcopy(prior["current_control_state"])

    native = enriched["current_native_review"]
    assert native["publication_release_id"] == pinned["release_id"]
    assert native["evidence_as_of"] == enriched["current_five_role_release"][
        "native_source_generation"
    ]["evidence_completed_at"]
    assert native["evidence_as_of"] != prior["generated_at"]
    historical = enriched["historical_audit_context"]
    assert historical["source_generated_at"] == prior["generated_at"]
    assert historical["sections"]["current_control_state"] == prior_control
    assert enriched["current_control_state"]["session"] == (
        "UNKNOWN_PENDING_VERIFIED_VENUE_SESSION"
    )
    assert enriched["current_control_state"]["session_verification"] == "UNAVAILABLE"
    assert enriched["current_control_state"]["monitoring_between_invocations"] is False
    assert all(
        row["status"] == "UNAVAILABLE"
        for row in enriched["current_review_sections"].values()
    )
    assert enriched["current_four_results"]["decision_freshness"]["status"] == (
        "UNAVAILABLE"
    )
    assert enriched["current_four_results"]["economic_exposure"][
        "unfilled_recovery_economic_credit_antal"
    ] == "0"
    assert {row["id"] for row in enriched["completion_blockers"]} >= {
        "B6", "B11", "B13", "B15"
    }
    assert enriched["complete"] is False
    assert enriched["goal_completion_claim"] is False
    assert validate(enriched) == []


@pytest.mark.parametrize(
    "corruption, expected_error",
    (
        ("omit_b15", "current native unknown audit facts require exact B15 blocker"),
        (
            "unfilled_economic_credit",
            "current native review release or generation provenance differs",
        ),
        (
            "wrong_native_release",
            "current native review release or generation provenance differs",
        ),
        ("tampered_account_facts", "current native review account digest differs"),
    ),
)
def test_pinned_current_audit_rejects_unbound_or_overcredited_native_claims(
    tmp_path, corruption, expected_error
):
    _, _, _, audit = _pinned_current_audit_fixture(tmp_path)
    assert validate(audit) == []

    if corruption == "omit_b15":
        audit["completion_blockers"] = [
            row for row in audit["completion_blockers"] if row["id"] != "B15"
        ]
    elif corruption == "unfilled_economic_credit":
        audit["current_native_review"]["economic_restoration_credit_from_unfilled"] = "1"
    elif corruption == "wrong_native_release":
        audit["current_native_review"]["publication_release_id"] = "2" * 64
    else:
        audit["current_native_review"]["accounts"]["primary:100001"]["facts"][
            "active_buy_stop_count"
        ] += 1

    assert any(expected_error in error for error in validate(audit))


def test_current_pinned_audit_structural_gate_passes_but_completion_gate_fails(
    tmp_path, monkeypatch, capsys
):
    root, _, _, audit = _pinned_current_audit_fixture(tmp_path)
    audit_path = tmp_path / "current-audit.json"
    audit_path.write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")

    command = [
        "verify_goal_completion_audit.py",
        "--audit",
        str(audit_path),
        "--publication-root",
        str(root),
    ]
    monkeypatch.setattr(sys, "argv", command)
    assert main() == 0
    monkeypatch.setattr(sys, "argv", [*command, "--require-complete"])
    assert main() == 1
    assert "objective remains incomplete" in capsys.readouterr().out


def test_goal_enricher_rejects_pointer_change_after_pinned_readback(tmp_path):
    root, pinned = pinned_five_role_release(tmp_path)
    (root / "current").unlink()
    (root / "current").symlink_to(f"releases/{'f' * 64}")

    with pytest.raises(
        ValueError,
        match="current pointer changed after readback",
    ):
        _five_role_current_release_link(pinned, root)


def test_goal_enricher_rejects_bound_native_account_bytes_changed_after_publication(
    tmp_path,
):
    root, pinned = pinned_five_role_release(tmp_path)
    account_binding = pinned["receipt"]["native_mcp_account_bindings"][0]
    account_path = Path(account_binding["path"])
    account_payload = json.loads(account_path.read_text(encoding="utf-8"))
    account_payload["generated_at"] = "2026-10-15T00:00:00+02:00"
    account_path.write_text(
        json.dumps(account_payload, indent=2) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError) as raised:
        _five_role_current_release_link(pinned, root)

    assert any(
        marker in str(raised.value).lower()
        for marker in ("semantic publication validation failed", "source hash changed")
    )


@pytest.mark.parametrize(
    "corruption",
    ("missing", "expired", "mixed_account", "truncated_sources"),
)
def test_current_audit_rejects_changed_exact_native_account_evidence(
    tmp_path, corruption
):
    root, pinned = pinned_five_role_release(tmp_path)
    binding = pinned["receipt"]["native_mcp_account_bindings"][0]
    path = Path(binding["path"])
    if corruption == "missing":
        path.unlink()
    else:
        account = json.loads(path.read_text(encoding="utf-8"))
        if corruption == "expired":
            account["generated_at"] = "2026-10-04T20:00:00+02:00"
        elif corruption == "mixed_account":
            account["scope"]["account_id"] = "foreign-account"
        else:
            account["sources"].pop()
            account["source_count"] -= 1
        path.write_text(json.dumps(account, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(ValueError) as raised:
        _five_role_current_release_link(pinned, root)

    assert any(
        marker in str(raised.value).lower()
        for marker in ("semantic publication validation failed", "source hash changed", "missing")
    )


def test_goal_enricher_uses_only_pinned_roles_for_all_current_summaries(tmp_path):
    root, pinned = pinned_five_role_release(tmp_path)
    evaluated_at = pinned["receipt"]["evaluated_at"]
    enriched = enrich(
        complete_payload(),
        {},
        current_buyback={"artifact": "EVIL_DYNAMIC", "schema_version": 999},
        sold_marker_recovery={"artifact": "EVIL_REMEDIATION", "schema_version": 999},
        full_history_canonical={"artifact": "EVIL_CANONICAL", "schema_version": 999},
        full_dynamic_governance_mirror={"artifact": "EVIL_MIRROR", "schema_version": 999},
        official_close_reachability={
            "artifact": "TEST_OFFICIAL_CLOSE_REACHABILITY",
            "generated_at": evaluated_at,
            "rows": [],
        },
        current_raw_boundary={
            "artifact": "TEST_FULL_RAW_BOUNDARY",
            "generated_at": evaluated_at,
            "current_boundary": {"truncation_risk": False},
        },
        pinned_five_role_release=pinned,
        five_role_publication_root=root,
        generated_at=evaluated_at,
    )
    link = enriched["current_five_role_release"]

    copied = {
        "dynamic": enriched["current_buyback_coverage"],
        "remediation": enriched["current_sold_marker_recovery"],
        "canonical": enriched["full_history_governance"]["canonical"],
        "mirror": enriched["full_history_governance"]["dynamic_mirror"],
        "path": enriched["current_path_governance"],
    }
    for role, summary in copied.items():
        expected = link["summary_bindings"][role]
        assert summary["source_binding"] == expected
        assert summary["source"] == expected["source"]
        assert summary["payload_sha256"] == link["roles"][role]["payload_sha256"]
        assert str(root / "releases" / pinned["release_id"]) in summary["source"]

    assert "EVIL" not in json.dumps(copied, sort_keys=True)


def test_pinned_schema3_history_avoids_legacy_b9_count_but_keeps_recovery_gap(
    tmp_path,
):
    root, pinned = pinned_five_role_release(tmp_path)
    evaluated_at = pinned["receipt"]["evaluated_at"]
    enriched = enrich(
        complete_payload(),
        {},
        official_close_reachability={
            "artifact": "TEST_OFFICIAL_CLOSE_REACHABILITY",
            "generated_at": evaluated_at,
            "rows": [],
        },
        current_raw_boundary={
            "artifact": "TEST_FULL_RAW_BOUNDARY",
            "generated_at": evaluated_at,
            "current_boundary": {"truncation_risk": False},
        },
        pinned_five_role_release=pinned,
        five_role_publication_root=root,
        generated_at=evaluated_at,
    )
    blockers = {row["id"]: row for row in enriched["completion_blockers"]}

    assert "B9" not in blockers
    assert blockers["B11"]["type"] == "PINNED_SCHEMA2_RECOVERY_AND_PATH_GAP"
    assert "20 economically unrestored shares" in blockers["B11"]["item"]


def test_current_native_under25_screen_includes_borderline_and_unset_targets():
    below = _classify_native_under25_position({
        "Order Book ID": "101",
        "Stock": "Small Holding",
        "Volume": 5,
        "Value": "19,999 SEK",
    })
    borderline = _classify_native_under25_position({
        "Order Book ID": "102",
        "Stock": "Borderline Holding",
        "Volume": 7,
        "Value": "24,999 SEK",
    })

    assert below["exposure_band"] == "BELOW_20000"
    assert borderline["exposure_band"] == "BORDERLINE_20000_TO_BELOW_25000"
    assert {below["approved_target_status"], borderline["approved_target_status"]} == {
        "TARGET_UNVERIFIED"
    }
    assert below["economic_gap_status"] == borderline["economic_gap_status"] == (
        "UNKNOWN_TARGET_GAP"
    )
    assert _classify_native_under25_position({"Value": "25,000 SEK"}) is None
    assert _classify_native_under25_position({"Value": "unknown"}) is None


def _current_review_evidence_fixture(
    tmp_path, *, observed_at="2026-10-15T09:59:00+02:00", session_state="UNKNOWN"
):
    release_id = "1" * 64
    native_generation_id = "native-generation-current"
    scopes = [
        {"tenant_session_id": "primary", "account_id": "100001"},
        {"tenant_session_id": "secondary", "account_id": "200002"},
    ]
    section = {
        "artifact": "PORTFOLIO_CURRENT_REVIEW_SECTION",
        "schema_version": 1,
        "section": "venue_session",
        "release_id": release_id,
        "native_generation_id": native_generation_id,
        "exact_scopes": copy.deepcopy(scopes),
        "evidence_as_of": observed_at,
        "source_ids": ["inert-venue-calendar-source"],
        "review_result": {"session_state": session_state},
    }
    path = tmp_path / "current-review-section.json"
    path.write_text(json.dumps(section, indent=2) + "\n", encoding="utf-8")
    source_binding = {
        "path": str(path),
        "raw_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "payload_sha256": _payload_sha256(section),
    }
    evidence = {
        "artifact": "PORTFOLIO_CURRENT_REVIEW_EVIDENCE",
        "schema_version": 1,
        "release_id": release_id,
        "native_generation_id": native_generation_id,
        "exact_scopes": copy.deepcopy(scopes),
        "sections": {"venue_session": {"source_binding": source_binding}},
    }
    link = {
        "release_id": release_id,
        "native_source_generation": {
            "generation_id": native_generation_id,
            "evidence_started_at": "2026-10-15T09:00:00+02:00",
        },
    }
    return link, evidence, section, path


def test_missing_current_review_evidence_keeps_session_unavailable():
    sections = _current_review_sections(
        {"release_id": "1" * 64, "native_source_generation": {}},
        "2026-10-15T10:00:00+02:00",
        None,
    )

    assert len(sections) == 6
    assert all(
        row["status"] == "UNAVAILABLE"
        and row["source_binding"] is None
        and row["evidence_as_of"] is None
        for row in sections.values()
    )
    assert sections["venue_session"]["status"] == "UNAVAILABLE"


@pytest.mark.parametrize("session_state", ("PRE_MARKET", "HOLIDAY", "UNKNOWN"))
def test_bound_current_review_section_remains_blocked_pending_semantic_review(
    tmp_path, session_state
):
    link, evidence, _, _ = _current_review_evidence_fixture(
        tmp_path, session_state=session_state
    )

    sections = _current_review_sections(
        link, "2026-10-15T10:00:00+02:00", evidence
    )

    assert sections["venue_session"]["status"] == "BLOCKED"
    assert sections["venue_session"]["source_binding"] == evidence["sections"][
        "venue_session"
    ]["source_binding"]
    assert all(
        row["status"] == "UNAVAILABLE"
        for name, row in sections.items()
        if name != "venue_session"
    )


@pytest.mark.parametrize(
    "corruption, expected_error",
    (
        ("wrong_release", "not bound to the pinned release"),
        ("mixed_generation", "not bound to the pinned release"),
        ("foreign_account", "wrong exact-account scope"),
        ("expired", "stale or incomplete: venue_session"),
        ("truncated_source_ids", "stale or incomplete: venue_session"),
        ("missing_bound_source", "source is missing"),
    ),
)
def test_current_review_evidence_fails_closed_on_mixed_or_stale_sources(
    tmp_path, corruption, expected_error
):
    link, evidence, section, path = _current_review_evidence_fixture(tmp_path)
    if corruption == "wrong_release":
        evidence["release_id"] = "2" * 64
    elif corruption == "mixed_generation":
        evidence["native_generation_id"] = "different-generation"
    elif corruption == "foreign_account":
        evidence["exact_scopes"][1]["account_id"] = "foreign-account"
    elif corruption == "missing_bound_source":
        path.unlink()
    else:
        if corruption == "expired":
            section["evidence_as_of"] = "2026-10-15T08:00:00+02:00"
        else:
            section["source_ids"] = []
        path.write_text(json.dumps(section, indent=2) + "\n", encoding="utf-8")
        evidence["sections"]["venue_session"]["source_binding"].update({
            "raw_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "payload_sha256": _payload_sha256(section),
        })

    with pytest.raises(ValueError, match=expected_error):
        _current_review_sections(link, "2026-10-15T10:00:00+02:00", evidence)


def test_reenrichment_preserves_pinned_native_and_terminal_source_times(tmp_path):
    root, pinned = pinned_five_role_release(tmp_path)
    evaluated_at = pinned["receipt"]["evaluated_at"]
    inputs = {
        "official_close_reachability": {
            "artifact": "TEST_OFFICIAL_CLOSE_REACHABILITY",
            "generated_at": evaluated_at,
            "rows": [],
        },
        "current_raw_boundary": {
            "artifact": "TEST_FULL_RAW_BOUNDARY",
            "generated_at": evaluated_at,
            "current_boundary": {"truncation_risk": False},
        },
        "pinned_five_role_release": pinned,
        "five_role_publication_root": root,
        "generated_at": evaluated_at,
    }
    first = enrich(complete_payload(), {}, **inputs)
    second = enrich(first, {}, **inputs)
    first_link = first["current_five_role_release"]
    second_link = second["current_five_role_release"]

    assert first_link["native_source_generation"] == second_link[
        "native_source_generation"
    ]
    assert first_link["terminal_withdrawal"] == second_link["terminal_withdrawal"]
    assert first_link["evaluated_at"] == second_link["evaluated_at"] == evaluated_at
    assert first["current_path_governance"] == second["current_path_governance"]


def test_pinned_schema2_compact_roles_preserve_fractional_quantities(tmp_path):
    assert _display_exact_quantity("140") == "140"
    assert _display_exact_quantity("130.100") == "130.1"

    root, pinned = pinned_five_role_release(
        tmp_path, fractional_quantity=True
    )
    evaluated_at = pinned["receipt"]["evaluated_at"]

    enriched = enrich(
        complete_payload(),
        {},
        official_close_reachability={
            "artifact": "TEST_OFFICIAL_CLOSE_REACHABILITY",
            "generated_at": evaluated_at,
            "rows": [],
        },
        current_raw_boundary={
            "artifact": "TEST_FULL_RAW_BOUNDARY",
            "generated_at": evaluated_at,
            "current_boundary": {"truncation_risk": False},
        },
        pinned_five_role_release=pinned,
        five_role_publication_root=root,
        generated_at=evaluated_at,
    )

    dynamic = enriched["current_buyback_coverage"]
    recovery = enriched["current_sold_marker_recovery"]
    assert dynamic["validation"]["status"] == "PASSED"
    assert recovery["dynamic_reconciliation"]["status"] == "PASSED"
    assert dynamic["summary"]["economic_unrestored_quantity_exact"] == "140.1"
    assert recovery["summary"]["economic_unrestored_quantity_exact"] == "140.1"
    assert recovery["rows"][0]["sale_lots"][0]["sold_quantity"] == "130.1"
    assert recovery["rows"][0]["normalized_sale_quantity_total"] == "130.1"
    assert dynamic["rows"][0]["economic_unrestored_quantity_exact"] == "130.1"


def test_pinned_schema2_compact_roles_reject_malformed_fractional_quantity(tmp_path):
    root, pinned = pinned_five_role_release(tmp_path)
    pinned["roles"]["remediation"]["rows"][0]["sale_lots"][0][
        "sold_quantity"
    ] = "NaN"

    with pytest.raises(
        ValueError,
        match=(
            "five-role receipt metadata or binding is invalid: remediation"
            "|semantic publication validation failed"
        ),
    ):
        enrich(
            complete_payload(),
            {},
            pinned_five_role_release=pinned,
            five_role_publication_root=root,
            generated_at=pinned["receipt"]["evaluated_at"],
        )


def test_pinned_schema2_unmarked_schema10_and_schema6_keep_legacy_contract():
    payload = completed_contract_payload()
    assert payload["current_buyback_coverage"].get("validation", {}).get(
        "contract"
    ) != "PINNED_SCHEMA2_COMPACT_DYNAMIC_ROLE"
    assert payload["current_sold_marker_recovery"]["dynamic_reconciliation"].get(
        "contract"
    ) != "PINNED_SCHEMA2_COMPACT_ROLE_PARITY"

    assert validate(payload) == []


def sync_five_role_checkpoint(payload):
    payload["current_live_reconciliation"]["current_five_role_release"] = copy.deepcopy(
        payload["current_five_role_release"]
    )


def test_completion_audit_rejects_missing_schema2_five_role_release():
    payload = completed_contract_payload()
    del payload["current_five_role_release"]
    del payload["current_live_reconciliation"]["current_five_role_release"]

    errors = validate(payload)

    assert "schema-2 current five-role release link is missing" in errors


def test_completion_audit_rejects_mixed_role_schema():
    payload = completed_contract_payload()
    payload["current_five_role_release"]["roles"]["dynamic"]["schema_version"] = 9
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "five-role dynamic artifact or schema is stale/mixed" in errors


def test_completion_audit_rejects_mixed_graph_generation_or_source_binding():
    payload = completed_contract_payload()
    payload["current_five_role_release"]["roles"]["mirror"][
        "governance_binding"
    ]["normalized_graph_sha256"] = "f" * 64
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "five-role mirror graph/generation/source binding is mixed" in errors


def test_completion_audit_rejects_source_binding_digest_corruption():
    payload = completed_contract_payload()
    payload["current_five_role_release"]["source_bindings"][0][
        "payload_sha256"
    ] = "f" * 64
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "five-role source binding digest mismatch" in errors


def test_completion_audit_rejects_swapped_dynamic_summary_binding():
    payload = completed_contract_payload()
    remediation = payload["current_five_role_release"]["summary_bindings"][
        "remediation"
    ]
    payload["current_buyback_coverage"].update({
        "source": remediation["source"],
        "source_binding": copy.deepcopy(remediation),
        "payload_sha256": remediation["payload_sha256"],
    })

    errors = validate(payload)

    assert "dynamic summary is not bound to the current five-role release" in errors


def test_completion_audit_rejects_corrupt_schema2_canonical_summary_digest():
    payload = completed_contract_payload()
    payload["full_history_governance"]["canonical"]["payload_sha256"] = "f" * 64
    payload["current_live_reconciliation"]["full_history_governance"] = copy.deepcopy(
        payload["full_history_governance"]
    )

    errors = validate(payload)

    assert "canonical summary source or payload digest differs from its pinned role" in errors


def test_completion_audit_rejects_wrong_or_duplicated_native_exact_scope():
    payload = completed_contract_payload()
    native = payload["current_five_role_release"]["native_source_generation"]
    native["exact_scopes"] = [
        {"tenant_session_id": "primary", "account_id": "100001"},
        {"tenant_session_id": "primary", "account_id": "100001"},
    ]
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "five-role native exact scope is incomplete or duplicated" in errors


def test_completion_audit_rejects_stale_native_source_window():
    payload = completed_contract_payload()
    native = payload["current_five_role_release"]["native_source_generation"]
    evaluated_at = datetime.fromisoformat(
        payload["current_five_role_release"]["evaluated_at"]
    )
    native["evidence_started_at"] = (
        evaluated_at - timedelta(hours=2)
    ).isoformat()
    native["evidence_completed_at"] = (
        evaluated_at - timedelta(minutes=90)
    ).isoformat()
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "five-role native source evidence chronology or freshness is invalid" in errors


def test_completion_audit_rejects_native_account_authorization_not_off():
    payload = completed_contract_payload()
    payload["current_five_role_release"]["native_mcp_account_bindings"][0][
        "authorization_off"
    ] = False
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "five-role native account binding contains incomplete evidence" in errors


def test_completion_audit_rejects_active_unfilled_economic_credit():
    payload = completed_contract_payload()
    payload["current_five_role_release"]["active_unfilled_sources"][
        "economic_restoration_credit_antal"
    ] = "1"
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert (
        "active unfilled sources receive execution or economic-restoration credit"
        in errors
    )


def test_completion_audit_rejects_sold_lot_or_source_parity_drift():
    payload = completed_contract_payload()
    payload["current_five_role_release"]["current_parity"][
        "omitted_source_count"
    ] = 1
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "five-role current parity retains omitted_source_count" in errors


def test_completion_audit_rejects_buy410_recovery_or_economic_credit():
    payload = completed_contract_payload()
    link = payload["current_five_role_release"]
    for row in (
        link["independent_target_build_sources"][0],
        link["independent_target_build"],
        link["current_parity"]["independent_target_build_sources"][0],
        link["current_parity"]["independent_target_build"],
    ):
        row.update({
            "sold_lot_allocation_antal": 25,
            "economic_restoration_credit_antal": 25,
            "target_allocations": [
                {"sale_lot_id": "forbidden", "quantity_antal": 25}
            ],
        })
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "independent target-build source must have zero sold_lot_allocation_antal" in errors
    assert "independent target-build source must have zero economic_restoration_credit_antal" in errors
    assert "independent target-build source must not allocate to a sold lot" in errors


def test_completion_audit_uses_current_independent_source_instead_of_historical_id():
    payload = completed_contract_payload()
    payload["current_five_role_release"] = five_role_current_release_link(
        target_build_source_id="synthetic-current-target-build",
        target_build_quantity=215,
    )
    sync_five_role_checkpoint(payload)

    assert validate(payload) == []


@pytest.mark.parametrize("corruption", ("missing", "duplicate", "credit"))
def test_completion_audit_rejects_invalid_current_independent_source_set(
    corruption,
):
    payload = completed_contract_payload()
    link = payload["current_five_role_release"]
    if corruption == "missing":
        link["independent_target_build_sources"] = []
    elif corruption == "duplicate":
        link["independent_target_build_sources"].append(
            copy.deepcopy(link["independent_target_build_sources"][0])
        )
    else:
        link["independent_target_build_sources"][0][
            "economic_restoration_credit_antal"
        ] = 1
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert any("independent target-build" in error.lower() for error in errors), errors


def test_completion_audit_rejects_source_transition_digest_mismatch():
    payload = completed_contract_payload()
    link = payload["current_five_role_release"]
    link["source_transition_evidence"]["replacement_set_sha256"] = "f" * 64
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert any("source-transition" in error.lower() for error in errors), errors


def test_completion_audit_rejects_elapsed_terminal_current_credit_or_lost_history():
    payload = completed_contract_payload()
    payload["current_five_role_release"]["terminal_withdrawal"].update(
        {"current_credit_antal": 1, "history_preserved": False}
    )
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert "elapsed terminal decisions retain current credit" in errors
    assert (
        "elapsed terminal decisions must be withdrawn while immutable history remains"
        in errors
    )


def test_completion_audit_rejects_uncommitted_or_blocked_five_role_release():
    payload = completed_contract_payload()
    payload["current_five_role_release"]["cas_readback"]["status"] = "UNKNOWN"
    payload["current_five_role_release"]["completion_blocker_codes"] = [
        "PATH_EVIDENCE_INCOMPLETE"
    ]
    sync_five_role_checkpoint(payload)

    errors = validate(payload)

    assert (
        "five-role CAS/current-pointer readback did not prove a committed release"
        in errors
    )
    assert "completed goal retains five-role completion blocker codes" in errors


def fresh_account_audit_payload(*, completed):
    if completed:
        return completed_contract_payload()
    payload = complete_payload()
    payload["current_control_state"].update({
        "live_state_current": True,
        "live_checkpoint_status": "CURRENT_SCOPED_LIVE_REFRESH_BUT_OTHER_GATES_OPEN",
    })
    coverage = payload["strategy_audit_coverage"]
    coverage.update({
        "status": "LIVE_REFRESH_VERIFIED_REVIEW_REQUIRED",
        "live_refresh_verified": True,
        "holding_only_exception_metadata": {"status": "COMPLETE", "count": 0, "expected_count": 0, "entries": []},
    })
    for row in coverage["audits"]:
        row["current_run_status"] = "RECORDED_WITH_ZERO_RELEVANT_DRIFT_OR_ERROR"
        if row["tool"] == "avanza_position_strategy_audit":
            row.update({"protection_repair_required_count": 0, "protection_repair_required_orderbook_ids": []})
    return payload


POSITION_AUDIT_WRAPPERS = [
    (), ("result",), ("payload",), ("result", "result"),
    ("result", "payload"), ("payload", "result"), ("metadata", "payload"),
]


@pytest.mark.parametrize("complete", [False, True], ids=["live-review", "completed"])
@pytest.mark.parametrize("wrappers", POSITION_AUDIT_WRAPPERS)
@pytest.mark.parametrize(
    "disqualifier, message",
    [
        ({"audit_scope": "INSTRUMENT", "requested_orderbook_ids": ["sample-share"]}, "must be ACCOUNT-scoped"),
        ({"audit_scope": "ACCOUNT", "requested_orderbook_ids": ["sample-share"]}, "instrument filter cannot prove whole-account coverage"),
        ({"refresh_requested": False}, "refresh_requested must be true for fresh evidence"),
        ({"refresh": False}, "refresh must be true for fresh evidence"),
        ({"cached": True}, "cached evidence cannot prove a fresh audit"),
        ({"account_audit_complete": None}, "account_audit_complete is invalid for account-wide evidence"),
        ({"arguments": {"orderbook_id": "sample-share"}}, "orderbook_id instrument filter cannot prove whole-account coverage"),
        ({"request": {"arguments": {"orderbook_ids": ["sample-share"]}}}, "orderbook_ids instrument filter cannot prove whole-account coverage"),
        ({"sources": {"portfolio": {"age_ms": 0, "from_cache": True}}}, "from_cache evidence cannot prove a fresh audit"),
    ],
)
def test_position_audit_rejects_scoped_or_cached_completion_evidence(complete, wrappers, disqualifier, message):
    payload = fresh_account_audit_payload(completed=complete)
    assert validate(payload) == []
    row = next(row for row in payload["strategy_audit_coverage"]["audits"] if row["tool"] == "avanza_position_strategy_audit")
    row.update({
        "complete": True,
        "audit_scope": "ACCOUNT",
        "requested_orderbook_ids": None,
        "refresh_requested": True,
        "account_audit_complete": True,
        "governance_review_eligible": True,
    })
    evidence = row
    for key in wrappers:
        evidence[key] = {}
        evidence = evidence[key]
    evidence.update({"complete": True, **disqualifier})
    original = copy.deepcopy(payload)

    errors = validate(payload)

    assert any(message in error for error in errors)
    assert payload == original


@pytest.mark.parametrize("complete", [False, True], ids=["live-review", "completed"])
@pytest.mark.parametrize("wrappers", POSITION_AUDIT_WRAPPERS)
def test_completion_audit_accepts_explicit_fresh_account_evidence(complete, wrappers):
    payload = fresh_account_audit_payload(completed=complete)
    before = copy.deepcopy(payload)
    for row in payload["strategy_audit_coverage"]["audits"]:
        if row["tool"] != "avanza_position_strategy_audit":
            continue
        evidence = row
        for key in wrappers:
            evidence[key] = {}
            evidence = evidence[key]
        evidence.update({
            "audit_scope": "ACCOUNT",
            "requested_orderbook_ids": None,
            "refresh_requested": True,
            "account_audit_complete": True,
            "governance_review_eligible": True,
            "complete": True,
            "sources": {
                name: {"age_ms": 1000, "from_cache": False}
                for name in ("portfolio", "stoplosses", "open_orders")
            },
        })
    original = copy.deepcopy(payload)

    assert validate(before) == []
    assert validate(payload) == []
    assert payload == original
    if complete:
        payload["strategy_audit_coverage"]["audits"][0]["current_run_status"] = "NOT_RUN_SESSION_UNAVAILABLE"
        assert "every exact position and stop audit must be recorded with zero relevant drift or error" in validate(payload)


@pytest.mark.parametrize("scope", ["UNKNOWN", "", None, [], 1])
@pytest.mark.parametrize("require_fresh", [False, True])
def test_position_audit_rejects_explicit_unknown_scope(scope, require_fresh):
    row = {"tenant_session_id": "example-tenant", "result": {"payload": {"audit_scope": scope, "complete": True}}}
    errors = []

    _validate_position_audit_evidence(row, errors, require_fresh=require_fresh, require_complete=require_fresh)

    assert any("audit_scope is invalid" in error for error in errors)


@pytest.mark.parametrize("flag", ["account_audit_complete", "governance_review_eligible"])
def test_position_audit_review_flags_cannot_be_promoted_to_completion(flag):
    row = {
        "tenant_session_id": "example-tenant",
        "result": {"audit_scope": "ACCOUNT", "refresh_requested": True, flag: False, "complete": True},
    }
    review_errors = []
    completion_errors = []

    _validate_position_audit_evidence(row, review_errors, require_fresh=True, require_complete=False)
    _validate_position_audit_evidence(row, completion_errors, require_fresh=True, require_complete=True)

    assert review_errors == []
    assert any(f"{flag} is invalid" in error for error in completion_errors)


def test_position_audit_request_refresh_false_cannot_be_masked_by_fresh_result():
    row = {
        "tenant_session_id": "example-tenant",
        "request": {"arguments": {"refresh": False}},
        "result": {"audit_scope": "ACCOUNT", "refresh_requested": True, "account_audit_complete": True, "complete": True},
    }
    errors = []

    _validate_position_audit_evidence(row, errors, require_fresh=True, require_complete=True)

    assert any("audit.request.arguments refresh must be true" in error for error in errors)


@pytest.mark.parametrize(
    "flag, value",
    [
        ("refresh_requested", None), ("refresh_requested", 1), ("refresh", "true"),
        ("cached", 0), ("account_audit_complete", 1), ("governance_review_eligible", "true"),
        ("requested_orderbook_ids", []),
    ],
)
def test_position_audit_rejects_malformed_explicit_account_evidence(flag, value):
    row = {"tenant_session_id": "example-tenant", "payload": {flag: value, "complete": True}}
    errors = []

    _validate_position_audit_evidence(row, errors, require_fresh=True, require_complete=True)

    assert errors


@pytest.mark.parametrize("selector", ["orderbook_id", "orderbook_ids"])
@pytest.mark.parametrize("value", [None, "", [], {}])
def test_position_audit_rejects_raw_selectors_even_if_empty(selector, value):
    row = {
        "tenant_session_id": "example-tenant",
        "audit_scope": "ACCOUNT",
        "complete": True,
        "payload": {"request": {"arguments": {selector: value}}},
    }
    errors = []

    _validate_position_audit_evidence(row, errors, require_fresh=True, require_complete=True)

    assert any(f"{selector} instrument filter cannot prove whole-account coverage" in error for error in errors)


@pytest.mark.parametrize("flag", [None, "false", "true", 0, 1, [], {}])
@pytest.mark.parametrize("require_fresh", [False, True])
def test_position_audit_rejects_malformed_source_cache_flags(flag, require_fresh):
    row = {
        "tenant_session_id": "example-tenant",
        "audit_scope": "ACCOUNT",
        "refresh_requested": True,
        "account_audit_complete": True,
        "governance_review_eligible": True,
        "result": {"payload": {"sources": {"open_orders": {"age_ms": 0, "from_cache": flag}}}},
    }
    errors = []

    _validate_position_audit_evidence(row, errors, require_fresh=require_fresh, require_complete=require_fresh)

    assert any("audit.result.payload.sources.open_orders from_cache" in error for error in errors)


@pytest.mark.parametrize("sources", [None, [], {"portfolio": None}, {"portfolio": "fresh"}])
def test_position_audit_rejects_malformed_source_mapping(sources):
    row = {"tenant_session_id": "example-tenant", "result": {"sources": sources, "complete": True}}
    errors = []

    _validate_position_audit_evidence(row, errors, require_fresh=True, require_complete=True)

    assert errors


@pytest.mark.parametrize("age_ms", [0, 86400000, None])
def test_position_audit_does_not_infer_cache_authority_from_source_age(age_ms):
    row = {
        "tenant_session_id": "example-tenant",
        "audit_scope": "ACCOUNT",
        "refresh_requested": True,
        "account_audit_complete": True,
        "governance_review_eligible": True,
        "sources": {"portfolio": {"age_ms": age_ms}},
    }
    errors = []

    _validate_position_audit_evidence(row, errors, require_fresh=True, require_complete=True)

    assert errors == []
    row["sources"]["portfolio"]["from_cache"] = False
    _validate_position_audit_evidence(row, errors, require_fresh=True, require_complete=True)
    assert errors == []
    row["refresh_requested"] = False
    _validate_position_audit_evidence(row, errors, require_fresh=True, require_complete=True)
    assert any("refresh_requested must be true for fresh evidence" in error for error in errors)


@pytest.mark.parametrize("completed", [False, True], ids=["live-review", "completed"])
@pytest.mark.parametrize("wrappers", POSITION_AUDIT_WRAPPERS)
@pytest.mark.parametrize("failure, message", [
    ({"ok": False, "error": "HTTP Error 401: Unauthorized"}, "ok indicates failed"),
    ({"ok": False}, "ok indicates failed"),
    ({"isError": True}, "isError indicates failed"),
    ({"error": "Synthetic provider error"}, "error cannot prove"),
    ({"errors": ["Synthetic provider error"]}, "errors cannot prove"),
    ({"errors": {"portfolio": "Synthetic provider error"}}, "errors cannot prove"),
    ({"sources": {"portfolio": {"available": False, "from_cache": False}}}, "available indicates failed"),
    ({"sources": {"stoplosses": {"result": {"ok": False}}}}, "ok indicates failed"),
    ({"sources": {"open_orders": {"payload": {"error": "Synthetic provider error"}}}}, "error cannot prove"),
])
def test_position_audit_failed_calls_and_sources_cannot_prove_fresh_evidence(completed, wrappers, failure, message):
    payload = fresh_account_audit_payload(completed=completed)
    assert validate(payload) == []
    row = next(row for row in payload["strategy_audit_coverage"]["audits"] if row["tool"] == "avanza_position_strategy_audit")
    row.update({"ok": True, "complete": True, "governance_complete": True})
    evidence = row
    for key in wrappers:
        evidence[key] = {}
        evidence = evidence[key]
    evidence.update(failure)
    original = copy.deepcopy(payload)

    errors = validate(payload)

    assert any(message in error for error in errors)
    assert payload == original


@pytest.mark.parametrize("flag", ["complete", "governance_complete"])
@pytest.mark.parametrize("wrappers", POSITION_AUDIT_WRAPPERS)
@pytest.mark.parametrize("require_fresh", [False, True])
def test_position_audit_explicit_incompleteness_cannot_be_promoted_to_completion(flag, wrappers, require_fresh):
    row = {"tenant_session_id": "example-tenant", "complete": True, "governance_complete": True}
    evidence = row
    for key in wrappers:
        evidence[key] = {}
        evidence = evidence[key]
    evidence[flag] = False
    original = copy.deepcopy(row)
    review_errors = []
    completion_errors = []

    _validate_position_audit_evidence(row, review_errors, require_fresh=require_fresh, require_complete=False)
    _validate_position_audit_evidence(row, completion_errors, require_fresh=require_fresh, require_complete=True)

    assert review_errors == []
    assert any(f"{flag} must be true for completion evidence" in error for error in completion_errors)
    assert row == original


@pytest.mark.parametrize("completed", [False, True], ids=["live-review", "completed"])
@pytest.mark.parametrize("wrappers", POSITION_AUDIT_WRAPPERS)
@pytest.mark.parametrize("flag", ["complete", "governance_complete"])
def test_completion_audit_checks_nested_explicit_incompleteness(completed, wrappers, flag):
    payload = fresh_account_audit_payload(completed=completed)
    row = next(row for row in payload["strategy_audit_coverage"]["audits"] if row["tool"] == "avanza_position_strategy_audit")
    row.update({"complete": True, "governance_complete": True})
    evidence = row
    for key in wrappers:
        evidence[key] = {}
        evidence = evidence[key]
    evidence[flag] = False
    original = copy.deepcopy(payload)

    errors = validate(payload)

    if completed:
        assert any(f"{flag} must be true for completion evidence" in error for error in errors)
    else:
        assert errors == []
    assert payload == original


@pytest.mark.parametrize("flag", ["ok", "isError", "available", "complete", "governance_complete"])
@pytest.mark.parametrize("value", [None, 0, 1, "true", "false", [], {}])
@pytest.mark.parametrize("require_fresh", [False, True])
def test_position_audit_failure_and_completion_flags_require_boolean_types(flag, value, require_fresh):
    row = {"tenant_session_id": "example-tenant", "result": {"payload": {flag: value}}}
    errors = []

    _validate_position_audit_evidence(row, errors, require_fresh=require_fresh, require_complete=require_fresh)

    assert any(f"{flag} must be a boolean" in error for error in errors)


@pytest.mark.parametrize("wrappers", POSITION_AUDIT_WRAPPERS)
@pytest.mark.parametrize("failure", [
    {"ok": False, "error": "Historical unavailable call"},
    {"isError": True, "errors": ["Historical provider failure"]},
    {"sources": {"portfolio": {"available": False, "from_cache": False}}},
])
def test_position_audit_preserves_nonfresh_incomplete_failure_artifacts(wrappers, failure):
    payload = complete_payload()
    assert validate(payload) == []
    row = next(row for row in payload["strategy_audit_coverage"]["audits"] if row["tool"] == "avanza_position_strategy_audit")
    evidence = row
    for key in wrappers:
        evidence[key] = {}
        evidence = evidence[key]
    evidence.update({"complete": False, "governance_complete": False, **failure})
    original = copy.deepcopy(payload)

    assert validate(payload) == []
    assert payload == original


@pytest.mark.parametrize("wrappers", POSITION_AUDIT_WRAPPERS)
def test_position_audit_accepts_explicit_success_and_empty_errors(wrappers):
    payload = completed_contract_payload()
    row = next(row for row in payload["strategy_audit_coverage"]["audits"] if row["tool"] == "avanza_position_strategy_audit")
    evidence = row
    for key in wrappers:
        evidence[key] = {}
        evidence = evidence[key]
    evidence.update({
        "ok": True, "isError": False, "error": None, "errors": [],
        "complete": True, "governance_complete": True,
        "sources": {"portfolio": {"available": True, "from_cache": False, "errors": {}}},
    })
    original = copy.deepcopy(payload)

    assert validate(payload) == []
    assert payload == original


def test_completion_audit_accepts_row_derived_strategy_counts():
    payload = completed_contract_payload()
    strategy = payload["strategy_coverage"]
    strategy.update({
        "unique_instruments": 66,
        "account_position_rows": 108,
        "exact_account_scope_rows": 108,
        "top_level_stop_recovery_rows": 66,
        "top_level_review_schedule_rows": 66,
        "account_semantic_rows": 108,
        "account_semantic_stop_recovery_rows": 108,
    })
    strategy["dynamic_identity_contract"].update({
        "instrument_count": 66,
        "account_position_count": 108,
    })
    factor = payload["portfolio_control_coverage"]["factor"]
    factor.update({
        "instrument_rows": 66,
        "unique_instruments": 66,
        "account_position_rows": 108,
        "exact_account_scope_rows": 108,
    })
    payload["transaction_coverage"]["historical_account_position_rows"] = 108

    assert validate(payload) == []


def test_schema1_full_history_link_is_optional_under_clean_schema2():
    payload = completed_contract_payload()
    del payload["full_history_governance"]
    del payload["current_live_reconciliation"]["full_history_governance"]
    r3 = next(row for row in payload["requirements"] if row["id"] == "R3")
    r3["evidence"] = r3["evidence"].replace(
        "inner remediation rows", "rows"
    )

    assert validate(payload) == []


def test_schema1_mirror_count_drift_is_diagnostic_under_clean_schema2():
    payload = completed_contract_payload()
    payload["full_history_governance"]["dynamic_mirror"][
        "mirrored_immutable_sale_lot_count"
    ] = 3
    payload["current_live_reconciliation"]["full_history_governance"] = copy.deepcopy(
        payload["full_history_governance"]
    )

    assert validate(payload) == []


def test_schema1_truncated_boundary_is_diagnostic_under_clean_schema2():
    payload = completed_contract_payload()
    payload["full_history_governance"]["raw_boundary"]["truncation_risk"] = True
    payload["current_live_reconciliation"]["full_history_governance"] = copy.deepcopy(
        payload["full_history_governance"]
    )

    assert validate(payload) == []


def test_schema1_validation_failure_is_diagnostic_under_clean_schema2():
    payload = completed_contract_payload()
    payload["full_history_governance"]["validation"] = {
        "status": "FAILED",
        "error_count": 1,
        "errors": ["source parity mismatch"],
    }
    payload["current_live_reconciliation"]["full_history_governance"] = copy.deepcopy(
        payload["full_history_governance"]
    )

    assert validate(payload) == []


def test_schema1_repair_rows_are_diagnostic_under_clean_schema2():
    payload = completed_contract_payload()
    payload["full_history_governance"]["dynamic_mirror"]["repair_required_row_count"] = 1
    payload["current_live_reconciliation"]["full_history_governance"] = copy.deepcopy(
        payload["full_history_governance"]
    )

    assert validate(payload) == []


def test_incomplete_audit_accepts_valid_full_history_with_open_repairs():
    payload = complete_payload()
    _apply_schema7_r19_parity(payload)
    payload["full_history_governance"] = full_history_governance_link(
        repair_required=1
    )
    payload["current_live_reconciliation"]["full_history_governance"] = copy.deepcopy(
        payload["full_history_governance"]
    )
    sync_completed_r19_checkpoint(payload)

    assert validate(payload) == []


def test_incomplete_audit_rejects_present_invalid_full_history_link():
    payload = complete_payload()
    _apply_schema7_r19_parity(payload)
    payload["full_history_governance"] = full_history_governance_link(
        repair_required=1
    )
    payload["full_history_governance"]["canonical"]["payload_sha256"] = "not-a-hash"
    payload["current_live_reconciliation"]["full_history_governance"] = copy.deepcopy(
        payload["full_history_governance"]
    )
    sync_completed_r19_checkpoint(payload)

    errors = validate(payload)

    assert "full-history canonical payload digest is invalid" in errors


def test_completion_audit_rejects_expired_small_hold_revalidation():
    payload = completed_contract_payload()
    statuses = payload["current_buyback_coverage"]["summary"][
        "small_hold_revalidation_status_counts"
    ]
    statuses["CURRENT"] = 56
    statuses["EXPIRED"] = 1

    errors = validate(payload)

    assert "completed goal retains stale or invalid small-hold revalidation rows" in errors


def test_completion_audit_accepts_valid_time_bounded_no_reentry_decision():
    payload = completed_contract_payload()
    add_valid_no_reentry_sold_marker_decision(payload)

    assert validate(payload) == []


def test_completion_audit_rejects_expired_no_reentry_decision():
    payload = completed_contract_payload()
    add_valid_no_reentry_sold_marker_decision(
        payload,
        decision=no_reentry_decision(expires_at="2026-08-19T00:19:00+02:00"),
    )

    errors = validate(payload)

    assert "current sold-marker no-reentry evidence is missing, expired, or contradicted" in errors
    assert "completed goal retains sold-marker governance gaps" in errors


def test_completion_audit_rejects_newer_no_reentry_contradiction():
    payload = completed_contract_payload()
    add_valid_no_reentry_sold_marker_decision(
        payload,
        decision=no_reentry_decision(contradiction_status="NEWER_EVIDENCE_CONTRADICTS"),
    )

    errors = validate(payload)

    assert "current sold-marker no-reentry evidence is missing, expired, or contradicted" in errors


def test_completion_audit_rejects_exit_no_reentry_with_active_recovery():
    payload = completed_contract_payload()
    recovery, reconciliation = add_valid_no_reentry_sold_marker_decision(payload)
    recovery["sale_attributed_active_buy_quantity"] = 3
    reconciliation["sale_attributed_active_buy_quantity"] = 3
    reconciliation["dynamic_active_buy_volume"] = 3

    errors = validate(payload)

    assert "current sold-marker exit/no-reentry classification conflicts with active recovery inventory" in errors


def test_completion_audit_accepts_open_fully_governed_dormant_ladder():
    payload = completed_contract_payload()
    add_governed_dormant_sold_marker_ladder(payload)

    assert validate(payload) == []


def test_enrichment_does_not_block_a_fully_governed_dormant_ladder():
    payload = completed_contract_payload()
    add_governed_dormant_sold_marker_ladder(payload)

    enriched = enrich(payload, {})

    assert all(row.get("id") != "B11" for row in enriched["completion_blockers"])
    assert all(row.get("id") != "B9" for row in enriched["completion_blockers"])


def test_enrichment_replaces_stale_global_percentage_not_set_blocker():
    payload = complete_payload()
    payload["completion_blockers"].append({
        "id": "B9",
        "type": "BUYBACK_EVIDENCE_GAPS",
        "item": "Sixty-one dynamic rows remain PERCENTAGE_NOT_SET",
        "condition_to_close": "Replace stale semantics.",
    })

    enriched = enrich(payload, {})
    b9 = [row for row in enriched["completion_blockers"] if row.get("id") == "B9"]

    assert len(b9) == 1
    assert "Sixty-one" not in b9[0]["item"]
    assert "valid dated terminal no-reentry and named-exception rows are excluded" in b9[0]["item"]


def test_enrichment_blocks_expired_no_reentry_in_b9_and_b11():
    payload = completed_contract_payload()
    add_valid_no_reentry_sold_marker_decision(
        payload,
        decision=no_reentry_decision(expires_at="2026-08-19T00:19:00+02:00"),
    )

    enriched = enrich(payload, {})
    blockers = {row.get("id"): row for row in enriched["completion_blockers"]}

    assert "B9" in blockers
    assert "no-reentry closure(s) lack current exact-sale evidence" in blockers["B9"]["item"]
    assert "B11" in blockers
    assert "invalid or expired no-reentry closure(s)" in blockers["B11"]["item"]


def test_completion_audit_rejects_completed_contract_with_unresolved_audit():
    payload = completed_contract_payload()
    payload["strategy_audit_coverage"]["audits"][0]["current_run_status"] = "NOT_RUN_SESSION_UNAVAILABLE"

    errors = validate(payload)

    assert "every exact position and stop audit must be recorded with zero relevant drift or error" in errors


def test_completion_audit_rejects_completed_contract_with_stale_cross_artifact_counts():
    payload = completed_contract_payload()
    payload["portfolio_control_coverage"]["artifact_reconciliation"]["status"] = "BLOCKED_STALE_ARTIFACT_CONTRADICTION"

    errors = validate(payload)

    assert "cross-artifact reconciliation must be current and reconciled" in errors


def test_completion_audit_rejects_missing_blocker_and_proof():
    payload = complete_payload()
    payload["completion_blockers"] = []
    payload["requirements"][0]["remaining_proof"] = ""

    errors = validate(payload)

    assert "completion blockers must remain explicit" in errors
    assert "remaining proof missing for R1" in errors


def test_completion_audit_rejects_stop_or_order_error_in_drift_summary():
    payload = complete_payload()
    payload["strategy_coverage"]["current_drift_or_error_rows"] = "3 holding-drift rows; 1 stop/order error row"

    errors = validate(payload)

    assert "strategy drift summary must report zero stop/order error rows" in errors


def test_completion_audit_rejects_missing_buyback_coverage():
    payload = complete_payload()
    payload["portfolio_control_coverage"].pop("buyback")

    errors = validate(payload)

    assert "buyback coverage link is missing" in errors


def test_completion_audit_rejects_missing_current_dynamic_buyback_coverage():
    payload = complete_payload()
    payload.pop("current_buyback_coverage")

    errors = validate(payload)

    assert "current dynamic buyback coverage link is missing" in errors


def test_completion_audit_rejects_missing_complete_path_sold_marker_link():
    payload = complete_payload()
    payload.pop("current_sold_marker_recovery")

    errors = validate(payload)

    assert "current sold-marker recovery link is missing" in errors


def test_completion_audit_rejects_open_sold_marker_work_without_b11():
    payload = complete_payload()
    payload["completion_blockers"] = [
        blocker for blocker in payload["completion_blockers"] if blocker["id"] != "B11"
    ]

    errors = validate(payload)

    assert "complete-path sold-marker blocker B11 must remain explicit" in errors


def test_completion_audit_rejects_rebound_snapshot_that_hides_repair_identity():
    payload = complete_payload()
    row = payload["current_sold_marker_recovery"]["dynamic_reconciliation"]["rows"][0]
    row.update({
        "dynamic_buyback_coverage_state": "LEDGER_ONLY",
        "dynamic_low_exposure_decision": "INTENTIONAL_MARKER_OR_CORE_HOLD",
        "dynamic_protection_classification": "MARKER_EXCEPTION",
    })

    errors = validate(payload)

    assert any("missed path is not retained as REPAIR_REQUIRED" in error for error in errors)


def test_completion_audit_keeps_sold_cycle_repair_independent_from_current_exposure_intent():
    payload = complete_payload()
    row = payload["current_sold_marker_recovery"]["dynamic_reconciliation"]["rows"][0]
    row.update({
        "dynamic_buyback_coverage_state": "REPAIR_REQUIRED",
        "dynamic_low_exposure_decision": "INTENTIONAL_MARKER_OR_CORE_HOLD",
        "dynamic_protection_classification": "CORE_HOLD_EXCEPTION",
    })

    errors = validate(payload)

    assert not any("missed path is not retained as REPAIR_REQUIRED" in error for error in errors)


def test_completion_audit_rejects_clean_claim_with_partial_uncovered_remainder():
    payload = completed_contract_payload()
    recovery, reconciliation = add_governed_dormant_sold_marker_ladder(payload)
    recovery.update({
        "sold_quantity": 7,
        "sale_attributed_active_buy_quantity": 3,
        "remaining_open_quantity": 4,
        "state": "PARTIAL_SOLD_SLICE_RECOVERY_ACTIVE_DEEP_STAGE",
    })
    recovery.pop("recorded_stage_percentages_below_marker")
    recovery.pop("recorded_stage_quantities")
    reconciliation.update({
        "recovery_state": "PARTIAL_SOLD_SLICE_RECOVERY_ACTIVE_DEEP_STAGE",
        "remaining_open_quantity": 4,
        "sale_attributed_active_buy_quantity": 3,
        "recovery_recorded_stage_percentages_below_marker": None,
        "recovery_recorded_stage_quantities": None,
        "dynamic_buyback_coverage_state": "LEDGER_ONLY",
        "dynamic_low_exposure_decision": "INTENTIONAL_MARKER_OR_CORE_HOLD",
        "dynamic_active_buy_volume": 3,
        "dynamic_target_rebuild_quantity": 7,
        "dynamic_stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
        "dynamic_stage_quantities": None,
    })
    payload["current_sold_marker_recovery"]["summary"].update({
        "partial_sale_attributed_active_rows": 1,
        "remaining_open_quantity_across_material_rows": 4,
    })

    errors = validate(payload)

    assert "completed goal retains sold-marker governance gaps" in errors


def test_completion_audit_rejects_underquantified_dormant_ladder():
    payload = completed_contract_payload()
    _, reconciliation = add_governed_dormant_sold_marker_ladder(payload)
    reconciliation["dynamic_stage_quantities"] = [79, 78]

    errors = validate(payload)

    assert "completed goal retains sold-marker governance gaps" in errors


def test_completion_audit_rejects_missing_forward_kpi_coverage():
    payload = complete_payload()
    payload["portfolio_control_coverage"].pop("forward_kpi")

    errors = validate(payload)

    assert "forward KPI coverage link is missing" in errors


def test_completion_audit_rejects_missing_scheduler_archive_proposal():
    payload = complete_payload()
    payload["scheduler_coverage"].pop("archive_proposal")

    errors = validate(payload)

    assert "scheduler archive proposal must remain pending explicit authority" in errors


def test_completion_audit_rejects_hidden_stale_row_contradiction():
    payload = complete_payload()
    payload["portfolio_control_coverage"]["artifact_reconciliation"]["status"] = "RECONCILED_STAMPED_COUNTS"

    errors = validate(payload)

    assert "stale active-row contradiction must remain explicitly blocked" in errors


def test_completion_audit_rejects_incomplete_per_account_audit_coverage():
    payload = complete_payload()
    payload["strategy_audit_coverage"]["audits"] = payload["strategy_audit_coverage"]["audits"][:3]

    errors = validate(payload)

    assert "per-account audit coverage must contain four exact audit calls" in errors


def test_completion_audit_rejects_incomplete_manual_exit_identity_coverage():
    payload = complete_payload()
    payload["transaction_coverage"]["manual_exit_rows"].pop()

    errors = validate(payload)

    assert "central audit manual-exit identities or quantities are incomplete" in errors


def test_completion_enrichment_is_idempotent_for_transaction_and_scheduler_blockers():
    payload = complete_payload()
    transaction = {
        "artifact": "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT",
        "status": "HISTORICAL_SUMMARY_RECONCILED_RECENT_LIVE_READBACK_REQUIRED",
        "validation": {
            "historical_account_position_rows": 107,
            "recent_manual_exit_rows": 2,
            "same_day_buy_fill_attribution": "REQUIRES_NEW_SCOPED_LIVE_REFRESH",
            "requires_new_scoped_live_refresh_before_action": True,
        },
    }
    scheduler = {
        "artifact": "PORTFOLIO_SCHEDULER_COVERAGE_AUDIT",
        "status": "VALIDATED_CONTRACT_WITH_ARCHIVE_GAP",
        "validation": {"active_section_rows": 9, "canonical_approval_c_rows": 4, "terminal_rows_in_active_section": 5},
        "freshness": {"requires_new_scoped_live_refresh_before_action": True},
    }

    catalyst = {
        "artifact": "PORTFOLIO_CATALYST_COVERAGE_AUDIT",
        "status": "VALIDATED_FAIL_CLOSED",
        "validation": {
            "verified_upcoming_rows": 21,
            "unverified_upcoming_rows": 0,
            "stale_unverified_rows": 0,
            "publication_state_current": True,
            "event_refresh_rows": 4,
        },
        "freshness": {"requires_new_scoped_live_refresh_before_action": True},
    }
    buyback = {
        "artifact": "PORTFOLIO_BUYBACK_DAILY_COVERAGE",
        "freshness": {"status": "STAMPED_REVIEW_SNAPSHOT", "live_refresh_verified": False, "requires_new_scoped_live_refresh_before_action": True},
        "candidate_universe": {"count": 6, "account_rows": {"primary_100001": 2, "secondary_200002": 4}, "one_share_rows": 3, "low_sek_rows": 5, "without_active_buy_rows": 2},
        "coverage_states": {"LADDER_DORMANT": 2, "LEDGER_ONLY": 1, "LADDER_GAP": 0, "REPAIR_REQUIRED": 2, "NAMED_EXCEPTION": 1},
    }
    once = enrich(payload, transaction, scheduler, catalyst, buyback=buyback, generated_at="2026-08-06T12:00:00+02:00")
    twice = enrich(once, transaction, scheduler, catalyst, buyback=buyback, generated_at="2026-08-06T12:00:00+02:00")
    ids = [row["id"] for row in twice["completion_blockers"]]

    assert ids.count("B4") == 1
    assert ids.count("B5") == 1
    assert ids.count("B11") == 1
    r1 = next(row for row in twice["requirements"] if row["id"] == "R1")
    r5 = next(row for row in twice["requirements"] if row["id"] == "R5")
    assert r1["evidence"].count("Historical summary transaction coverage") == 1
    assert r1["remaining_proof"].count("Complete raw-source recovery") == 1
    assert r5["evidence"].count("The scheduler contract is validated separately") == 1
    assert r5["evidence"].count("Catalyst coverage separately") == 1
    assert r5["remaining_proof"].count("Resolve the active/archive ledger gap") == 1
    assert r5["remaining_proof"].count("Complete actual publication/call") == 1
    assert twice["current_control_state"]["live_state_current"] is False
    assert twice["current_control_state"]["live_refresh_required_before_action"] is True
    assert twice["current_control_state"]["live_checkpoint_status"] == "STAMPED_SNAPSHOT_REQUIRES_NEW_SCOPED_REFRESH"


def test_current_catalyst_and_scheduler_migration_remove_stale_prose():
    payload = complete_payload()
    r5 = next(row for row in payload["requirements"] if row["id"] == "R5")
    # This exact legacy migration string is a compatibility input, not a position.
    r5["evidence"] = (
        "The legacy catalyst-coverage snapshot still contains a stale SoundHound WAITING_OFFICIAL_DATE row even though "
        "the official August 5 release is now verified elsewhere, so R5 remains fail-closed pending a regenerated current catalyst audit. "
        "The scheduler contract is validated separately; five terminal rows remain in its active section and are explicitly blocked from silent completion."
    )
    r5["remaining_proof"] = (
        "Regenerate current catalyst coverage so verified publications supersede stale date labels, then continue issuer-first call and regular-session reversal review for every due non-terminal row; refresh quote, spread, technical, factor, capacity, and friction evidence before any proposal. "
        "Resolve the active/archive ledger gap and complete the next scoped publication/reversal scan."
    )
    scheduler = {
        "artifact": "PORTFOLIO_SCHEDULER_COVERAGE_AUDIT",
        "validation": {
            "canonical_approval_c_rows": 4,
            "terminal_rows_in_active_section": 0,
        },
        "freshness": {"requires_new_scoped_live_refresh_before_action": True},
    }
    catalyst = {
        "artifact": "PORTFOLIO_CATALYST_COVERAGE_AUDIT",
        "validation": {
            "verified_upcoming_rows": 21,
            "unverified_upcoming_rows": 0,
            "stale_unverified_rows": 0,
            "publication_state_current": True,
        },
        "freshness": {"requires_new_scoped_live_refresh_before_action": True},
    }

    enriched = enrich(payload, {}, scheduler=scheduler, catalyst=catalyst)
    r5 = next(row for row in enriched["requirements"] if row["id"] == "R5")

    assert "stale SoundHound" not in r5["evidence"]
    assert "five terminal rows" not in r5["evidence"]
    assert "Regenerate current catalyst coverage" not in r5["remaining_proof"]
    assert "Resolve the active/archive ledger gap" not in r5["remaining_proof"]
