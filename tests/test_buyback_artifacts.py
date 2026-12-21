"""Synthetic account scenarios; inline dates, quantities and prices are test data.

Public ticker/orderbook values used by legacy contracts are not account holdings.
Explicit private-artifact integration cases retain their ignored-file dependencies.
"""

import copy
import hashlib
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

import pytest

from scripts import verify_buyback_ladder_artifact as buyback_verifier
from scripts import enrich_goal_completion_transaction_gate as goal_enricher
from scripts.build_buyback_daily_coverage_json import (
    candidate_metrics,
    extract_latest_refresh_attempt,
    extract_source_as_of,
    freshness_metadata,
)
from scripts.enrich_r17_economic_classification import (
    _five_role_apply_native_source_transitions,
    _five_role_refresh_current_summary,
    _pin_five_role_source_bindings,
    apply_terminal_decisions_to_dynamic_rows,
    apply_terminal_decisions_to_remediation,
    enrich_payload,
    enrich_remediation_payload,
    filter_path_evidence_to_open_remediation,
    normalize_five_role_governance_graph,
    publish_five_role_governance_release,
    read_pinned_five_role_governance_release,
)
from scripts.verify_buyback_ladder_artifact import (
    DYNAMIC_LIVE_GLOB,
    SOLD_MARKER_REMEDIATION_GLOB,
    PLAN_PATH,
    TABLE_PATH,
    _canonical_json_sha256,
    describe_dynamic_broker_sell_protection,
    latest_dynamic_coverage_path,
    latest_sold_marker_remediation_path,
    governed_dormant_ladder_count,
    sold_marker_dynamic_reconciliation_rows,
    sold_marker_governance_gap_rows,
    validate_candidate_rows,
    validate_dynamic_against_sold_marker_recovery,
    validate_dynamic_live_coverage,
    validate_full_dynamic_governance_mirror,
    validate_full_history_canonical,
    validate_five_role_cas_readback,
    validate_five_role_governance_publication,
    _validate_normalized_graph_source_parity,
    validate_r17_open_path_evidence,
    validate_r17_path_links,
    validate_sold_marker_remediation,
    validate_sold_marker_remediation_against_worklist,
    validate_sold_marker_universe_against_full_path,
    validate_staged_row,
    validate_live_refresh,
)


ROOT = Path(__file__).resolve().parents[1]
REPAIR_REFRESH_PATH = ROOT / "output" / "PORTFOLIO_BUYBACK_REPAIR_REFRESH_20260806.json"


def no_reentry_decision():
    return {
        "decision_id": "secondary-200002-9005-2026-07-13-no-reentry",
        "tenant_session_id": "secondary",
        "account_id": "200002",
        "orderbook_id": "9005",
        "sale_date": "2026-07-13",
        "sale_lot_id": "secondary-200002-9005-2026-07-13-lot-1",
        "sale_transaction_id": "raw-sell-secondary-200002-9005-2026-07-13-1",
        "sale_timestamp": "2026-07-13T00:00:00+02:00",
        "original_sold_quantity": 16,
        "recovered_before_decision_quantity": 0,
        "sold_quantity": 16,
        "closed_quantity": 16,
        "decision_at": "2026-08-18T18:00:00+02:00",
        "last_revalidated_at": "2026-08-19T00:08:00+02:00",
        "expires_at": "2026-08-26T00:08:00+02:00",
        "decision_basis": "Current risk-off evidence rejects rebuilding this exact sold slice.",
        "thesis_evidence": "The current crypto-risk thesis remains intentionally risk-off.",
        "event_evidence": "No newer issuer or regulatory event reverses the risk-off decision.",
        "technical_evidence": "Regular-session structure has not passed the required reclaim gate.",
        "path_evidence": "The full authenticated post-sale path and maximum drawdown were reviewed.",
        "newer_evidence_reviewed": True,
        "contradiction_status": "NONE",
    }


def dynamic_buyback_payload():
    rows = [
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "account_label": "Account A",
            "instrument": "Example Alpha",
            "orderbook_id": "1001",
            "live_holding": 1,
            "live_market_value_sek": 1000.0,
            "market_value_band": "BELOW_20000_SEK",
            "selection_reasons": ["ONE_SHARE", "BELOW_20000_SEK", "RECENT_SAME_ACCOUNT_SALE"],
            "active_buy_volume": 1,
            "active_sell_volume": 0,
            "current_protection_classification": "MARKER_EXCEPTION",
            "low_exposure_decision": "BUILD_REVIEW",
            "buyback_coverage_state": "LADDER_ACTIVE",
            "target_rebuild_quantity": 3,
            "stages_percent_below_sold_marker": [8.4, 14.7],
            "stage_quantities": [2, 1],
            "latest_recent_sale_date": "2026-08-18",
            "coverage_reason": "Example Alpha is individually calibrated from its account sale marker and current range.",
            "exact_next_gate": "No additional BUY; review only after the residual fills or thesis changes.",
            "pending_cleanup_id": None,
        },
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "account_label": "Account A",
            "instrument": "Example Beta",
            "orderbook_id": "1002",
            "live_holding": 2,
            "live_market_value_sek": 19999.0,
            "market_value_band": "BELOW_20000_SEK",
            "selection_reasons": ["BELOW_20000_SEK"],
            "active_buy_volume": 0,
            "active_sell_volume": 0,
            "current_protection_classification": "CORE_HOLD_EXCEPTION",
            "low_exposure_decision": "INTENTIONAL_MARKER_OR_CORE_HOLD",
            "buyback_coverage_state": "LEDGER_ONLY",
            "target_rebuild_quantity": None,
            "stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
            "stage_quantities": None,
            "latest_recent_sale_date": None,
            "coverage_reason": "No supported ladder exists under current instrument evidence.",
            "exact_next_gate": "Require a confirmed higher low, reclaim, intact thesis, capacity, and friction clearance.",
            "pending_cleanup_id": None,
        },
        {
            "tenant_session_id": "secondary",
            "account_id": "200002",
            "account_label": "Account B",
            "instrument": "Example Gamma",
            "orderbook_id": "1003",
            "live_holding": 0,
            "live_market_value_sek": 0.0,
            "market_value_band": "ZERO_POSITION",
            "selection_reasons": ["RECENT_SAME_ACCOUNT_SALE", "FULL_EXIT"],
            "active_buy_volume": 0,
            "active_sell_volume": 0,
            "current_protection_classification": "FULL_EXIT_REVIEW",
            "low_exposure_decision": "EXIT_OR_NO_REENTRY_REVIEW",
            "buyback_coverage_state": "LADDER_GAP",
            "target_rebuild_quantity": 4,
            "stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
            "stage_quantities": None,
            "latest_recent_sale_date": "2026-08-18",
            "coverage_reason": "Example Gamma's full exit has no supported re-entry structure yet.",
            "exact_next_gate": "Require post-event support, a regular-session reclaim, and all risk and friction gates.",
            "pending_cleanup_id": None,
        },
    ]
    return {
        "artifact": "PORTFOLIO_BUYBACK_LIVE_COVERAGE",
        "schema_version": 3,
        "generated_at": "2026-08-19T00:10:00+02:00",
        "live_state_as_of": "2026-08-19T00:10:00+02:00",
        "authority": "REVIEW_ONLY",
        "broker_mutation_authorized": False,
        "universe_contract": (
            "Dynamic union from current holdings and account sales. "
            "No fixed historical candidate count is trusted."
        ),
        "user_facing_output_contract": {
            "percentage_only": True,
            "raw_prices_prohibited": True,
            "raw_triggers_prohibited": True,
            "monetary_order_values_prohibited": True,
            "unsupported_stages": "PERCENTAGE_NOT_SET",
        },
        "scope": [
            {"tenant_session_id": "primary", "account_id": "100001", "label": "Account A"},
            {"tenant_session_id": "secondary", "account_id": "200002", "label": "Account B"},
        ],
        "live_governance": {
            "sessions_verified": True,
            "primary_position_rows": 2,
            "secondary_position_rows": 1,
            "primary_unresolved_position_drift": 0,
            "secondary_unresolved_position_drift": 0,
            "authorization_off": {"primary": True, "secondary": True},
            "runtime_version": "0.2.36",
            "contract_revision": "test",
        },
        "summary": {
            "exact_account_rows": 3,
            "primary_rows": 2,
            "secondary_rows": 1,
            "current_one_share_rows": 1,
            "below_20000_sek_rows": 2,
            "at_or_above_20000_sek_rows": 0,
            "full_exit_rows": 1,
            "buyback_coverage_state_counts": {
                "LADDER_ACTIVE": 1,
                "LEDGER_ONLY": 1,
                "LADDER_GAP": 1,
            },
            "low_exposure_decision_counts": {
                "BUILD_REVIEW": 1,
                "INTENTIONAL_MARKER_OR_CORE_HOLD": 1,
                "EXIT_OR_NO_REENTRY_REVIEW": 1,
            },
            "percentage_ladders_with_supported_stages": 1,
            "percentage_not_set_rows": 2,
            "pending_r6a_cleanup_rows": 0,
        },
        "rows": rows,
    }


_SYNTHETIC_ACCOUNT_IDS = {"primary": "1000001", "secondary": "1000002"}


def synthetic_account_dynamic_buyback_payload(monkeypatch):
    monkeypatch.setattr(
        buyback_verifier,
        "EXPECTED_DYNAMIC_SCOPES",
        {(tenant, account_id) for tenant, account_id in _SYNTHETIC_ACCOUNT_IDS.items()},
    )
    payload = dynamic_buyback_payload()
    for row in (*payload["rows"], *payload["scope"]):
        row["account_id"] = _SYNTHETIC_ACCOUNT_IDS[row["tenant_session_id"]]
    return payload


def r17_path_row(
    *,
    tenant_session_id,
    account_id,
    orderbook_id,
    instrument,
    quantity,
    crossed,
    named=False,
):
    maximum = 12.5 if crossed else 5.0
    transaction_id = f"sale-{tenant_session_id}-{account_id}-{orderbook_id}"
    return {
        "tenant_session_id": tenant_session_id,
        "account_id": account_id,
        "orderbook_id": orderbook_id,
        "instrument": instrument,
        "remaining_open_quantity": quantity,
        "remaining_open_lot_count": 1,
        "chart_from": "2026-01-01",
        "chart_to": "2026-08-26",
        "chart_point_count": 100,
        "current_close": 100.0,
        "weighted_open_sale_marker": 105.0,
        "current_drop_below_weighted_marker_percent": 4.7619,
        "maximum_open_lot_drop_percent": maximum,
        "open_lots_crossing_8pct_alarm": 1 if crossed else 0,
        "crossed_8pct_review_alarm": crossed,
        "active_buy_quantity": 0,
        "sale_attributed_active_buy_quantity": 0,
        "technical": "Neutral",
        "rsi": 50.0,
        "atr20_percent_of_current_close": 4.0,
        "named_exception": named,
        "path_state": (
            "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"
            if crossed and named
            else "MISSED_PATH_REPAIR_REQUIRED"
            if crossed
            else "LADDER_GAP_PERCENTAGE_NOT_SET"
        ),
        "exact_lots": [
            {
                "sale_lot_id": transaction_id,
                "sale_transaction_id": transaction_id,
                "sale_date": "2026-08-01",
                "remaining_open_quantity": quantity,
                "maximum_drop_below_marker_percent": maximum,
                "crossed_8pct_review_alarm": crossed,
            }
        ],
    }


def r17_path_payload(rows):
    return {
        "artifact": "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE",
        "schema_version": 1,
        "generated_at": "2026-08-26T17:54:00+02:00",
        "authority": "ANALYSIS_ONLY",
        "broker_mutation": False,
        "scope": [
            {"tenant_session_id": "primary", "account_id": "100001"},
            {"tenant_session_id": "secondary", "account_id": "200002"},
        ],
        "summary": {
            "exact_account_rows": len(rows),
            "unique_orderbooks": len({row["orderbook_id"] for row in rows}),
            "exact_open_sale_lots": sum(row["remaining_open_lot_count"] for row in rows),
            "remaining_open_quantity": sum(row["remaining_open_quantity"] for row in rows),
            "rows_crossing_8pct_review_alarm": sum(row["crossed_8pct_review_alarm"] for row in rows),
            "lots_crossing_8pct_review_alarm": sum(row["open_lots_crossing_8pct_alarm"] for row in rows),
            "named_exception_rows_with_crossing": sum(
                row["crossed_8pct_review_alarm"] and row["named_exception"] for row in rows
            ),
            "path_or_marker_errors": 0,
        },
        "rows": rows,
    }


def schema5_inputs(*, named_crossing=False):
    payload = dynamic_buyback_payload()
    alpha = payload["rows"][0]
    alpha.update({
        "active_buy_volume": 0,
        "buyback_coverage_state": "LADDER_GAP",
        "low_exposure_decision": "REPAIR_REQUIRED",
        "target_rebuild_quantity": 3,
        "stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
        "stage_quantities": None,
    })
    gamma = payload["rows"][2]
    if named_crossing:
        gamma["current_protection_classification"] = "NAMED_EXCEPTION"
        gamma["low_exposure_decision"] = "NAMED_EXCEPTION"
    payload["summary"].update({
        "buyback_coverage_state_counts": {"LADDER_GAP": 2, "LEDGER_ONLY": 1},
        "low_exposure_decision_counts": {
            "REPAIR_REQUIRED": 1,
            "INTENTIONAL_MARKER_OR_CORE_HOLD": 1,
            "NAMED_EXCEPTION" if named_crossing else "EXIT_OR_NO_REENTRY_REVIEW": 1,
        },
        "percentage_ladders_with_supported_stages": 0,
        "percentage_not_set_rows": 3,
    })
    registry = {
        "updated_at": "2026-08-26T17:20:00+02:00",
        "accounts": {
            "100001": {
                "positions": {
                    "1002": {
                        "instrument": "Example Beta",
                        "strategy_class": "CORE_COMPOUNDER",
                        "thesis": (
                            "The current quality-core exposure remains economically intentional "
                            "while its operating thesis is intact."
                        ),
                        "audit_status": "VALID_CURRENT_PLAN",
                        "bucket": "CORE_HOLD",
                        "stance": (
                            "Retain the current quality core because exiting would discard intact "
                            "long-term participation without a thesis break."
                        ),
                        "protection_classification": "CORE_HOLD_EXCEPTION",
                        "protection_reason": (
                            "The reviewed core intentionally has no active SELL while its quality "
                            "thesis and long-term participation remain intact."
                        ),
                        "next_gate": (
                            "Revalidate at earnings or sooner after a thesis-changing event, and "
                            "rebuild only after risk, capacity, and friction gates pass."
                        ),
                        "updated_at": "2026-08-26T17:20:00+02:00",
                    }
                }
            }
        },
    }
    path_rows = [
        r17_path_row(
            tenant_session_id="primary",
            account_id="100001",
            orderbook_id="1001",
            instrument="Example Alpha",
            quantity=3,
            crossed=True,
        ),
        r17_path_row(
            tenant_session_id="secondary",
            account_id="200002",
            orderbook_id="1003",
            instrument="Example Gamma",
            quantity=4,
            crossed=named_crossing,
            named=named_crossing,
        ),
    ]
    return payload, registry, r17_path_payload(path_rows)


def sold_marker_reconciled_payloads():
    dynamic = dynamic_buyback_payload()
    dynamic["generated_at"] = "2026-08-19T00:20:00+02:00"
    dynamic["live_state_as_of"] = "2026-08-19T00:20:00+02:00"
    template = dynamic["rows"][1]
    rows = []

    def add_row(**updates):
        row = copy.deepcopy(template)
        row.update(updates)
        rows.append(row)

    add_row(
        tenant_session_id="primary",
        account_id="100001",
        account_label="Account A",
        instrument="Synthetic Semiconductor Co",
        orderbook_id="9001",
        selection_reasons=["ONE_SHARE", "BELOW_20000_SEK", "SOLD_SLICE"],
        current_protection_classification="REPAIR_REQUIRED",
        low_exposure_decision="REPAIR_REQUIRED",
        buyback_coverage_state="REPAIR_REQUIRED",
        target_rebuild_quantity=11,
        coverage_reason="Complete post-sale path crossed two review bands without service; rebound does not erase the repair.",
        exact_next_gate="Wait for the event and a fresh regular-session higher low/reclaim; do not chase.",
    )
    add_row(
        tenant_session_id="secondary",
        account_id="200002",
        account_label="Account B",
        instrument="Synthetic Network Co",
        orderbook_id="9002",
        selection_reasons=["ONE_SHARE", "BELOW_20000_SEK", "RECENT_SAME_ACCOUNT_SALE"],
        current_protection_classification="REPAIR_REQUIRED",
        low_exposure_decision="REPAIR_REQUIRED",
        buyback_coverage_state="REPAIR_REQUIRED",
        target_rebuild_quantity=98,
        stages_percent_below_sold_marker=[11.1, 19.3, 25.4],
        stage_quantities=[33, 33, 32],
        latest_recent_sale_date="2026-08-10",
        coverage_reason="Stage 1 crossed without service; the later reclaim remains REPAIR_REQUIRED.",
        exact_next_gate="Confirm reclaim persistence and pass every risk, capacity, churn, spread, and friction gate.",
    )
    add_row(
        tenant_session_id="primary",
        account_id="100001",
        account_label="Account A",
        instrument="Synthetic Voice Co",
        orderbook_id="9003",
        selection_reasons=["BELOW_20000_SEK", "SOLD_SLICE"],
        current_protection_classification="CORE_HOLD_EXCEPTION",
        low_exposure_decision="INTENTIONAL_MARKER_OR_CORE_HOLD",
        buyback_coverage_state="LADDER_GAP",
        target_rebuild_quantity=158,
        coverage_reason="Material complete-path gap remains PERCENTAGE_NOT_SET pending stock-specific evidence.",
        exact_next_gate="Set stages only after support, catalyst, risk, capacity, churn, spread, and friction pass.",
    )
    add_row(
        tenant_session_id="primary",
        account_id="100001",
        account_label="Account A",
        instrument="Synthetic Processor Co",
        orderbook_id="9004",
        selection_reasons=["ONE_SHARE", "BELOW_20000_SEK", "SOLD_SLICE"],
        active_buy_volume=3,
        current_protection_classification="MARKER_EXCEPTION",
        low_exposure_decision="INTENTIONAL_MARKER_OR_CORE_HOLD",
        buyback_coverage_state="LEDGER_ONLY",
        target_rebuild_quantity=4,
        coverage_reason="Sale-attributed active BUY 3 from 2026-07-28 serves part of sold Antal 7; remaining 4 stays open.",
        exact_next_gate="Keep BUY 3 unchanged; remaining 4 requires a fresh base and full gate clearance.",
    )
    add_row(
        tenant_session_id="secondary",
        account_id="200002",
        account_label="Account B",
        instrument="Synthetic Exchange Co",
        orderbook_id="9005",
        selection_reasons=["ONE_SHARE", "BELOW_20000_SEK", "SOLD_SLICE"],
        current_protection_classification="MARKER_EXCEPTION",
        low_exposure_decision="EXIT_OR_NO_REENTRY_REVIEW",
        buyback_coverage_state="LEDGER_ONLY",
        target_rebuild_quantity=None,
        latest_recent_sale_date="2026-07-13",
        no_reentry_decision=no_reentry_decision(),
        coverage_reason="Explicit no-reentry decision preserves the marker and closes the sold quantity under the current thesis.",
        exact_next_gate="Reopen only after a new catalyst, uptrend, risk, capacity, churn, and friction pass.",
    )
    dynamic["rows"] = rows
    dynamic["summary"] = {
        "exact_account_rows": 5,
        "primary_rows": 3,
        "secondary_rows": 2,
        "current_one_share_rows": 0,
        "below_20000_sek_rows": 5,
        "at_or_above_20000_sek_rows": 0,
        "full_exit_rows": 0,
        "buyback_coverage_state_counts": dict(Counter(row["buyback_coverage_state"] for row in rows)),
        "low_exposure_decision_counts": dict(Counter(row["low_exposure_decision"] for row in rows)),
        "percentage_ladders_with_supported_stages": 1,
        "percentage_not_set_rows": 4,
        "pending_r6a_cleanup_rows": 0,
    }
    remediation_rows = [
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
        {
            "tenant_session_id": "secondary",
            "account_id": "200002",
            "instrument": "Synthetic Exchange Co",
            "orderbook_id": "9005",
            "sale_date": "2026-07-13",
            "sold_quantity": 16,
            "sale_attributed_active_buy_quantity": 0,
            "remaining_open_quantity": 0,
            "state": "EXPLICIT_NO_REENTRY_CURRENT_THESIS",
            "no_reentry_decision": no_reentry_decision(),
        },
    ]

    for recovery in remediation_rows:
        tenant = recovery["tenant_session_id"]
        account = recovery["account_id"]
        orderbook = recovery["orderbook_id"]
        sale_date = recovery["sale_date"]
        lot_id = f"{tenant}-{account}-{orderbook}-{sale_date}-lot-1"
        sale_transaction_id = f"raw-sell-{tenant}-{account}-{orderbook}-{sale_date}-1"
        active_quantity = recovery["sale_attributed_active_buy_quantity"]
        decision = recovery.get("no_reentry_decision")
        closed_quantity = decision.get("closed_quantity", 0) if isinstance(decision, dict) else 0
        filled_quantity = (
            recovery["sold_quantity"]
            - active_quantity
            - closed_quantity
            - recovery["remaining_open_quantity"]
        )
        if isinstance(decision, dict):
            decision.update({
                "sale_lot_id": lot_id,
                "sale_transaction_id": sale_transaction_id,
                "sale_timestamp": f"{sale_date}T00:00:00+02:00",
            })
        fill_allocations = []
        if filled_quantity:
            fill_allocations.append({
                "allocation_id": f"fill-{tenant}-{account}-{orderbook}-{sale_date}-1",
                "buy_transaction_id": f"raw-buy-{tenant}-{account}-{orderbook}-{sale_date}-1",
                "buy_timestamp": f"{sale_date}T12:00:00+02:00",
                "source_quantity": filled_quantity,
                "sale_lot_id": lot_id,
                "quantity": filled_quantity,
            })
        active_allocations = []
        if active_quantity:
            active_allocations.append({
                "allocation_id": f"active-{tenant}-{account}-{orderbook}-{sale_date}-1",
                "stop_loss_id": f"stop-{tenant}-{account}-{orderbook}-{sale_date}-1",
                "source_quantity": active_quantity,
                "sale_lot_id": lot_id,
                "quantity": active_quantity,
                "strategy_intent": "SOLD_SLICE_RECOVERY",
            })
        recovery.update({
            "recovery_cycle_id": f"cycle-{tenant}-{account}-{orderbook}-2026q3",
            "cycle_boundary_evidence": {
                "source": "authenticated raw broker transaction chronology",
                "cycle_start": "2026-07-01T00:00:00+02:00",
                "cycle_end": "2026-08-19T00:15:00+02:00",
                "boundary_basis": "All exact-account transactions in the requested window were returned.",
                "exact_account_scope": True,
                "truncation_risk": False,
                "all_sale_transactions_in_cycle_included": True,
            },
            "raw_sale_transaction_count": 1,
            "raw_sale_quantity_total": recovery["sold_quantity"],
            "later_filled_quantity": filled_quantity,
            "closed_no_reentry_quantity": closed_quantity,
            "pre_sale_active_buy_quantity": 0,
            "unattributed_active_buy_quantity": 0,
            "unattributed_later_buy_quantity": 0,
            "sale_lots": [{
                "sale_lot_id": lot_id,
                "sale_transaction_id": sale_transaction_id,
                "sale_timestamp": f"{sale_date}T00:00:00+02:00",
                "sold_quantity": recovery["sold_quantity"],
                "qualifying_filled_quantity": filled_quantity,
                "active_recovery_quantity": active_quantity,
                "closed_no_reentry_quantity": closed_quantity,
                "remaining_open_quantity": recovery["remaining_open_quantity"],
                "state": recovery["state"],
                **({"no_reentry_decision": decision} if isinstance(decision, dict) else {}),
            }],
            "qualifying_fill_allocations": fill_allocations,
            "active_recovery_allocations": active_allocations,
            "pre_sale_active_buy_inventory": [],
            "unattributed_active_buy_inventory": [],
            "unattributed_later_buy_inventory": [],
        })

        dynamic_row = next(
            row
            for row in dynamic["rows"]
            if row["tenant_session_id"] == tenant and row["orderbook_id"] == orderbook
        )
        dynamic_row.update({
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "sale_lot_ids": [lot_id],
            "sale_attributed_active_buy_quantity": active_quantity,
            "pre_sale_active_buy_quantity": 0,
            "unattributed_active_buy_quantity": 0,
            "unattributed_later_buy_quantity": 0,
            "latest_recent_sale_date": sale_date,
        })
        if isinstance(decision, dict):
            dynamic_row["no_reentry_decision"] = copy.deepcopy(decision)

    remediation = {
        "artifact": "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
        "schema_version": 2,
        "status": "ACTIVE_REPAIR_REQUIRED",
        "generated_at": "2026-08-19T00:10:00+02:00",
        "verified_at": "2026-08-19T00:15:00+02:00",
        "path_snapshot_at": "2026-08-19T00:05:00+02:00",
        "sources": ["output/PORTFOLIO_RAW_TRANSACTION_RECOVERY_20260820_1046.json"],
        "authority": {"broker_mutation": False, "paper_mutation": False, "trade_authority": False},
        "controls": [
            "Evaluate the complete authenticated price path after every same-account sale, not only the latest quote.",
            "A rebound never erases a crossed but unserved stage or an unsupported material-path gap.",
            "Credit an active BUY only when durable metadata identifies the exact account, sale date or sold slice, intended quantity, and recovery intent.",
            "PERCENTAGE_NOT_SET is fail-closed and never complete coverage.",
            "An 8 percent sold-marker drawdown is a mandatory review alarm, not a universal ladder stage.",
            "Do not chase a rebound to conceal a missed crossing.",
            "No-reentry decisions expire and require exact-sale revalidation against newer evidence.",
            "Every unresolved sale lot persists until exact recovery or a structured terminal decision.",
            "Pre-sale and unattributed BUY inventory remains separate from sale-attributed recovery.",
            "Duplicate or overallocated transaction and stop allocations are rejected.",
        ],
        "summary": {
            "exact_account_rows_with_prior_same_account_sales": 5,
            "modeled_recovery_cycle_rows": 5,
            "modeled_sale_lots": 5,
            "multi_sale_recovery_cycle_rows": 0,
            "unmodeled_prior_sale_identity_count": 0,
            "multi_sale_governance_complete": True,
            "repair_required_missed_path_rows": 2,
            "percentage_not_set_open_rows": 1,
            "partial_sale_attributed_active_rows": 1,
            "explicit_no_reentry_rows": 1,
            "open_material_rows": 4,
            "remaining_open_quantity_across_material_rows": 271,
            "all_path_active_buy_attribution_gaps_after_registry_correction": 0,
            "silent_active_buy_attribution_gaps_in_material_rows": 0,
            "broker_mutations": 0,
        },
        "source_universe": {
            "full_path_identity_count": 5,
            "modeled_outside_full_path_identity_count": 0,
            "combined_prior_sale_identity_count": 5,
        },
        "verification": {
            "primary": {
                "tenant_session_id": "primary",
                "account_id": "100001",
                "assessment_status": "ASSESSED",
                "session_authenticated": True,
                "live_authorization_off": True,
                "recovery_reachability_unresolved": 0,
                "position_repair_required_orderbook_ids": ["9001"],
                "sold_cycle_repair_orderbook_ids": ["9001"],
            },
            "secondary": {
                "tenant_session_id": "secondary",
                "account_id": "200002",
                "assessment_status": "ASSESSED",
                "session_authenticated": True,
                "live_authorization_off": True,
                "recovery_reachability_unresolved": 0,
                "position_repair_required_orderbook_ids": ["9002"],
                "sold_cycle_repair_orderbook_ids": ["9002"],
            },
        },
        "rows": remediation_rows,
    }
    return dynamic, remediation


def promote_soundhound_to_governed_dormant_ladder(dynamic, remediation):
    soundhound = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9003")
    soundhound.update({
        "current_protection_classification": "CORE_HOLD_EXCEPTION",
        "low_exposure_decision": "BUILD_REVIEW",
        "buyback_coverage_state": "LADDER_DORMANT",
        "target_rebuild_quantity": 158,
        "stages_percent_below_sold_marker": [8.2, 15.3],
        "stage_quantities": [79, 79],
        "coverage_reason": "Synthetic Voice Co: the remaining same-sale slice has a stock-specific dormant two-stage review ladder.",
    })
    dynamic["summary"].update({
        "buyback_coverage_state_counts": dict(Counter(row["buyback_coverage_state"] for row in dynamic["rows"])),
        "low_exposure_decision_counts": dict(Counter(row["low_exposure_decision"] for row in dynamic["rows"])),
        "percentage_ladders_with_supported_stages": 2,
        "percentage_not_set_rows": 3,
    })
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    recovery.update({
        "state": "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED",
        "recorded_stage_percentages_below_marker": [8.2, 15.3],
        "recorded_stage_quantities": [79, 79],
    })
    remediation["summary"]["percentage_not_set_open_rows"] = 0


def add_second_amd_sale_lot(dynamic, remediation):
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9004")
    second_lot = {
        "sale_lot_id": "primary-100001-9004-2026-08-01-lot-2",
        "sale_transaction_id": "raw-sell-primary-100001-9004-2026-08-01-2",
        "sale_timestamp": "2026-08-01T00:00:00+02:00",
        "sold_quantity": 5,
        "qualifying_filled_quantity": 0,
        "active_recovery_quantity": 0,
        "closed_no_reentry_quantity": 0,
        "remaining_open_quantity": 5,
        "state": "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET",
    }
    recovery["sale_lots"].append(second_lot)
    recovery.update({
        "sale_date": "2026-08-01",
        "sold_quantity": 12,
        "remaining_open_quantity": 9,
        "raw_sale_transaction_count": 2,
        "raw_sale_quantity_total": 12,
    })
    remediation["summary"].update({
        "modeled_sale_lots": 6,
        "multi_sale_recovery_cycle_rows": 1,
        "remaining_open_quantity_across_material_rows": 276,
    })
    dynamic_row = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9004")
    dynamic_row.update({
        "target_rebuild_quantity": 9,
        "latest_recent_sale_date": "2026-08-01",
        "sale_lot_ids": [lot["sale_lot_id"] for lot in recovery["sale_lots"]],
    })


def test_buyback_validator_defaults_to_current_refresh_artifacts():
    assert PLAN_PATH.name == "PORTFOLIO_BUYBACK_LADDER_LIVE_REFRESH_20260806.json"
    assert TABLE_PATH.name == "PORTFOLIO_BUYBACK_LADDER_TABLE_20260806.md"


def test_dynamic_buyback_validator_accepts_variable_size_live_universe():
    payload = dynamic_buyback_payload()

    assert payload["summary"]["exact_account_rows"] == 3
    assert validate_dynamic_live_coverage(payload) == []


def test_legacy_dynamic_buyback_does_not_imply_broker_sell_protection():
    payload = dynamic_buyback_payload()
    payload["live_governance"]["protection_complete"] = True

    assert validate_dynamic_live_coverage(payload) == []
    assert describe_dynamic_broker_sell_protection(payload).startswith(
        "NOT_ASSESSED"
    )


def test_dynamic_buyback_records_material_core_without_sell_as_review_required(monkeypatch):
    payload = synthetic_account_dynamic_buyback_payload(monkeypatch)
    beta = payload["rows"][1]
    beta["live_market_value_sek"] = 25_000.0
    beta["market_value_band"] = "AT_OR_ABOVE_20000_SEK"
    beta["selection_reasons"] = ["CURRENT_POSITION"]
    payload["summary"]["below_20000_sek_rows"] = 1
    payload["summary"]["at_or_above_20000_sek_rows"] = 1
    payload["broker_sell_protection"] = {
        "assessment_status": "ASSESSED",
        "accounts": [
            {
                "tenant_session_id": "primary",
                "account_id": _SYNTHETIC_ACCOUNT_IDS["primary"],
                "assessment_status": "ASSESSED",
                "coverage_status": "BROKER_SELL_PROTECTION_ABSENT",
                "review_status": "PROTECTION_REVIEW_REQUIRED",
                "active_sell_row_count": 0,
                "eligible_position_count": 1,
                "covered_position_count": 0,
                "strategy_target_mismatch_position_count": 0,
                "verified_non_stop_eligible_position_count": 0,
                "verified_non_stop_eligible_positions": [],
                "zero_sell_material_positions": ["1002"],
                "coverage_semantics": "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY",
                "cross_instrument_antal_aggregated": False,
                "per_instrument": [
                    {
                        "orderbook_id": "1002",
                        "holding_antal": 2,
                        "active_sell_row_count": 0,
                        "active_sell_antal": 0,
                        "protected_antal": 0,
                        "protection_target_antal": None,
                        "retained_core_antal": None,
                        "strategy_target_coverage_status": "NOT_APPLICABLE",
                        "active_sell_rows": [],
                    }
                ],
            },
            {
                "tenant_session_id": "secondary",
                "account_id": _SYNTHETIC_ACCOUNT_IDS["secondary"],
                "assessment_status": "ASSESSED",
                "coverage_status": "NOT_APPLICABLE",
                "review_status": "CURRENT",
                "active_sell_row_count": 0,
                "eligible_position_count": 0,
                "covered_position_count": 0,
                "strategy_target_mismatch_position_count": 0,
                "verified_non_stop_eligible_position_count": 0,
                "verified_non_stop_eligible_positions": [],
                "zero_sell_material_positions": [],
                "coverage_semantics": "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY",
                "cross_instrument_antal_aggregated": False,
                "per_instrument": [],
            },
        ],
    }

    assert validate_dynamic_live_coverage(payload) == []

    uncovered = copy.deepcopy(payload)
    primary = uncovered["broker_sell_protection"]["accounts"][0]
    primary["target_coverage_state_counts"] = {"NO_SELL": 1}
    assert any("deliberate no-stop decision" in e for e in validate_dynamic_live_coverage(uncovered))
    primary["per_instrument"][0].update(
        protection_target_antal=1, retained_core_antal=1, strategy_target_coverage_status="UNDERCOVERED",
    )
    assert any("target mismatch count" in e for e in validate_dynamic_live_coverage(uncovered))
    primary["strategy_target_mismatch_position_count"] = 1
    assert validate_dynamic_live_coverage(uncovered) == []

    excluded = copy.deepcopy(payload)
    excluded["rows"][1]["current_protection_classification"] = (
        "NON_STOP_ELIGIBLE"
    )
    excluded["rows"][1].update(
        {
            "non_stop_eligible_verified": True,
            "non_stop_eligible_evidence_status": "CURRENT",
            "non_stop_eligible_evidence": {
                "evidence_as_of": "2026-08-18T12:00:00+02:00",
                "valid_until": "2026-08-25T12:00:00+02:00",
                "capability_statement": (
                    "The dated broker review confirms stops are unsupported."
                ),
                "evidence_source_ids": ["broker-capability-1002"],
            },
        }
    )
    primary_excluded = excluded["broker_sell_protection"]["accounts"][0]
    primary_excluded.update(
        {
            "coverage_status": "NOT_APPLICABLE",
            "review_status": "CURRENT",
            "eligible_position_count": 0,
            "covered_position_count": 0,
            "verified_non_stop_eligible_position_count": 1,
            "verified_non_stop_eligible_positions": [
                {"orderbook_id": "1002"}
            ],
            "zero_sell_material_positions": [],
            "per_instrument": [],
        }
    )
    assert validate_dynamic_live_coverage(excluded) == []

    excluded["rows"][1]["non_stop_eligible_evidence"][
        "capability_statement"
    ] = 123
    errors = validate_dynamic_live_coverage(excluded)
    assert any(
        "per_instrument identities differ from dynamic material stop-eligible rows"
        in error
        for error in errors
    )

    payload["broker_sell_protection"]["accounts"][0]["coverage_status"] = (
        "BROKER_SELL_PROTECTION_PRESENT"
    )
    errors = validate_dynamic_live_coverage(payload)
    assert any(
        "material zero-SELL rows must be BROKER_SELL_PROTECTION_ABSENT"
        in error
        for error in errors
    )

    primary = payload["broker_sell_protection"]["accounts"][0]
    primary["coverage_status"] = "BROKER_SELL_PROTECTION_ABSENT"
    instrument = primary["per_instrument"][0]
    instrument.update(
        {
            "no_stop_exception_evidence_status": "CURRENT",
            "no_stop_exception_decision_current": True,
            "no_stop_exception_protection_choice": (
                "DELIBERATELY_UNPROTECTED_CORE"
            ),
            "no_stop_exception_protection_action_required": False,
            "no_stop_exception_evidence": {
                "decision_at": "2026-08-17T12:00:00+02:00",
                "evidence_as_of": "2026-08-17T11:00:00+02:00",
                "next_review_at": "2026-08-18T12:00:00+02:00",
                "valid_until": "2026-08-20T12:00:00+02:00",
                "gap_risk_statement": "No broker SELL row is present.",
                "evidence_source_ids": ["broker-readback-1002"],
                "protection_choice": "DELIBERATELY_UNPROTECTED_CORE",
            },
        }
    )
    errors = validate_dynamic_live_coverage(payload)
    assert any("next_review_at has elapsed" in error for error in errors)

    evidence = instrument["no_stop_exception_evidence"]
    evidence["next_review_at"] = "2026-08-21T12:00:00+02:00"
    evidence["valid_until"] = "2026-08-22T12:00:00+02:00"
    evidence["gap_risk_statement"] = 123
    errors = validate_dynamic_live_coverage(payload)
    assert any(
        "CURRENT no-stop evidence requires a gap risk statement" in error
        for error in errors
    )


def test_dynamic_buyback_uses_per_instrument_antal_not_cross_instrument_sum(monkeypatch):
    payload = synthetic_account_dynamic_buyback_payload(monkeypatch)
    beta = payload["rows"][1]
    beta.update(
        {
            "live_market_value_sek": 25_000.0,
            "market_value_band": "AT_OR_ABOVE_20000_SEK",
            "selection_reasons": ["CURRENT_POSITION"],
            "active_sell_volume": 1,
            "current_protection_classification": "CALIBRATED_STOP_PROFIT_LADDER",
            "protection_target_antal": 1,
            "retained_core_antal": 1,
        }
    )
    payload["summary"]["below_20000_sek_rows"] = 1
    payload["summary"]["at_or_above_20000_sek_rows"] = 1
    payload["broker_sell_protection"] = {
        "assessment_status": "ASSESSED",
        "accounts": [
            {
                "tenant_session_id": "primary",
                "account_id": _SYNTHETIC_ACCOUNT_IDS["primary"],
                "assessment_status": "ASSESSED",
                "coverage_status": "BROKER_SELL_PROTECTION_PARTIAL",
                "review_status": "CURRENT",
                "active_sell_row_count": 1,
                "eligible_position_count": 1,
                "covered_position_count": 1,
                "strategy_target_mismatch_position_count": 0,
                "verified_non_stop_eligible_position_count": 0,
                "verified_non_stop_eligible_positions": [],
                "zero_sell_material_positions": [],
                "coverage_semantics": "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY",
                "cross_instrument_antal_aggregated": False,
                "per_instrument": [
                    {
                        "orderbook_id": "1002",
                        "holding_antal": 2,
                        "active_sell_row_count": 1,
                        "active_sell_antal": 1,
                        "protected_antal": 1,
                        "protection_target_antal": 1,
                        "retained_core_antal": 1,
                        "strategy_target_coverage_status": "MATCHED",
                        "active_sell_rows": [
                            {"stop_loss_id": "sell-1002-1", "antal": 1}
                        ],
                    }
                ],
            },
            {
                "tenant_session_id": "secondary",
                "account_id": _SYNTHETIC_ACCOUNT_IDS["secondary"],
                "assessment_status": "ASSESSED",
                "coverage_status": "NOT_APPLICABLE",
                "review_status": "CURRENT",
                "active_sell_row_count": 0,
                "eligible_position_count": 0,
                "covered_position_count": 0,
                "strategy_target_mismatch_position_count": 0,
                "verified_non_stop_eligible_position_count": 0,
                "verified_non_stop_eligible_positions": [],
                "zero_sell_material_positions": [],
                "coverage_semantics": "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY",
                "cross_instrument_antal_aggregated": False,
                "per_instrument": [],
            },
        ],
    }

    assert validate_dynamic_live_coverage(payload) == []

    primary = payload["broker_sell_protection"]["accounts"][0]
    primary["per_instrument"][0][
        "strategy_target_coverage_status"
    ] = "NOT_APPLICABLE"
    primary["per_instrument"][0]["protection_target_antal"] = None
    primary["per_instrument"][0]["retained_core_antal"] = None
    primary["strategy_target_mismatch_position_count"] = 0
    errors = validate_dynamic_live_coverage(payload)
    assert any(
        "active SELL row cannot have NOT_APPLICABLE strategy target coverage"
        in error
        for error in errors
    )
    primary["per_instrument"][0].update(
        {
            "protection_target_antal": 1,
            "retained_core_antal": 1,
            "strategy_target_coverage_status": "MATCHED",
        }
    )

    primary["per_instrument"][0]["protected_antal"] = 2
    errors = validate_dynamic_live_coverage(payload)
    assert any("protected_antal exceeds active SELL Antal" in error for error in errors)

    primary["per_instrument"][0]["protected_antal"] = 1
    primary["per_instrument"][0]["active_sell_rows"][0]["antal"] = 2
    errors = validate_dynamic_live_coverage(payload)
    assert any(
        "active_sell_rows Antal does not sum to the per-orderbook" in error
        for error in errors
    )

    primary["per_instrument"][0]["active_sell_rows"][0]["antal"] = 1
    beta["protection_target_antal"] = 2
    beta["retained_core_antal"] = 0
    primary["per_instrument"][0].update(
        {
            "protection_target_antal": 2,
            "retained_core_antal": 0,
            "strategy_target_coverage_status": "UNDERCOVERED",
        }
    )
    primary["strategy_target_mismatch_position_count"] = 1
    primary["review_status"] = "PROTECTION_REVIEW_REQUIRED"
    assert validate_dynamic_live_coverage(payload) == []

    beta["protection_target_antal"] = 0.5
    beta["retained_core_antal"] = 1.5
    primary["per_instrument"][0].update(
        {
            "protection_target_antal": 0.5,
            "retained_core_antal": 1.5,
            "strategy_target_coverage_status": "OVERCOVERED",
        }
    )
    assert validate_dynamic_live_coverage(payload) == []


def test_expired_non_stop_evidence_no_longer_excludes_material_position(monkeypatch):
    payload = synthetic_account_dynamic_buyback_payload(monkeypatch)
    beta = payload["rows"][1]
    beta.update(
        {
            "live_market_value_sek": 25_000.0,
            "market_value_band": "AT_OR_ABOVE_20000_SEK",
            "selection_reasons": ["CURRENT_POSITION"],
            "current_protection_classification": "NON_STOP_ELIGIBLE",
            "non_stop_eligible_verified": True,
            "non_stop_eligible_evidence_status": "EXPIRED",
            "non_stop_eligible_evidence": {
                "evidence_as_of": "2026-08-01T12:00:00+02:00",
                "valid_until": "2026-08-18T12:00:00+02:00",
                "capability_statement": "Historical unsupported-stop evidence.",
                "evidence_source_ids": ["broker-capability-1002"],
            },
        }
    )
    payload["summary"]["below_20000_sek_rows"] = 1
    payload["summary"]["at_or_above_20000_sek_rows"] = 1
    payload["broker_sell_protection"] = {
        "assessment_status": "ASSESSED",
        "accounts": [
            {
                "tenant_session_id": "primary",
                "account_id": _SYNTHETIC_ACCOUNT_IDS["primary"],
                "assessment_status": "ASSESSED",
                "coverage_status": "BROKER_SELL_PROTECTION_ABSENT",
                "review_status": "PROTECTION_REVIEW_REQUIRED",
                "active_sell_row_count": 0,
                "eligible_position_count": 1,
                "covered_position_count": 0,
                "strategy_target_mismatch_position_count": 0,
                "verified_non_stop_eligible_position_count": 0,
                "verified_non_stop_eligible_positions": [],
                "zero_sell_material_positions": ["1002"],
                "coverage_semantics": (
                    "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY"
                ),
                "cross_instrument_antal_aggregated": False,
                "per_instrument": [
                    {
                        "orderbook_id": "1002",
                        "holding_antal": 2,
                        "active_sell_row_count": 0,
                        "active_sell_antal": 0,
                        "protected_antal": 0,
                        "protection_target_antal": None,
                        "retained_core_antal": None,
                        "strategy_target_coverage_status": "NOT_APPLICABLE",
                        "active_sell_rows": [],
                    }
                ],
            },
            {
                "tenant_session_id": "secondary",
                "account_id": _SYNTHETIC_ACCOUNT_IDS["secondary"],
                "assessment_status": "ASSESSED",
                "coverage_status": "NOT_APPLICABLE",
                "review_status": "CURRENT",
                "active_sell_row_count": 0,
                "eligible_position_count": 0,
                "covered_position_count": 0,
                "strategy_target_mismatch_position_count": 0,
                "verified_non_stop_eligible_position_count": 0,
                "verified_non_stop_eligible_positions": [],
                "zero_sell_material_positions": [],
                "coverage_semantics": (
                    "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY"
                ),
                "cross_instrument_antal_aggregated": False,
                "per_instrument": [],
            },
        ],
    }

    assert validate_dynamic_live_coverage(payload) == []


def test_schema10_dynamic_buyback_requires_broker_sell_protection_block():
    payload = dynamic_buyback_payload()
    payload["schema_version"] = 10

    errors = validate_dynamic_live_coverage(payload)

    assert any(
        "dynamic broker SELL protection is NOT_ASSESSED" in error
        for error in errors
    )


def test_schema9_missing_broker_sell_block_cannot_be_completion_clean():
    payload = dynamic_buyback_payload()
    payload["schema_version"] = 9
    payload["summary"]["buyback_coverage_state_counts"]["REPAIR_REQUIRED"] = 0

    errors = validate_dynamic_live_coverage(payload)

    assert any(
        "schema 9 can remain structurally valid only while REPAIR_REQUIRED rows"
        in error
        for error in errors
    )


def test_schema4_dynamic_buyback_keeps_current_hold_orthogonal_to_recovery_gap():
    payload = dynamic_buyback_payload()
    payload["schema_version"] = 4
    payload["rows"] = payload["rows"][:2]
    payload["summary"].update({
        "exact_account_rows": 2,
        "primary_rows": 2,
        "secondary_rows": 0,
        "current_one_share_rows": 1,
        "below_20000_sek_rows": 2,
        "full_exit_rows": 0,
        "buyback_coverage_state_counts": {
            "LADDER_ACTIVE": 1,
            "LEDGER_ONLY": 1,
        },
        "low_exposure_decision_counts": {
            "BUILD_REVIEW": 1,
            "INTENTIONAL_MARKER_OR_CORE_HOLD": 1,
        },
        "percentage_ladders_with_supported_stages": 1,
        "percentage_not_set_rows": 1,
    })
    for row in payload["rows"]:
        row["economic_resolution"] = {
            "state": row["low_exposure_decision"],
            "source": "CURRENT_REVIEWED_POSITION_STRATEGY",
            "reason": "Exact current strategy evidence supports this state.",
            "next_review": row["exact_next_gate"],
        }

    assert validate_dynamic_live_coverage(payload) == []

    payload["rows"][1]["buyback_coverage_state"] = "LADDER_GAP"
    payload["summary"]["buyback_coverage_state_counts"] = {
        "LADDER_ACTIVE": 1,
        "LADDER_GAP": 1,
    }
    assert validate_dynamic_live_coverage(payload) == []

    payload["rows"][1]["current_protection_classification"] = "REPAIR_REQUIRED"
    errors = validate_dynamic_live_coverage(payload)

    assert any("intentional hold lacks a reviewed hold protection class" in error for error in errors)


def test_r17_economic_enrichment_resolves_only_completed_reviewed_holds():
    payload = dynamic_buyback_payload()
    registry = {
        "updated_at": "2026-08-26T17:20:00+02:00",
        "accounts": {
            "100001": {
                "positions": {
                    "1002": {
                        "instrument": "Example Beta",
                        "strategy_class": "CORE_COMPOUNDER",
                        "thesis": (
                            "The current quality-core exposure remains economically intentional "
                            "while its operating thesis is intact."
                        ),
                        "audit_status": "VALID_CURRENT_PLAN",
                        "bucket": "CORE_HOLD",
                        "stance": (
                            "Retain the current quality core because exiting would discard intact "
                            "long-term participation without a thesis break."
                        ),
                        "protection_classification": "CORE_HOLD_EXCEPTION",
                        "protection_reason": (
                            "The reviewed core intentionally has no active SELL while its quality "
                            "thesis and long-term participation remain intact."
                        ),
                        "next_gate": (
                            "Revalidate at earnings or sooner after a thesis-changing event, and "
                            "rebuild only after risk, capacity, and friction gates pass."
                        ),
                        "updated_at": "2026-08-26T17:20:00+02:00",
                    }
                }
            }
        },
    }

    result = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-26T17:30:00+02:00",
        source_path="output/input.json",
    )

    rows = {row["orderbook_id"]: row for row in result["rows"]}
    assert result["schema_version"] == 9
    assert rows["1002"]["low_exposure_decision"] == "INTENTIONAL_MARKER_OR_CORE_HOLD"
    assert rows["1002"]["economic_resolution"]["revalidation_status"] == "CURRENT"
    assert rows["1002"]["economic_resolution"]["revalidation_due_by"] == "2026-09-02"
    assert rows["1001"]["low_exposure_decision"] == "BUILD_REVIEW"
    assert rows["1003"]["low_exposure_decision"] == "REPAIR_REQUIRED"
    assert rows["1003"]["economic_resolution"]["reason"].startswith("Example Gamma")
    assert result["summary"]["economically_resolved_rows"] == 2
    assert result["summary"]["economically_unresolved_rows"] == 1


def test_r17_economic_intent_remains_resolved_during_independent_protection_repair():
    payload, registry, path = schema5_inputs()
    registry["updated_at"] = "2026-08-28T19:54:00+02:00"
    position = registry["accounts"]["100001"]["positions"]["1002"]
    position.update({
        "strategy_class": "SPECULATIVE",
        "thesis": (
            "The bounded position preserves meaningful upside optionality while "
            "the current tactical slice receives separate profit protection."
        ),
        "audit_status": "PROFIT_PROTECTION_REPAIR_REQUIRED",
        "bucket": "SPECULATIVE_PROFIT_PROTECTION_REPAIR",
        "stance": (
            "Retain five shares as the reviewed speculative core while repairing "
            "protection only on the separate tactical slice."
        ),
        "protection_classification": "REPAIR_REQUIRED",
        "protection_reason": (
            "The profitable tactical slice lacks its calibrated stop, while the "
            "reviewed core remains economically intentional."
        ),
        "next_gate": (
            "Revalidate the exact tactical stop after a live support and spread "
            "check; do not rebuild or exit the reviewed core without a thesis break."
        ),
        "recommendation": (
            "Retain the reviewed core and repair only the exact tactical protection gap."
        ),
        "proposed_correction": (
            "Preserve the core while keeping the missing tactical stop explicitly open."
        ),
        "updated_at": "2026-08-28T19:54:00+02:00",
    })

    result = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-28T20:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_test.json",
    )
    row = next(row for row in result["rows"] if row["orderbook_id"] == "1002")

    assert row["current_protection_classification"] == "REPAIR_REQUIRED"
    assert row["low_exposure_decision"] == "INTENTIONAL_MARKER_OR_CORE_HOLD"
    assert row["economic_resolution"]["source"] == (
        "CURRENT_REVIEWED_CORE_WITH_INDEPENDENT_PROTECTION_REPAIR"
    )
    assert row["economic_resolution"]["revalidation_status"] == "CURRENT"
    assert validate_dynamic_live_coverage(result) == []

    unstructured = copy.deepcopy(registry)
    unstructured_position = unstructured["accounts"]["100001"]["positions"]["1002"]
    unstructured_position["stance"] = "Protection remains unresolved without an economic holding decision."
    unstructured_position["recommendation"] = "Recalculate the missing protection."
    unstructured_position["proposed_correction"] = "Repair the stop."
    fail_closed = enrich_payload(
        payload,
        unstructured,
        generated_at="2026-08-28T20:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_test.json",
    )
    fail_closed_row = next(
        row for row in fail_closed["rows"] if row["orderbook_id"] == "1002"
    )
    assert fail_closed_row["low_exposure_decision"] == "REPAIR_REQUIRED"
    assert fail_closed["summary"]["economically_unresolved_rows"] == (
        result["summary"]["economically_unresolved_rows"] + 1
    )


def test_r17_small_hold_revalidation_expires_and_fails_closed():
    payload, registry, path = schema5_inputs()
    position = registry["accounts"]["100001"]["positions"]["1002"]
    position.update({
        "thesis": "Example Beta remains an intentional quality-core exposure.",
        "stance": "Retain the reviewed core while its thesis remains intact.",
        "protection_reason": (
            "Example Beta remains deliberately held because a generic exit would discard "
            "the intact quality-core exposure without a thesis break."
        ),
        "next_gate": (
            "Rebuild only after earnings and a support reclaim clear risk, capacity, "
            "duplicate, and full-friction gates."
        ),
        "updated_at": "2026-08-14T17:20:00+02:00",
    })

    result = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-28T19:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_test.json",
    )

    row = next(row for row in result["rows"] if row["orderbook_id"] == "1002")
    resolution = row["economic_resolution"]
    assert row["low_exposure_decision"] == "REPAIR_REQUIRED"
    assert resolution["revalidation_status"] == "EXPIRED"
    assert resolution["revalidation_due_by"] == "2026-08-21"
    assert result["summary"]["small_hold_revalidation_status_counts"] == {
        "CURRENT": 0,
        "EXPIRED": 1,
        "MISSING": 0,
        "INVALID": 0,
    }
    assert validate_dynamic_live_coverage(result) == []


def test_r17_economic_enrichment_uses_registry_protection_without_erasing_sold_cycle_repair():
    payload, registry, path = schema5_inputs()
    alpha = payload["rows"][0]
    alpha["current_protection_classification"] = "REPAIR_REQUIRED"
    registry["accounts"]["100001"]["positions"]["1001"] = {
        "instrument": "Example Alpha",
        "strategy_class": "OBSERVATION_MARKER",
        "thesis": "The current one-share marker is intentional.",
        "audit_status": "VALID_CURRENT_PLAN",
        "bucket": "MARKER_HOLD",
        "stance": "Retain the marker while the sold cycle remains separately open.",
        "protection_classification": "MARKER_EXCEPTION",
        "protection_reason": "The current one-share marker is economically indivisible.",
        "next_gate": "Review the marker only after a thesis-changing event.",
        "updated_at": "2026-08-28T18:45:00+02:00",
    }

    result = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-28T19:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_20260828_1843.json",
    )

    alpha = next(row for row in result["rows"] if row["orderbook_id"] == "1001")
    assert alpha["current_protection_classification"] == "MARKER_EXCEPTION"
    assert alpha["current_protection_source"] == "CURRENT_POSITION_STRATEGY_REGISTRY"
    assert alpha["superseded_embedded_protection_classification"] == "REPAIR_REQUIRED"
    assert alpha["low_exposure_decision"] == "INTENTIONAL_MARKER_OR_CORE_HOLD"
    assert alpha["buyback_coverage_state"] == "REPAIR_REQUIRED"
    assert alpha["full_path_evidence"]["crossed_8pct_review_alarm"] is True
    assert result["summary"]["economically_unresolved_rows"] == 1
    assert result["summary"]["repair_required_missed_path_rows"] == 1
    assert validate_dynamic_live_coverage(result) == []


def test_schema5_enrichment_binds_complete_path_and_preserves_missed_crossing():
    payload, registry, path = schema5_inputs()
    specific_reason = payload["rows"][0]["coverage_reason"]
    specific_gate = payload["rows"][0]["exact_next_gate"]
    result = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-26T18:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_20260826_1754.json",
    )

    rows = {row["orderbook_id"]: row for row in result["rows"]}
    assert result["schema_version"] == 9
    assert rows["1001"]["buyback_coverage_state"] == "REPAIR_REQUIRED"
    assert rows["1001"]["low_exposure_decision"] == "REPAIR_REQUIRED"
    assert rows["1001"]["current_protection_classification"] == "MARKER_EXCEPTION"
    assert rows["1001"]["full_path_evidence"]["path_state"] == "MISSED_PATH_REPAIR_REQUIRED"
    assert rows["1001"]["coverage_reason"].startswith(specific_reason)
    assert rows["1001"]["exact_next_gate"] == specific_gate
    assert rows["1001"]["instrument_specific_path_context"]["instrument"] == "Example Alpha"
    assert rows["1001"]["economic_resolution"]["instrument_specific_path_context"] == rows["1001"][
        "instrument_specific_path_context"
    ]
    assert rows["1003"]["buyback_coverage_state"] == "LADDER_GAP"
    assert result["summary"]["repair_required_missed_path_rows"] == 1
    assert result["summary"]["rows_crossing_8pct_review_alarm"] == 1
    assert validate_dynamic_live_coverage(result) == []
    assert validate_r17_open_path_evidence(path) == []

    remediation = {
        "artifact": "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
        "schema_version": 3,
        "rows": [
            {
                "tenant_session_id": "primary",
                "account_id": "100001",
                "orderbook_id": "1001",
                "remaining_open_quantity": 3,
            },
            {
                "tenant_session_id": "secondary",
                "account_id": "200002",
                "orderbook_id": "1003",
                "remaining_open_quantity": 4,
            },
        ],
        "summary": {},
        "verification": {},
    }
    enriched_remediation = enrich_remediation_payload(
        remediation,
        path,
        generated_at="2026-08-26T18:00:00+02:00",
        source_path="output/remediation-input.json",
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_20260826_1754.json",
    )
    assert enriched_remediation["schema_version"] == 4
    assert validate_r17_path_links(result, enriched_remediation, path) == []


def test_r17_path_links_accept_mixed_per_row_source_timestamps():
    payload, registry, path = schema5_inputs()
    dynamic = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-26T18:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_test.json",
    )
    remediation = {
        "artifact": "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
        "schema_version": 3,
        "rows": [
            {
                "tenant_session_id": row["tenant_session_id"],
                "account_id": row["account_id"],
                "orderbook_id": row["orderbook_id"],
                "remaining_open_quantity": row["remaining_open_quantity"],
            }
            for row in path["rows"]
        ],
        "summary": {},
        "verification": {},
    }
    enriched_remediation = enrich_remediation_payload(
        remediation,
        path,
        generated_at="2026-08-26T18:00:00+02:00",
        source_path="output/remediation-input.json",
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_test.json",
    )

    row_timestamps = {
        "1001": "2026-08-26T17:50:00+02:00",
        "1003": "2026-08-26T17:53:00+02:00",
    }
    for source in path["rows"]:
        timestamp = row_timestamps[source["orderbook_id"]]
        source["source_generated_at"] = timestamp
        key = (
            source["tenant_session_id"],
            source["account_id"],
            source["orderbook_id"],
        )
        for governed_rows in (dynamic["rows"], enriched_remediation["rows"]):
            governed = next(
                row
                for row in governed_rows
                if (
                    row["tenant_session_id"],
                    row["account_id"],
                    row["orderbook_id"],
                )
                == key
            )
            governed["full_path_evidence"]["source_generated_at"] = timestamp

    assert validate_r17_path_links(dynamic, enriched_remediation, path) == []


def test_complete_path_enrichment_is_repeatable_and_suffix_is_canonical():
    payload, registry, path = schema5_inputs()
    kwargs = {
        "generated_at": "2026-08-26T18:00:00+02:00",
        "source_path": "output/input.json",
        "path_evidence": path,
        "path_source_path": "output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_test.json",
    }

    first = enrich_payload(payload, registry, **kwargs)
    second = enrich_payload(copy.deepcopy(first), registry, **kwargs)
    first_alpha = next(row for row in first["rows"] if row["orderbook_id"] == "1001")
    second_alpha = next(row for row in second["rows"] if row["orderbook_id"] == "1001")

    assert second == first
    assert second_alpha["coverage_reason"] == first_alpha["coverage_reason"]
    assert second_alpha["coverage_reason"].count(
        " Complete authenticated path evidence records a maximum "
    ) == 1
    assert validate_dynamic_live_coverage(second) == []


def test_non_crossed_dormant_ladder_survives_dynamic_and_remediation_enrichment():
    dynamic, remediation = sold_marker_reconciled_payloads()
    promote_soundhound_to_governed_dormant_ladder(dynamic, remediation)
    dynamic["rows"] = [row for row in dynamic["rows"] if row["orderbook_id"] == "9003"]
    remediation["rows"] = [
        row for row in remediation["rows"] if row["orderbook_id"] == "9003"
    ]
    path = r17_path_payload([
        r17_path_row(
            tenant_session_id="primary",
            account_id="100001",
            orderbook_id="9003",
            instrument="Synthetic Voice Co",
            quantity=158,
            crossed=False,
        )
    ])

    enriched_remediation = enrich_remediation_payload(
        remediation,
        path,
        generated_at="2026-08-26T18:10:00+02:00",
        source_path="output/remediation-input.json",
        path_source_path="output/path-input.json",
    )
    enriched_dynamic = enrich_payload(
        dynamic,
        {"updated_at": "2026-08-26T18:09:00+02:00", "accounts": {}},
        generated_at="2026-08-26T18:10:00+02:00",
        source_path="output/dynamic-input.json",
        path_evidence=path,
        path_source_path="output/path-input.json",
        remediation_payload=enriched_remediation,
    )
    dynamic_row = enriched_dynamic["rows"][0]
    remediation_row = enriched_remediation["rows"][0]

    assert dynamic_row["buyback_coverage_state"] == "LADDER_DORMANT"
    assert dynamic_row["low_exposure_decision"] == "BUILD_REVIEW"
    assert dynamic_row["stages_percent_below_sold_marker"] == [8.2, 15.3]
    assert remediation_row["state"] == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
    assert enriched_remediation["summary"]["dormant_stock_specific_review_ladder_rows"] == 1
    assert governed_dormant_ladder_count(enriched_dynamic, enriched_remediation) == 1


def test_non_crossed_independent_dormant_ladder_replaces_stale_remediation_gate():
    dynamic, remediation = sold_marker_reconciled_payloads()
    promote_soundhound_to_governed_dormant_ladder(dynamic, remediation)
    remediation["rows"] = [
        row for row in remediation["rows"] if row["orderbook_id"] == "9003"
    ]
    recovery = remediation["rows"][0]
    open_lot_ids = [
        lot["sale_lot_id"]
        for lot in recovery["sale_lots"]
        if lot["remaining_open_quantity"] > 0
    ]
    next_review = "Review after a regular-session higher low and support reclaim."
    recovery.update({
        "next_gate": "All shares remain PERCENTAGE_NOT_SET pending review.",
        "dormant_ladder_decision": {
            "authority": "LOCAL_REVIEW_ONLY",
            "broker_mutation": False,
            "trade_authority": False,
            "state": "LADDER_DORMANT",
            "economic_state": "BUILD_REVIEW",
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "primary-soun-r43-independent-dormant-build",
            "exact_open_sale_lot_ids": open_lot_ids,
            "target_rebuild_quantity": 158,
            "stages_percent_below_sold_marker": [8.2, 15.3],
            "stage_quantities": [79, 79],
            "calibration_evidence": "The stages are calibrated to the exact sold marker and volatility.",
            "promotion_evidence": "Require a regular-session higher low and support reclaim.",
            "rejection_evidence": "Reject on thesis break, failed support, or excessive friction.",
            "next_review": next_review,
            "expires_at": "2026-09-04T22:00:00+02:00",
        },
    })
    path = r17_path_payload([
        r17_path_row(
            tenant_session_id="primary",
            account_id="100001",
            orderbook_id="9003",
            instrument="Synthetic Voice Co",
            quantity=158,
            crossed=False,
        )
    ])

    enriched = enrich_remediation_payload(
        remediation,
        path,
        generated_at="2026-08-28T20:20:00+02:00",
        source_path="output/remediation-input.json",
        path_source_path="output/path-input.json",
    )
    row = enriched["rows"][0]

    assert row["state"] == "DORMANT_STOCK_SPECIFIC_REVIEW_LADDER_DEFINED"
    assert row["next_gate"] == next_review
    assert "PERCENTAGE_NOT_SET" not in row["next_gate"]
    errors = validate_sold_marker_remediation(enriched)
    assert not any("dormant ladder next gate" in error for error in errors)

    stale = copy.deepcopy(enriched)
    stale["rows"][0]["next_gate"] = "All shares remain PERCENTAGE_NOT_SET pending review."
    stale_errors = validate_sold_marker_remediation(stale)
    assert any("dormant ladder next gate is stale" in error for error in stale_errors)
    assert any("contradicts quantified coverage" in error for error in stale_errors)


def test_crossed_path_keeps_independent_dormant_build_intent_and_historical_repair():
    dynamic, remediation = sold_marker_reconciled_payloads()
    promote_soundhound_to_governed_dormant_ladder(dynamic, remediation)
    dynamic["rows"] = [row for row in dynamic["rows"] if row["orderbook_id"] == "9003"]
    remediation["rows"] = [
        row for row in remediation["rows"] if row["orderbook_id"] == "9003"
    ]
    recovery = remediation["rows"][0]
    open_lot_ids = [
        lot["sale_lot_id"]
        for lot in recovery["sale_lots"]
        if lot["remaining_open_quantity"] > 0
    ]
    recovery["dormant_ladder_decision"] = {
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "state": "LADDER_DORMANT",
        "economic_state": "BUILD_REVIEW",
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "9003",
        "recovery_cycle_id": recovery["recovery_cycle_id"],
        "decision_id": "primary-soun-r33-independent-dormant-build",
        "exact_open_sale_lot_ids": open_lot_ids,
        "target_rebuild_quantity": 158,
        "stages_percent_below_sold_marker": [8.2, 15.3],
        "stage_quantities": [79, 79],
        "calibration_evidence": "The two stages are calibrated to the exact sold marker and current volatility.",
        "promotion_evidence": "Require a regular-session higher low and support reclaim before promotion.",
        "rejection_evidence": "Reject on thesis break, failed support, factor breach, or excessive friction.",
        "next_review": "Review at the next regular session or after material issuer evidence.",
        "expires_at": "2026-09-04T22:00:00+02:00",
    }
    source_row = dynamic["rows"][0]
    source_row.update({
        "low_exposure_decision": "INTENTIONAL_MARKER_OR_CORE_HOLD",
        "buyback_coverage_state": "LADDER_GAP",
        "stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
        "stage_quantities": None,
    })
    registry = {
        "updated_at": "2026-08-28T20:19:00+02:00",
        "accounts": {
            "100001": {
                "positions": {
                    "9003": {
                        "instrument": "Synthetic Voice Co",
                        "strategy_class": "HIGH_BETA_GROWTH",
                        "thesis": "The current marker preserves exposure while the sold slice awaits a governed rebuild.",
                        "audit_status": "WAITING_REVERSAL",
                        "bucket": "MARKER_HOLD",
                        "stance": "Retain the current marker until the exact rebuild gate is met.",
                        "protection_classification": "CORE_HOLD_EXCEPTION",
                        "protection_reason": "The small current holding remains intentional while a stock-specific rebuild is reviewed.",
                        "next_gate": "Review after a regular-session higher low and support reclaim with risk and friction clearance.",
                        "updated_at": "2026-08-28T20:19:00+02:00",
                    }
                }
            }
        },
    }
    path = r17_path_payload([
        r17_path_row(
            tenant_session_id="primary",
            account_id="100001",
            orderbook_id="9003",
            instrument="Synthetic Voice Co",
            quantity=158,
            crossed=True,
        )
    ])

    enriched_remediation = enrich_remediation_payload(
        remediation,
        path,
        generated_at="2026-08-28T20:20:00+02:00",
        source_path="output/remediation-input.json",
        path_source_path="output/path-input.json",
    )
    enriched_dynamic = enrich_payload(
        dynamic,
        registry,
        generated_at="2026-08-28T20:20:00+02:00",
        source_path="output/dynamic-input.json",
        path_evidence=path,
        path_source_path="output/path-input.json",
        remediation_payload=enriched_remediation,
    )
    dynamic_row = enriched_dynamic["rows"][0]
    remediation_row = enriched_remediation["rows"][0]

    assert remediation_row["state"] == "REPAIR_REQUIRED_MISSED_PATH"
    assert remediation_row["recorded_stage_percentages_below_marker"] == [8.2, 15.3]
    assert dynamic_row["buyback_coverage_state"] == "REPAIR_REQUIRED"
    assert dynamic_row["low_exposure_decision"] == "BUILD_REVIEW"
    assert dynamic_row["stages_percent_below_sold_marker"] == [8.2, 15.3]
    assert dynamic_row["dormant_ladder_decision"] == remediation_row["dormant_ladder_decision"]
    assert dynamic_row["open_sale_lot_ids"] == open_lot_ids
    expected_reason = (
        "Synthetic Voice Co: The two stages are calibrated to the exact sold marker and current volatility."
    )
    assert dynamic_row["instrument_specific_path_context"]["coverage_reason"] == expected_reason
    assert dynamic_row["coverage_reason"].startswith(expected_reason)
    assert dynamic_row["economic_resolution"]["reason"] == expected_reason
    assert dynamic_row["economic_resolution"]["next_review"] == recovery[
        "dormant_ladder_decision"
    ]["next_review"]
    assert "hold_revalidation_required" not in dynamic_row["economic_resolution"]
    assert "revalidation_status" not in dynamic_row["economic_resolution"]
    assert "why_exit_is_currently_inferior" not in dynamic_row["economic_resolution"]
    assert "no supported" not in dynamic_row["coverage_reason"].lower()
    remediation_errors = validate_sold_marker_remediation(enriched_remediation)
    dynamic_errors = validate_dynamic_live_coverage(enriched_dynamic)
    reconciliation_errors = validate_dynamic_against_sold_marker_recovery(
        enriched_dynamic,
        enriched_remediation,
    )
    assert not any("independent dormant ladder" in error for error in remediation_errors)
    assert not any(
        "BUILD_REVIEW lacks" in error or "independent dormant ladder" in error
        for error in dynamic_errors
    )
    assert not any(
        "dormant ladder decision mismatch" in error
        or "repair row does not preserve" in error
        or "repair row independent dormant ladder" in error
        for error in reconciliation_errors
    )


def test_schema5_enrichment_rejects_missing_or_quantity_mismatched_path_row():
    payload, registry, path = schema5_inputs()
    missing = copy.deepcopy(path)
    missing["rows"] = missing["rows"][:1]
    missing["summary"].update({
        "exact_account_rows": 1,
        "unique_orderbooks": 1,
        "exact_open_sale_lots": 1,
        "remaining_open_quantity": 3,
        "rows_crossing_8pct_review_alarm": 1,
        "lots_crossing_8pct_review_alarm": 1,
    })
    with pytest.raises(ValueError, match="do not match dynamic open rows"):
        enrich_payload(
            payload,
            registry,
            generated_at="2026-08-26T18:00:00+02:00",
            source_path="output/input.json",
            path_evidence=missing,
            path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_test.json",
        )

    mismatched = copy.deepcopy(path)
    mismatched["rows"][0]["remaining_open_quantity"] = 4
    mismatched["rows"][0]["exact_lots"][0]["remaining_open_quantity"] = 4
    mismatched["summary"]["remaining_open_quantity"] += 1
    with pytest.raises(ValueError, match="target quantity mismatch"):
        enrich_payload(
            payload,
            registry,
            generated_at="2026-08-26T18:00:00+02:00",
            source_path="output/input.json",
            path_evidence=mismatched,
            path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_test.json",
        )


def test_schema5_named_crossing_stays_named_and_requires_named_review():
    payload, registry, path = schema5_inputs(named_crossing=True)
    specific_reason = payload["rows"][2]["coverage_reason"]
    specific_gate = payload["rows"][2]["exact_next_gate"]
    result = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-26T18:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_20260826_1754.json",
    )

    gamma = next(row for row in result["rows"] if row["orderbook_id"] == "1003")
    assert gamma["buyback_coverage_state"] == "LADDER_GAP"
    assert gamma["low_exposure_decision"] == "NAMED_EXCEPTION"
    assert gamma["full_path_evidence"]["path_state"] == "NAMED_EXCEPTION_PATH_REVIEW_REQUIRED"
    assert gamma["coverage_reason"].startswith(specific_reason)
    assert gamma["exact_next_gate"] == specific_gate
    assert gamma["instrument_specific_path_context"]["instrument"] == "Example Gamma"
    assert result["summary"]["named_exception_path_review_rows"] == 1
    assert validate_dynamic_live_coverage(result) == []


def test_schema6_validator_rejects_flattened_complete_path_decision():
    payload, registry, path = schema5_inputs()
    result = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-26T18:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_20260826_1754.json",
    )
    alpha = next(row for row in result["rows"] if row["orderbook_id"] == "1001")
    alpha.pop("instrument_specific_path_context")
    alpha["economic_resolution"].pop("instrument_specific_path_context")
    alpha["coverage_reason"] = "The complete path crossed a generic review alarm."
    alpha["exact_next_gate"] = "Reconcile thesis, technicals, capacity and friction."
    alpha["economic_resolution"]["reason"] = alpha["coverage_reason"]
    alpha["economic_resolution"]["next_review"] = alpha["exact_next_gate"]

    errors = validate_dynamic_live_coverage(result)

    assert any("instrument-specific path context missing" in error for error in errors)


def test_terminal_decision_closes_only_multi_sale_residuals_after_prior_fills():
    dynamic, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    dynamic_row = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9003")
    first_lot = recovery["sale_lots"][0]
    second_lot = {
        "sale_lot_id": "primary-100001-9003-2026-08-15-lot-2",
        "sale_transaction_id": "raw-sell-primary-100001-9003-2026-08-15-2",
        "sale_timestamp": "2026-08-15T00:00:00+02:00",
        "sold_quantity": 20,
        "qualifying_filled_quantity": 0,
        "active_recovery_quantity": 0,
        "closed_no_reentry_quantity": 0,
        "remaining_open_quantity": 20,
        "state": "MATERIAL_PATH_OPEN_PERCENTAGE_NOT_SET",
    }
    recovery["sale_lots"].append(second_lot)
    recovery.update({
        "sale_date": "2026-08-15",
        "sold_quantity": 336,
        "raw_sale_transaction_count": 2,
        "raw_sale_quantity_total": 336,
        "remaining_open_quantity": 178,
    })
    remediation["summary"].update({
        "modeled_sale_lots": 6,
        "multi_sale_recovery_cycle_rows": 1,
        "remaining_open_quantity_across_material_rows": 291,
    })
    remediation["schema_version"] = 3
    for row in remediation["rows"]:
        row["non_recovery_buy_inventory"] = []
        row["non_recovery_buy_quantity"] = 0
        row["normalized_sale_quantity_total"] = row["sold_quantity"]
        row["raw_sale_quantity_total"] = row["sold_quantity"]
        for allocation in row["qualifying_fill_allocations"]:
            allocation["raw_source_quantity"] = allocation["source_quantity"]
            allocation["quantity_normalization_factor"] = 1
        for lot in row["sale_lots"]:
            lot["raw_sold_quantity"] = lot["sold_quantity"]
            lot["quantity_normalization_factor"] = 1
    existing_terminal = next(
        row for row in remediation["rows"] if row["orderbook_id"] == "9005"
    )["no_reentry_decision"]
    existing_terminal["last_revalidated_at"] = "2026-08-26T18:34:00+02:00"
    existing_terminal["expires_at"] = "2026-09-08T18:34:00+02:00"
    dynamic_row.update({
        "target_rebuild_quantity": 178,
        "latest_recent_sale_date": "2026-08-15",
        "sale_lot_ids": [first_lot["sale_lot_id"], second_lot["sale_lot_id"]],
    })

    decisions = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 1,
        "generated_at": "2026-08-26T18:34:00+02:00",
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "instrument": "Synthetic Voice Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "primary-100001-9003-20260826-no-reentry",
            "decision_at": "2026-08-26T18:30:00+02:00",
            "last_revalidated_at": "2026-08-26T18:34:00+02:00",
            "expires_at": "2026-09-08T18:34:00+02:00",
            "decision_basis": "Current reviewed evidence rejects rebuilding the exact residual slices.",
            "thesis_evidence": "The current thesis supports retaining only the live holding.",
            "event_evidence": "Current issuer evidence was reviewed and does not promote re-entry.",
            "technical_evidence": "Current structure has not passed the required reversal gate.",
            "path_evidence": "Every immutable sale lot, prior fill and complete path was reviewed.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": dynamic_row["live_holding"],
            "sale_lot_closures": [
                {
                    "sale_lot_id": first_lot["sale_lot_id"],
                    "sale_transaction_id": first_lot["sale_transaction_id"],
                    "sale_timestamp": first_lot["sale_timestamp"],
                    "remaining_open_quantity_to_close": 158,
                },
                {
                    "sale_lot_id": second_lot["sale_lot_id"],
                    "sale_transaction_id": second_lot["sale_transaction_id"],
                    "sale_timestamp": second_lot["sale_timestamp"],
                    "remaining_open_quantity_to_close": 20,
                },
            ],
        }],
    }

    decided = apply_terminal_decisions_to_remediation(
        remediation,
        decisions,
        generated_at="2026-08-26T18:35:00+02:00",
        decision_source_path="output/PORTFOLIO_R17_TERMINAL_DECISIONS_test.json",
    )
    decided_row = next(row for row in decided["rows"] if row["orderbook_id"] == "9003")
    decided_lots = {lot["sale_lot_id"]: lot for lot in decided_row["sale_lots"]}

    assert decided_row["remaining_open_quantity"] == 0
    assert decided_row["closed_no_reentry_quantity"] == 178
    assert decided_row["no_reentry_decision"]["sold_quantity"] == 178
    assert decided_lots[first_lot["sale_lot_id"]]["qualifying_filled_quantity"] == 158
    first_decision = decided_lots[first_lot["sale_lot_id"]]["no_reentry_decision"]
    assert first_decision["original_sold_quantity"] == 316
    assert first_decision["recovered_before_decision_quantity"] == 158
    assert first_decision["sold_quantity"] == 158
    assert first_decision["closed_quantity"] == 158
    assert decided_lots[second_lot["sale_lot_id"]]["no_reentry_decision"]["sold_quantity"] == 20

    apply_terminal_decisions_to_dynamic_rows(dynamic["rows"], decided)
    assert dynamic_row["target_rebuild_quantity"] is None
    assert dynamic_row["low_exposure_decision"] == "INTENTIONAL_MARKER_OR_CORE_HOLD"
    assert dynamic_row["no_reentry_decision"] == decided_row["no_reentry_decision"]

    path_rows = []
    for row in remediation["rows"]:
        quantity = int(row.get("remaining_open_quantity", 0) or 0)
        if quantity <= 0:
            continue
        crossed = row["orderbook_id"] in {"9001", "9002"}
        path_row = r17_path_row(
            tenant_session_id=row["tenant_session_id"],
            account_id=row["account_id"],
            orderbook_id=row["orderbook_id"],
            instrument=row["instrument"],
            quantity=quantity,
            crossed=crossed,
        )
        path_row["active_buy_quantity"] = row["sale_attributed_active_buy_quantity"]
        path_row["sale_attributed_active_buy_quantity"] = row[
            "sale_attributed_active_buy_quantity"
        ]
        path_rows.append(path_row)
    original_path = r17_path_payload(path_rows)
    filtered_path = filter_path_evidence_to_open_remediation(
        original_path,
        decided,
        generated_at="2026-08-26T18:35:00+02:00",
        source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_input.json",
        decision_source_path="output/PORTFOLIO_R17_TERMINAL_DECISIONS_test.json",
    )
    assert "9003" not in {row["orderbook_id"] for row in filtered_path["rows"]}

    enriched = enrich_remediation_payload(
        decided,
        filtered_path,
        generated_at="2026-08-26T18:35:00+02:00",
        source_path="output/PORTFOLIO_SOLD_MARKER_REMEDIATION_input.json",
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_output.json",
    )
    assert validate_sold_marker_remediation(enriched) == []
    remaining = enriched["summary"]["remaining_open_quantity_across_material_rows"]
    assert f"{remaining:,} still-open shares" in enriched["conclusion"]

    stale = copy.deepcopy(enriched)
    stale["conclusion"] = stale["conclusion"].replace(
        f"{remaining:,} still-open shares",
        f"{remaining + 1:,} still-open shares",
    )
    assert "sold-marker remediation conclusion contradicts still-open shares" in validate_sold_marker_remediation(
        stale
    )


def test_terminal_sold_cycle_allows_unrelated_active_inventory_and_preserves_core_intent():
    dynamic, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    dynamic_row = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9003")
    lot = recovery["sale_lots"][0]
    recovery["pre_sale_active_buy_quantity"] = 2
    recovery["pre_sale_active_buy_inventory"] = [
        {"stop_loss_id": "unrelated-core-buy", "quantity": 2, "evidence": "Predates the sale."}
    ]
    dynamic_row.update({
        "active_buy_volume": 2,
        "pre_sale_active_buy_quantity": 2,
        "unattributed_active_buy_quantity": 0,
        "sale_attributed_active_buy_quantity": 0,
    })
    decisions = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 1,
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "instrument": "Synthetic Voice Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "terminal-sold-cycle-unrelated-core",
            "decision_at": "2026-08-27T18:00:00+02:00",
            "last_revalidated_at": "2026-08-27T18:05:00+02:00",
            "expires_at": "2026-09-09T18:05:00+02:00",
            "decision_basis": "Close only the exact unresolved sold-cycle quantity.",
            "thesis_evidence": "The current core remains independently intentional.",
            "event_evidence": "Current issuer evidence was reviewed.",
            "technical_evidence": "The sold-cycle recovery gate remains rejected.",
            "path_evidence": "The complete authenticated sold-cycle path was reviewed.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": dynamic_row["live_holding"],
            "sale_lot_closures": [{
                "sale_lot_id": lot["sale_lot_id"],
                "sale_transaction_id": lot["sale_transaction_id"],
                "sale_timestamp": lot["sale_timestamp"],
                "remaining_open_quantity_to_close": lot["remaining_open_quantity"],
            }],
        }],
    }

    decided = apply_terminal_decisions_to_remediation(
        remediation,
        decisions,
        generated_at="2026-08-27T18:06:00+02:00",
        decision_source_path="output/terminal-unrelated-core.json",
    )
    apply_terminal_decisions_to_dynamic_rows(dynamic["rows"], decided)

    assert dynamic_row["buyback_coverage_state"] == "LEDGER_ONLY"
    assert dynamic_row["low_exposure_decision"] == "INTENTIONAL_MARKER_OR_CORE_HOLD"
    assert dynamic_row["active_buy_volume"] == 2
    assert dynamic_row["pre_sale_active_buy_quantity"] == 2
    assert dynamic_row["sale_attributed_active_buy_quantity"] == 0

    contradicted = copy.deepcopy(decided)
    contradicted_row = next(
        row for row in contradicted["rows"] if row["orderbook_id"] == "9003"
    )
    contradicted_row["sale_attributed_active_buy_quantity"] = 1
    contradicted_dynamic = copy.deepcopy(dynamic["rows"])
    next(
        row for row in contradicted_dynamic if row["orderbook_id"] == "9003"
    )["active_buy_volume"] = 3
    with pytest.raises(ValueError, match="contradictory same-sale BUY inventory"):
        apply_terminal_decisions_to_dynamic_rows(contradicted_dynamic, contradicted)


def test_r19_partial_terminal_decision_reports_cumulative_closure_count():
    dynamic, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    dynamic_row = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9003")
    open_lot = recovery["sale_lots"][0]
    prior_lot_id = "primary-100001-9003-2026-08-15-prior-closed"
    prior_transaction_id = "raw-sell-primary-100001-9003-2026-08-15-prior-closed"
    prior_decision = {
        "decision_id": "r19-prior-closure",
        "parent_decision_id": "r19-prior-parent",
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "9003",
        "sale_date": "2026-08-15",
        "sale_lot_id": prior_lot_id,
        "sale_transaction_id": prior_transaction_id,
        "sale_timestamp": "2026-08-15T00:00:00+02:00",
        "original_sold_quantity": 10,
        "recovered_before_decision_quantity": 0,
        "sold_quantity": 10,
        "closed_quantity": 10,
        "remaining_after_decision_quantity": 0,
        "decision_at": "2026-08-20T18:00:00+02:00",
        "last_revalidated_at": "2026-08-20T18:00:00+02:00",
        "expires_at": "2026-09-02T18:00:00+02:00",
        "decision_basis": "A prior exact lot was closed under a dated review.",
        "thesis_evidence": "The prior lot was independently reviewed.",
        "event_evidence": "Current issuer evidence was reviewed.",
        "technical_evidence": "The prior lot did not pass its re-entry gate.",
        "path_evidence": "The authenticated path for the prior lot was reviewed.",
        "newer_evidence_reviewed": True,
        "contradiction_status": "NONE",
    }
    recovery["sale_lots"].append({
        "sale_lot_id": prior_lot_id,
        "sale_transaction_id": prior_transaction_id,
        "sale_timestamp": "2026-08-15T00:00:00+02:00",
        "sold_quantity": 10,
        "qualifying_filled_quantity": 0,
        "active_recovery_quantity": 0,
        "closed_no_reentry_quantity": 10,
        "remaining_open_quantity": 0,
        "state": "EXPLICIT_NO_REENTRY_CURRENT_THESIS",
        "terminal_closure_decisions": [prior_decision],
    })
    recovery.update({
        "sale_date": "2026-08-15",
        "sold_quantity": 326,
        "raw_sale_transaction_count": 2,
        "raw_sale_quantity_total": 326,
        "closed_no_reentry_quantity": 10,
    })
    decisions = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 2,
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "instrument": "Synthetic Voice Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "r19-current-partial-closure",
            "decision_at": "2026-08-28T21:00:00+02:00",
            "last_revalidated_at": "2026-08-28T21:00:00+02:00",
            "expires_at": "2026-09-10T21:00:00+02:00",
            "decision_basis": "Close only half of the untouched open lot.",
            "thesis_evidence": "Current exposure remains independently governed.",
            "event_evidence": "Current issuer evidence was reviewed.",
            "technical_evidence": "The old recovery obligation is not promoted.",
            "path_evidence": "The complete authenticated path was reviewed.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": dynamic_row["live_holding"],
            "qualifying_fill_reallocations": [],
            "active_recovery_allocations": [],
            "sale_lot_closures": [{
                "closure_id": "r19-current-partial-lot-closure",
                "sale_lot_id": open_lot["sale_lot_id"],
                "sale_transaction_id": open_lot["sale_transaction_id"],
                "sale_timestamp": open_lot["sale_timestamp"],
                "remaining_open_quantity_to_close": 79,
            }],
        }],
    }

    decided = apply_terminal_decisions_to_remediation(
        remediation,
        decisions,
        generated_at="2026-08-28T21:01:00+02:00",
        decision_source_path="output/r19-current-partial-closure.json",
    )
    decided_row = next(row for row in decided["rows"] if row["orderbook_id"] == "9003")
    cumulative_count = sum(
        len(lot.get("terminal_closure_decisions", []))
        for lot in decided_row["sale_lots"]
    )

    assert decided_row["remaining_open_quantity"] == 79
    assert cumulative_count == 2
    assert decided_row["mixed_lot_resolution"]["terminal_closure_count"] == cumulative_count

    apply_terminal_decisions_to_dynamic_rows(dynamic["rows"], decided)
    assert dynamic_row["mixed_lot_resolution"] == decided_row["mixed_lot_resolution"]

    follow_up = copy.deepcopy(decisions)
    follow_up_row = follow_up["rows"][0]
    follow_up_row.update({
        "decision_id": "r19-follow-up-same-lot-closure",
        "decision_at": "2026-08-28T21:02:00+02:00",
        "last_revalidated_at": "2026-08-28T21:02:00+02:00",
        "decision_basis": "Close the exact remaining half after a fresh, separately identified review.",
    })
    follow_up_row["sale_lot_closures"] = [{
        "closure_id": "r19-follow-up-same-lot-closure-id",
        "sale_lot_id": open_lot["sale_lot_id"],
        "sale_transaction_id": open_lot["sale_transaction_id"],
        "sale_timestamp": open_lot["sale_timestamp"],
        "remaining_open_quantity_to_close": 79,
    }]

    fully_decided = apply_terminal_decisions_to_remediation(
        decided,
        follow_up,
        generated_at="2026-08-28T21:03:00+02:00",
        decision_source_path="output/r19-follow-up-same-lot-closure.json",
    )
    fully_decided_row = next(
        row for row in fully_decided["rows"] if row["orderbook_id"] == "9003"
    )
    decided_open_lot = next(
        lot
        for lot in fully_decided_row["sale_lots"]
        if lot["sale_lot_id"] == open_lot["sale_lot_id"]
    )
    all_closure_ids = [
        closure["decision_id"]
        for lot in fully_decided_row["sale_lots"]
        for closure in lot.get("terminal_closure_decisions", [])
    ]

    assert fully_decided_row["remaining_open_quantity"] == 0
    assert fully_decided_row["state"] == "EXPLICIT_NO_REENTRY_CURRENT_THESIS"
    assert decided_open_lot["closed_no_reentry_quantity"] == 158
    assert len(decided_open_lot["terminal_closure_decisions"]) == 2
    assert fully_decided_row.get("partial_terminal_decisions", []) == []
    assert fully_decided_row["no_reentry_decision"]["sale_lot_decision_ids"] == all_closure_ids
    assert fully_decided_row["mixed_lot_resolution"]["terminal_closure_count"] == 3
    validation_errors = validate_sold_marker_remediation(fully_decided)
    assert not any("requires one exact terminal closure" in error for error in validation_errors)
    sequential_parity_errors = [
        error
        for error in validation_errors
        if any(
            marker in error
            for marker in (
                "recovered-before-decision quantity does not match prior allocations",
                "terminal decision remaining quantity does not reconcile",
                "terminal decision residual differs from the current sale lot",
            )
        )
    ]
    assert sequential_parity_errors == []

    invalid_sequence = copy.deepcopy(fully_decided)
    invalid_lot = next(
        lot
        for row in invalid_sequence["rows"]
        if row["orderbook_id"] == "9003"
        for lot in row["sale_lots"]
        if lot["sale_lot_id"] == open_lot["sale_lot_id"]
    )
    invalid_lot["terminal_closure_decisions"][1][
        "recovered_before_decision_quantity"
    ] -= 79
    invalid_errors = validate_sold_marker_remediation(invalid_sequence)
    assert any(
        "recovered-before-decision quantity does not match prior allocations" in error
        for error in invalid_errors
    )

    repeated = apply_terminal_decisions_to_remediation(
        fully_decided,
        follow_up,
        generated_at="2026-08-28T21:03:00+02:00",
        decision_source_path="output/r19-follow-up-same-lot-closure.json",
    )
    assert repeated == fully_decided


def test_r19_reallocates_fill_attributes_full_stop_and_preserves_exact_residual():
    dynamic, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    dynamic_row = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9003")
    first_lot = recovery["sale_lots"][0]
    second_lot = {
        "sale_lot_id": "primary-100001-9003-2026-08-15-lot-2",
        "sale_transaction_id": "raw-sell-primary-100001-9003-2026-08-15-2",
        "sale_timestamp": "2026-08-15T00:00:00+02:00",
        "sold_quantity": 20,
        "qualifying_filled_quantity": 0,
        "active_recovery_quantity": 0,
        "closed_no_reentry_quantity": 0,
        "remaining_open_quantity": 20,
        "state": "OPEN_UNRECOVERED",
    }
    recovery["sale_lots"].append(second_lot)
    recovery.update({
        "sale_date": "2026-08-15",
        "sold_quantity": 336,
        "raw_sale_transaction_count": 2,
        "raw_sale_quantity_total": 336,
        "remaining_open_quantity": 178,
        "unattributed_active_buy_quantity": 2,
        "unattributed_active_buy_inventory": [
            {"stop_loss_id": "stop-r19-voice", "quantity": 2, "evidence": "Reviewed exact stop."}
        ],
    })
    remediation["summary"].update({
        "modeled_sale_lots": 6,
        "multi_sale_recovery_cycle_rows": 1,
        "remaining_open_quantity_across_material_rows": 291,
    })
    for row in remediation["rows"]:
        row["non_recovery_buy_inventory"] = []
        row["non_recovery_buy_quantity"] = 0
        row["normalized_sale_quantity_total"] = row["sold_quantity"]
        row["raw_sale_quantity_total"] = row["sold_quantity"]
        for allocation in row["qualifying_fill_allocations"]:
            allocation["raw_source_quantity"] = allocation["source_quantity"]
            allocation["quantity_normalization_factor"] = 1
        for lot in row["sale_lots"]:
            lot["raw_sold_quantity"] = lot["sold_quantity"]
            lot["quantity_normalization_factor"] = 1
    existing_terminal = next(
        row for row in remediation["rows"] if row["orderbook_id"] == "9005"
    )["no_reentry_decision"]
    existing_terminal["last_revalidated_at"] = "2026-08-27T18:00:00+02:00"
    existing_terminal["expires_at"] = "2026-09-09T18:00:00+02:00"
    dynamic_terminal = next(
        row for row in dynamic["rows"] if row["orderbook_id"] == "9005"
    )["no_reentry_decision"]
    dynamic_terminal.update(copy.deepcopy(existing_terminal))
    dynamic_row.update({
        "active_buy_volume": 2,
        "target_rebuild_quantity": 178,
        "latest_recent_sale_date": "2026-08-15",
        "sale_lot_ids": [first_lot["sale_lot_id"], second_lot["sale_lot_id"]],
        "unattributed_active_buy_quantity": 2,
    })

    source_allocation = recovery["qualifying_fill_allocations"][0]
    source_allocation["buy_timestamp"] = "2026-08-16T12:00:00+02:00"
    decisions = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 2,
        "generated_at": "2026-08-27T18:05:00+02:00",
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "instrument": "Synthetic Voice Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "r19-primary-soundhound-mixed-lot",
            "decision_at": "2026-08-27T18:00:00+02:00",
            "last_revalidated_at": "2026-08-27T18:05:00+02:00",
            "expires_at": "2026-09-09T18:05:00+02:00",
            "decision_basis": "Exact chronology assigns current recovery to the latest sold slice.",
            "thesis_evidence": "The current holding remains intentional while only the latest residual is reviewable.",
            "event_evidence": "Current issuer evidence does not revive the stale earlier residual.",
            "technical_evidence": "The latest slice retains a stock-specific reclaim gate.",
            "path_evidence": "Every immutable lot and the complete authenticated path were reviewed.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": dynamic_row["live_holding"],
            "qualifying_fill_reallocations": [{
                "reallocation_id": "r19-fill-soundhound-latest",
                "buy_transaction_id": source_allocation["buy_transaction_id"],
                "source_allocation_id": source_allocation["allocation_id"],
                "source_sale_lot_id": first_lot["sale_lot_id"],
                "target_sale_lot_id": second_lot["sale_lot_id"],
                "quantity": 2,
            }],
            "active_recovery_allocations": [{
                "allocation_id": "r19-active-soundhound-latest",
                "stop_loss_id": "stop-r19-voice",
                "source_quantity": 2,
                "sale_lot_id": second_lot["sale_lot_id"],
                "quantity": 2,
                "strategy_intent": "SOLD_SLICE_RECOVERY",
                "strategy_reason": "Attribute the exact current stop to the latest reviewed sold slice.",
            }],
            "sale_lot_closures": [{
                "closure_id": "r19-close-soundhound-stale-lot",
                "sale_lot_id": first_lot["sale_lot_id"],
                "sale_transaction_id": first_lot["sale_transaction_id"],
                "sale_timestamp": first_lot["sale_timestamp"],
                "remaining_open_quantity_to_close": 160,
            }],
        }],
    }

    decided = apply_terminal_decisions_to_remediation(
        remediation,
        decisions,
        generated_at="2026-08-27T18:06:00+02:00",
        decision_source_path="output/PORTFOLIO_R19_MIXED_LOT_DECISIONS_test.json",
    )
    decided_row = next(row for row in decided["rows"] if row["orderbook_id"] == "9003")
    decided_lots = {lot["sale_lot_id"]: lot for lot in decided_row["sale_lots"]}
    assert decided_row["later_filled_quantity"] == 158
    assert decided_row["sale_attributed_active_buy_quantity"] == 2
    assert decided_row["unattributed_active_buy_quantity"] == 0
    assert decided_row["closed_no_reentry_quantity"] == 160
    assert decided_row["remaining_open_quantity"] == 16
    assert decided_lots[first_lot["sale_lot_id"]]["remaining_open_quantity"] == 0
    assert decided_lots[second_lot["sale_lot_id"]]["remaining_open_quantity"] == 16

    path_rows = []
    for row in remediation["rows"]:
        open_lots = [lot for lot in row["sale_lots"] if lot["remaining_open_quantity"] > 0]
        if not open_lots:
            continue
        exact_lots = []
        for index, lot in enumerate(open_lots):
            crossed = row["orderbook_id"] in {"9001", "9002"} or (
                row["orderbook_id"] == "9003" and index == 0
            )
            exact_lots.append({
                "sale_lot_id": lot["sale_transaction_id"],
                "sale_transaction_id": lot["sale_transaction_id"],
                "sale_date": lot["sale_timestamp"][:10],
                "remaining_open_quantity": lot["remaining_open_quantity"],
                "comparable_sale_marker": 105.0,
                "maximum_drop_below_marker_percent": 12.5 if crossed else 5.0,
                "crossed_8pct_review_alarm": crossed,
            })
        quantity = sum(lot["remaining_open_quantity"] for lot in exact_lots)
        crossed_lots = sum(lot["crossed_8pct_review_alarm"] for lot in exact_lots)
        path_row = r17_path_row(
            tenant_session_id=row["tenant_session_id"],
            account_id=row["account_id"],
            orderbook_id=row["orderbook_id"],
            instrument=row["instrument"],
            quantity=quantity,
            crossed=crossed_lots > 0,
        )
        path_row.update({
            "remaining_open_lot_count": len(exact_lots),
            "maximum_open_lot_drop_percent": max(
                lot["maximum_drop_below_marker_percent"] for lot in exact_lots
            ),
            "open_lots_crossing_8pct_alarm": crossed_lots,
            "active_buy_quantity": sum(
                int(row.get(field, 0) or 0)
                for field in (
                    "sale_attributed_active_buy_quantity",
                    "pre_sale_active_buy_quantity",
                    "unattributed_active_buy_quantity",
                )
            ),
            "sale_attributed_active_buy_quantity": row["sale_attributed_active_buy_quantity"],
            "exact_lots": exact_lots,
        })
        path_rows.append(path_row)
    original_path = r17_path_payload(path_rows)
    original_path["generated_at"] = "2026-08-27T18:04:00+02:00"
    filtered_path = filter_path_evidence_to_open_remediation(
        original_path,
        decided,
        generated_at="2026-08-27T18:06:00+02:00",
        source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_input.json",
        decision_source_path="output/PORTFOLIO_R19_MIXED_LOT_DECISIONS_test.json",
    )
    filtered_soundhound = next(
        row for row in filtered_path["rows"] if row["orderbook_id"] == "9003"
    )
    assert filtered_soundhound["remaining_open_quantity"] == 16
    assert filtered_soundhound["remaining_open_lot_count"] == 1
    assert filtered_soundhound["sale_attributed_active_buy_quantity"] == 2
    assert filtered_soundhound["crossed_8pct_review_alarm"] is False
    assert validate_r17_open_path_evidence(filtered_path) == []

    stale_context = {
        "instrument": "Synthetic Voice Co",
        "coverage_reason": "Synthetic Voice Co had an older crossed lot.",
        "exact_next_gate": "Repair the older crossed lot.",
        "remaining_open_quantity": 178,
        "remaining_open_lot_count": 2,
        "maximum_open_lot_drop_percent": 12.5,
        "current_drop_below_weighted_marker_percent": 10.0,
    }
    dynamic_row["instrument_specific_path_context"] = copy.deepcopy(stale_context)
    dynamic_row.setdefault("economic_resolution", {})[
        "instrument_specific_path_context"
    ] = copy.deepcopy(stale_context)
    apply_terminal_decisions_to_dynamic_rows(dynamic["rows"], decided)
    assert dynamic_row["target_rebuild_quantity"] == 16
    assert dynamic_row["sale_attributed_active_buy_quantity"] == 2
    assert dynamic_row["unattributed_active_buy_quantity"] == 0
    assert dynamic_row["low_exposure_decision"] != "EXIT_OR_NO_REENTRY_REVIEW"
    assert "instrument_specific_path_context" not in dynamic_row
    assert "instrument_specific_path_context" not in dynamic_row["economic_resolution"]

    isolated_dynamic = copy.deepcopy(dynamic)
    isolated_dynamic["rows"] = [
        row for row in isolated_dynamic["rows"] if row["orderbook_id"] == "9003"
    ]
    isolated_decided = copy.deepcopy(decided)
    isolated_decided["rows"] = [
        row for row in isolated_decided["rows"] if row["orderbook_id"] == "9003"
    ]
    isolated_path = r17_path_payload([copy.deepcopy(filtered_soundhound)])
    isolated_path["generated_at"] = filtered_path["generated_at"]
    isolated_soundhound = isolated_dynamic["rows"][0]
    isolated_soundhound["instrument_specific_path_context"] = copy.deepcopy(stale_context)
    isolated_soundhound.setdefault("economic_resolution", {})[
        "instrument_specific_path_context"
    ] = copy.deepcopy(stale_context)

    enriched = enrich_payload(
        isolated_dynamic,
        {"updated_at": "2026-08-27T18:06:00+02:00", "accounts": {}},
        generated_at="2026-08-27T18:07:00+02:00",
        source_path="output/PORTFOLIO_BUYBACK_LIVE_COVERAGE_input.json",
        path_evidence=isolated_path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_filtered.json",
        remediation_payload=isolated_decided,
    )
    enriched_soundhound = next(
        row for row in enriched["rows"] if row["orderbook_id"] == "9003"
    )
    assert enriched["schema_version"] == 9
    assert enriched_soundhound["full_path_evidence"]["crossed_8pct_review_alarm"] is False
    assert "instrument_specific_path_context" not in enriched_soundhound
    assert "instrument_specific_path_context" not in enriched_soundhound["economic_resolution"]

    stale = copy.deepcopy(enriched)
    stale_soundhound = next(row for row in stale["rows"] if row["orderbook_id"] == "9003")
    stale_soundhound["instrument_specific_path_context"] = copy.deepcopy(stale_context)
    stale_soundhound["economic_resolution"]["instrument_specific_path_context"] = copy.deepcopy(
        stale_context
    )
    errors = validate_dynamic_live_coverage(stale)
    assert any("noncrossed complete path retains stale" in error for error in errors)
    assert any("noncrossed economic resolution retains stale" in error for error in errors)


def test_r31_merges_into_existing_target_allocation_and_is_idempotent():
    _, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    first_lot = recovery["sale_lots"][0]
    second_lot = {
        "sale_lot_id": "primary-100001-9003-2026-08-15-lot-2",
        "sale_transaction_id": "raw-sell-primary-100001-9003-2026-08-15-2",
        "sale_timestamp": "2026-08-15T00:00:00+02:00",
        "sold_quantity": 20,
        "qualifying_filled_quantity": 3,
        "active_recovery_quantity": 0,
        "closed_no_reentry_quantity": 0,
        "remaining_open_quantity": 17,
        "state": "PARTIALLY_RECOVERED_OPEN",
    }
    recovery["sale_lots"].append(second_lot)
    source = recovery["qualifying_fill_allocations"][0]
    source.update({
        "source_quantity": 161,
        "buy_timestamp": "2026-08-16T12:00:00+02:00",
    })
    target = copy.deepcopy(source)
    target.update({
        "allocation_id": "existing-target-allocation",
        "sale_lot_id": second_lot["sale_lot_id"],
        "quantity": 3,
    })
    recovery["qualifying_fill_allocations"].append(target)
    recovery.update({
        "sale_date": "2026-08-15",
        "sold_quantity": 336,
        "raw_sale_transaction_count": 2,
        "raw_sale_quantity_total": 336,
        "later_filled_quantity": 161,
        "remaining_open_quantity": 175,
    })
    first_lot.update({
        "qualifying_filled_quantity": 158,
        "remaining_open_quantity": 158,
    })
    decisions = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 3,
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "instrument": "Synthetic Voice Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "r31-existing-target-merge",
            "decision_at": "2026-08-28T18:00:00+02:00",
            "last_revalidated_at": "2026-08-28T18:05:00+02:00",
            "expires_at": "2026-09-10T18:05:00+02:00",
            "decision_basis": "Merge exact fill quantity into its existing later-lot allocation.",
            "thesis_evidence": "The current exposure intent remains independent.",
            "event_evidence": "Current issuer evidence was reviewed.",
            "technical_evidence": "The exact lot chronology controls attribution.",
            "path_evidence": "The complete authenticated multi-sale path was reviewed.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": 1,
            "qualifying_fill_reallocations": [{
                "reallocation_id": "r31-merge-six",
                "buy_transaction_id": source["buy_transaction_id"],
                "source_allocation_id": source["allocation_id"],
                "source_sale_lot_id": first_lot["sale_lot_id"],
                "target_sale_lot_id": second_lot["sale_lot_id"],
                "target_allocation_id": target["allocation_id"],
                "target_quantity_before": 3,
                "target_quantity_after": 9,
                "quantity": 6,
            }],
            "active_recovery_allocations": [],
            "sale_lot_closures": [],
        }],
    }

    decided = apply_terminal_decisions_to_remediation(
        remediation,
        decisions,
        generated_at="2026-08-28T18:06:00+02:00",
        decision_source_path="output/r31-existing-target.json",
    )
    decided_row = next(row for row in decided["rows"] if row["orderbook_id"] == "9003")
    allocations = decided_row["qualifying_fill_allocations"]
    decided_source = next(row for row in allocations if row["allocation_id"] == source["allocation_id"])
    decided_target = next(row for row in allocations if row["allocation_id"] == target["allocation_id"])

    assert decided_source["quantity"] == 152
    assert decided_target["quantity"] == 9
    assert decided_target["reviewed_reallocation_ids"] == ["r31-merge-six"]
    assert decided_row["remaining_open_quantity"] == 175
    assert decided_row["mixed_lot_resolution"]["schema_version"] == 3
    assert len({
        (row["buy_transaction_id"], row["sale_lot_id"])
        for row in allocations
    }) == len(allocations)

    repeated = apply_terminal_decisions_to_remediation(
        decided,
        decisions,
        generated_at="2026-08-28T18:06:00+02:00",
        decision_source_path="output/r31-existing-target.json",
    )
    assert repeated == decided

    tampered = copy.deepcopy(decided)
    tampered_row = next(row for row in tampered["rows"] if row["orderbook_id"] == "9003")
    next(
        row
        for row in tampered_row["qualifying_fill_allocations"]
        if row["allocation_id"] == target["allocation_id"]
    )["quantity"] = 8
    with pytest.raises(ValueError, match="only partially applied"):
        apply_terminal_decisions_to_remediation(
            tampered,
            decisions,
            generated_at="2026-08-28T18:06:00+02:00",
            decision_source_path="output/r31-existing-target.json",
        )


def test_r31_terminal_decision_renewal_is_exact_and_idempotent():
    dynamic, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9005")
    dynamic_row = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9005")
    prior = recovery["no_reentry_decision"]
    lot_decision = recovery["sale_lots"][0]["no_reentry_decision"]
    decisions = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 3,
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "secondary",
            "account_id": "200002",
            "orderbook_id": "9005",
            "instrument": "Synthetic Exchange Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "secondary-coinbase-r31-renewed-no-reentry",
            "decision_at": "2026-08-28T18:30:00+02:00",
            "last_revalidated_at": "2026-08-28T18:30:00+02:00",
            "expires_at": "2026-09-10T18:30:00+02:00",
            "decision_basis": "Fresh evidence revalidates the exact already-closed sold slice.",
            "thesis_evidence": "The current marker exposure remains intentional and independent.",
            "event_evidence": "No newer event evidence reverses the reviewed terminal decision.",
            "technical_evidence": "Current technical evidence does not promote a rebuild.",
            "path_evidence": "The complete authenticated path and every exact closed lot were rechecked.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": dynamic_row["live_holding"],
            "qualifying_fill_reallocations": [],
            "active_recovery_allocations": [],
            "sale_lot_closures": [],
            "terminal_decision_renewal": {
                "renewal_id": "secondary-coinbase-r31-renewal-20260828",
                "prior_decision_id": prior["decision_id"],
                "closed_quantity": recovery["closed_no_reentry_quantity"],
                "sale_lot_decision_ids": [lot_decision["decision_id"]],
            },
        }],
    }

    decided = apply_terminal_decisions_to_remediation(
        remediation,
        decisions,
        generated_at="2026-08-28T18:31:00+02:00",
        decision_source_path="output/r31-terminal-renewal.json",
    )
    decided_row = next(row for row in decided["rows"] if row["orderbook_id"] == "9005")
    renewed_lot = decided_row["sale_lots"][0]["no_reentry_decision"]

    assert decided_row["remaining_open_quantity"] == 0
    assert decided_row["closed_no_reentry_quantity"] == 16
    assert decided_row["no_reentry_decision"]["decision_id"] == decisions["rows"][0]["decision_id"]
    assert renewed_lot["decision_id"] == lot_decision["decision_id"]
    assert renewed_lot["parent_decision_id"] == decisions["rows"][0]["decision_id"]
    assert renewed_lot["expires_at"] == "2026-09-10T18:30:00+02:00"

    apply_terminal_decisions_to_dynamic_rows(dynamic["rows"], decided)
    assert dynamic_row["no_reentry_decision"] == decided_row["no_reentry_decision"]
    assert dynamic_row["mixed_lot_resolution"] == decided_row["mixed_lot_resolution"]

    repeated = apply_terminal_decisions_to_remediation(
        decided,
        decisions,
        generated_at="2026-08-28T18:31:00+02:00",
        decision_source_path="output/r31-terminal-renewal.json",
    )
    assert repeated == decided

    tampered = copy.deepcopy(decided)
    tampered_row = next(row for row in tampered["rows"] if row["orderbook_id"] == "9005")
    tampered_row["sale_lots"][0]["no_reentry_decision"]["expires_at"] = (
        "2026-09-09T18:30:00+02:00"
    )
    with pytest.raises(ValueError, match="only partially applied"):
        apply_terminal_decisions_to_remediation(
            tampered,
            decisions,
            generated_at="2026-08-28T18:31:00+02:00",
            decision_source_path="output/r31-terminal-renewal.json",
        )


def test_r19_active_only_attribution_canonicalizes_empty_partial_decisions():
    dynamic, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9004")
    dynamic_row = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9004")
    lot = recovery["sale_lots"][0]
    recovery["unattributed_active_buy_quantity"] = 1
    recovery["unattributed_active_buy_inventory"] = [
        {"stop_loss_id": "stop-r19-processor-extra", "quantity": 1, "evidence": "Reviewed exact stop."}
    ]
    dynamic_row.update({
        "active_buy_volume": 4,
        "sale_attributed_active_buy_quantity": 3,
        "unattributed_active_buy_quantity": 1,
    })
    decisions = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 2,
        "generated_at": "2026-08-27T18:05:00+02:00",
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9004",
            "instrument": "Synthetic Processor Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "r19-primary-processor-active-attribution",
            "decision_at": "2026-08-27T18:00:00+02:00",
            "last_revalidated_at": "2026-08-27T18:05:00+02:00",
            "expires_at": "2026-09-09T18:05:00+02:00",
            "decision_basis": "Exact stop metadata identifies the same-account sold slice.",
            "thesis_evidence": "The active recovery remains review inventory, not position intent.",
            "event_evidence": "Current event evidence does not alter the source attribution.",
            "technical_evidence": "The exact stop remains at its reviewed technical gate.",
            "path_evidence": "The complete authenticated sale-lot chronology was reviewed.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": dynamic_row["live_holding"],
            "qualifying_fill_reallocations": [],
            "active_recovery_allocations": [{
                "allocation_id": "r19-active-processor-extra",
                "stop_loss_id": "stop-r19-processor-extra",
                "source_quantity": 1,
                "sale_lot_id": lot["sale_lot_id"],
                "quantity": 1,
                "strategy_intent": "SOLD_SLICE_RECOVERY",
                "strategy_reason": "Attribute this exact stop to the reviewed synthetic processor sale lot.",
            }],
            "sale_lot_closures": [],
        }],
    }

    decided = apply_terminal_decisions_to_remediation(
        remediation,
        decisions,
        generated_at="2026-08-27T18:06:00+02:00",
        decision_source_path="output/PORTFOLIO_R19_MIXED_LOT_DECISIONS_test.json",
    )
    decided_row = next(row for row in decided["rows"] if row["orderbook_id"] == "9004")
    assert decided_row["state"] == "PARTIAL_SOLD_SLICE_RECOVERY_ATTRIBUTED"
    assert decided_row["remaining_open_quantity"] == 3
    assert decided_row["partial_terminal_decisions"] == []

    apply_terminal_decisions_to_dynamic_rows(dynamic["rows"], decided)
    assert dynamic_row["partial_terminal_decisions"] == []
    assert dynamic_row["target_rebuild_quantity"] == 3
    assert dynamic_row["low_exposure_decision"] == "INTENTIONAL_MARKER_OR_CORE_HOLD"


def test_r19_full_active_recovery_coverage_does_not_overwrite_current_exposure_intent():
    dynamic, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    dynamic_row = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9003")
    lot = recovery["sale_lots"][0]
    remaining = recovery["remaining_open_quantity"]
    recovery["unattributed_active_buy_quantity"] = remaining
    recovery["unattributed_active_buy_inventory"] = [{
        "stop_loss_id": "stop-r19-voice-full",
        "quantity": remaining,
        "evidence": "Reviewed exact full-remainder stop.",
    }]
    dynamic_row.update({
        "active_buy_volume": remaining,
        "sale_attributed_active_buy_quantity": 0,
        "unattributed_active_buy_quantity": remaining,
        "economic_resolution": {
            "next_review": "Revalidate the current position after the active recovery row fills."
        },
    })
    decisions = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 2,
        "generated_at": "2026-08-27T18:05:00+02:00",
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "instrument": "Synthetic Voice Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "r19-primary-soundhound-full-active",
            "decision_at": "2026-08-27T18:00:00+02:00",
            "last_revalidated_at": "2026-08-27T18:05:00+02:00",
            "expires_at": "2026-09-09T18:05:00+02:00",
            "decision_basis": "Exact stop metadata covers the full unresolved sold remainder.",
            "thesis_evidence": "Recovery coverage does not independently decide current position intent.",
            "event_evidence": "Current event evidence was reviewed without changing attribution.",
            "technical_evidence": "The exact active row retains its reviewed technical gate.",
            "path_evidence": "The complete authenticated sale-lot chronology was reviewed.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": dynamic_row["live_holding"],
            "qualifying_fill_reallocations": [],
            "active_recovery_allocations": [{
                "allocation_id": "r19-active-soundhound-full",
                "stop_loss_id": "stop-r19-voice-full",
                "source_quantity": remaining,
                "sale_lot_id": lot["sale_lot_id"],
                "quantity": remaining,
                "strategy_intent": "SOLD_SLICE_RECOVERY",
                "strategy_reason": "Attribute the exact full-remainder stop to the reviewed sale lot.",
            }],
            "sale_lot_closures": [],
        }],
    }

    decided = apply_terminal_decisions_to_remediation(
        remediation,
        decisions,
        generated_at="2026-08-27T18:06:00+02:00",
        decision_source_path="output/PORTFOLIO_R19_MIXED_LOT_DECISIONS_test.json",
    )
    decided_row = next(row for row in decided["rows"] if row["orderbook_id"] == "9003")
    assert decided_row["state"] == "FULL_SOLD_SLICE_RECOVERY_COVERED"
    assert decided_row["remaining_open_quantity"] == 0
    assert decided_row["partial_terminal_decisions"] == []

    apply_terminal_decisions_to_dynamic_rows(dynamic["rows"], decided)
    assert dynamic_row["buyback_coverage_state"] == "LEDGER_ONLY"
    assert dynamic_row["low_exposure_decision"] == "INTENTIONAL_MARKER_OR_CORE_HOLD"
    assert dynamic_row["target_rebuild_quantity"] is None
    assert dynamic_row["partial_terminal_decisions"] == []
    assert "no sold-slice remainder is open" in dynamic_row["coverage_reason"]
    assert "unresolved" not in dynamic_row["coverage_reason"]
    assert dynamic_row["exact_next_gate"] == dynamic_row["economic_resolution"]["next_review"]

    reconciliation = sold_marker_dynamic_reconciliation_rows(dynamic, decided)
    exact = next(row for row in reconciliation if row["orderbook_id"] == "9003")
    assert exact["dynamic_partial_terminal_decisions"] == exact["recovery_partial_terminal_decisions"]
    gaps = sold_marker_governance_gap_rows(reconciliation)
    assert "9003" not in {row.get("orderbook_id") for row in gaps}


def test_r19_rejects_partial_stop_attribution_and_terminal_overclosure():
    _, remediation = sold_marker_reconciled_payloads()
    recovery = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    lot = recovery["sale_lots"][0]
    recovery["unattributed_active_buy_quantity"] = 2
    recovery["unattributed_active_buy_inventory"] = [
        {"stop_loss_id": "stop-r19", "quantity": 2, "evidence": "Exact current source."}
    ]
    decision = {
        "artifact": "PORTFOLIO_R17_TERMINAL_DECISIONS",
        "schema_version": 2,
        "authority": "LOCAL_REVIEW_ONLY",
        "broker_mutation": False,
        "trade_authority": False,
        "rows": [{
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "9003",
            "instrument": "Synthetic Voice Co",
            "recovery_cycle_id": recovery["recovery_cycle_id"],
            "decision_id": "r19-invalid",
            "decision_at": "2026-08-27T18:00:00+02:00",
            "last_revalidated_at": "2026-08-27T18:01:00+02:00",
            "expires_at": "2026-09-09T18:01:00+02:00",
            "decision_basis": "Reviewed exact source.",
            "thesis_evidence": "Reviewed thesis.",
            "event_evidence": "Reviewed event evidence.",
            "technical_evidence": "Reviewed technical evidence.",
            "path_evidence": "Reviewed complete path.",
            "newer_evidence_reviewed": True,
            "contradiction_status": "NONE",
            "current_holding": 1,
            "qualifying_fill_reallocations": [],
            "active_recovery_allocations": [{
                "allocation_id": "r19-partial-stop",
                "stop_loss_id": "stop-r19",
                "source_quantity": 2,
                "sale_lot_id": lot["sale_lot_id"],
                "quantity": 1,
                "strategy_intent": "SOLD_SLICE_RECOVERY",
                "strategy_reason": "Invalid partial attribution used for regression coverage.",
            }],
            "sale_lot_closures": [{
                "closure_id": "r19-overclose",
                "sale_lot_id": lot["sale_lot_id"],
                "sale_transaction_id": lot["sale_transaction_id"],
                "sale_timestamp": lot["sale_timestamp"],
                "remaining_open_quantity_to_close": lot["remaining_open_quantity"] + 1,
            }],
        }],
    }

    with pytest.raises(ValueError, match="not fully attributed"):
        apply_terminal_decisions_to_remediation(
            remediation,
            decision,
            generated_at="2026-08-27T18:02:00+02:00",
            decision_source_path="output/invalid.json",
        )

    overclose = copy.deepcopy(decision)
    overclose["rows"][0]["active_recovery_allocations"][0]["quantity"] = 2
    with pytest.raises(ValueError, match="overcloses"):
        apply_terminal_decisions_to_remediation(
            remediation,
            overclose,
            generated_at="2026-08-27T18:02:00+02:00",
            decision_source_path="output/invalid.json",
        )


def test_schema5_validator_rejects_erased_crossing_and_summary_drift():
    payload, registry, path = schema5_inputs()
    result = enrich_payload(
        payload,
        registry,
        generated_at="2026-08-26T18:00:00+02:00",
        source_path="output/input.json",
        path_evidence=path,
        path_source_path="output/PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE_20260826_1754.json",
    )
    alpha = next(row for row in result["rows"] if row["orderbook_id"] == "1001")
    alpha["buyback_coverage_state"] = "LADDER_GAP"
    result["summary"]["buyback_coverage_state_counts"].update({
        "REPAIR_REQUIRED": 0,
        "LADDER_GAP": 2,
    })
    result["summary"]["repair_required_missed_path_rows"] = 0

    errors = validate_dynamic_live_coverage(result)

    assert any("crossed ordinary sold cycle is not REPAIR_REQUIRED" in error for error in errors)
    assert "dynamic missed-path repair count mismatch" in errors


def test_dynamic_buyback_validator_rejects_count_drift():
    payload = dynamic_buyback_payload()
    payload["summary"]["primary_rows"] = 18

    errors = validate_dynamic_live_coverage(payload)

    assert "dynamic summary Account A count mismatch" in errors


def test_dynamic_buyback_validator_rejects_market_band_that_contradicts_live_value():
    payload = dynamic_buyback_payload()
    payload["rows"][0]["live_market_value_sek"] = 25000.0

    errors = validate_dynamic_live_coverage(payload)

    assert any("market-value band contradicts live SEK value" in error for error in errors)


def test_dynamic_buyback_validator_rejects_cross_instrument_percentage_copy():
    payload = dynamic_buyback_payload()
    copied = copy.deepcopy(payload["rows"][0])
    copied.update({
        "tenant_session_id": "secondary",
        "account_id": "200002",
        "account_label": "Account B",
        "instrument": "Example Delta",
        "orderbook_id": "1004",
    })
    payload["rows"].append(copied)
    payload["summary"].update({
        "exact_account_rows": 4,
        "secondary_rows": 2,
        "current_one_share_rows": 2,
        "below_20000_sek_rows": 3,
        "percentage_ladders_with_supported_stages": 2,
    })
    payload["summary"]["buyback_coverage_state_counts"]["LADDER_ACTIVE"] = 2
    payload["summary"]["low_exposure_decision_counts"]["BUILD_REVIEW"] = 2

    errors = validate_dynamic_live_coverage(payload)

    assert any("duplicated across different instruments" in error for error in errors)


def test_dynamic_buyback_selector_ignores_legacy_recheck_names():
    path = latest_dynamic_coverage_path()

    assert DYNAMIC_LIVE_GLOB == "PORTFOLIO_BUYBACK_LIVE_COVERAGE_[0-9]*.json"
    assert path is not None
    assert "RECHECK" not in path.name


@pytest.mark.parametrize("module", [buyback_verifier, goal_enricher])
def test_full_dynamic_mirror_selector_matches_selected_canonical(
    monkeypatch,
    tmp_path,
    module,
):
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(module, "ROOT", tmp_path)

    selected_canonical = full_history_payload()
    other_canonical = copy.deepcopy(selected_canonical)
    other_canonical["generated_at"] = "2026-10-07T01:00:00+02:00"
    _rehash_full_history(other_canonical)
    selected_sha256 = _canonical_json_sha256(selected_canonical)

    older_match = output / "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_20261001.json"
    newest_match = output / "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_20261002.json"
    newest_mismatch = output / "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_20261003.json"
    malformed_newest = output / "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR_20261004.json"
    older_match.write_text(
        json.dumps(full_dynamic_mirror(selected_canonical)),
        encoding="utf-8",
    )
    newest_match.write_text(
        json.dumps(full_dynamic_mirror(selected_canonical)),
        encoding="utf-8",
    )
    newest_mismatch.write_text(
        json.dumps(full_dynamic_mirror(other_canonical)),
        encoding="utf-8",
    )
    malformed_newest.write_text("[]", encoding="utf-8")

    assert module.latest_full_dynamic_governance_mirror_path(
        selected_sha256
    ) == newest_match
    assert module.latest_full_dynamic_governance_mirror_path("0" * 64) is None


def test_sold_marker_recovery_accepts_exact_full_path_reconciliation():
    dynamic, remediation = sold_marker_reconciled_payloads()

    assert validate_sold_marker_remediation(remediation) == []
    assert validate_dynamic_against_sold_marker_recovery(dynamic, remediation) == []


def test_sold_marker_universe_keeps_full_path_and_modeled_outside_rows_distinct():
    _, remediation = sold_marker_reconciled_payloads()
    full_path_rows = [
        {
            "tenant_session_id": row["tenant_session_id"],
            "account_id": row["account_id"],
            "orderbook_id": row["orderbook_id"],
        }
        for row in remediation["rows"]
    ]
    full_path_rows.extend([
        {"tenant_session_id": "primary", "account_id": "100001", "orderbook_id": "extra-primary"},
        {"tenant_session_id": "secondary", "account_id": "200002", "orderbook_id": "extra-secondary"},
    ])
    full_path = {
        "summary": {"exact_account_rows": len(full_path_rows)},
        "rows": full_path_rows,
    }
    remediation["summary"]["exact_account_rows_with_prior_same_account_sales"] = 7
    remediation["summary"]["unmodeled_prior_sale_identity_count"] = 2
    remediation["summary"]["multi_sale_governance_complete"] = False
    remediation["source_universe"] = {
        "full_path_identity_count": 7,
        "modeled_outside_full_path_identity_count": 0,
        "combined_prior_sale_identity_count": 7,
    }

    assert validate_sold_marker_universe_against_full_path(remediation, full_path) == []

    remediation["summary"]["exact_account_rows_with_prior_same_account_sales"] = 5
    remediation["summary"]["unmodeled_prior_sale_identity_count"] = 0
    remediation["source_universe"]["combined_prior_sale_identity_count"] = 5
    errors = validate_sold_marker_universe_against_full_path(remediation, full_path)

    assert any("omits full-path" in error for error in errors)
    assert any("unmodeled count" in error for error in errors)


def test_sold_marker_remediation_preserves_every_worklist_sale_and_buy_source():
    _, remediation = sold_marker_reconciled_payloads()
    rows = []
    for recovery in remediation["rows"]:
        candidate_sources = []
        allocated_ids = set()
        for allocation in recovery["qualifying_fill_allocations"]:
            source_id = allocation["buy_transaction_id"]
            if source_id in allocated_ids:
                continue
            allocated_ids.add(source_id)
            candidate_sources.append({
                "buy_transaction_id": source_id,
                "buy_timestamp": allocation["buy_timestamp"],
                "bought_quantity": allocation["source_quantity"],
            })
        candidate_sources.extend({
            "buy_transaction_id": item["buy_transaction_id"],
            "buy_timestamp": item.get("buy_timestamp"),
            "bought_quantity": item["quantity"],
        } for item in recovery["unattributed_later_buy_inventory"])
        rows.append({
            "tenant_session_id": recovery["tenant_session_id"],
            "account_id": recovery["account_id"],
            "orderbook_id": recovery["orderbook_id"],
            "sale_lots": [{
                "sale_transaction_id": lot["sale_transaction_id"],
                "sale_timestamp": lot["sale_timestamp"],
                "sold_quantity": lot["sold_quantity"],
            } for lot in recovery["sale_lots"]],
            "candidate_later_buy_sources": candidate_sources,
        })
    worklist = {
        "artifact": "PORTFOLIO_R17_MULTI_SALE_MIGRATION_WORKLIST",
        "summary": {
            "combined_prior_sale_identity_count": len(rows),
            "selected_sale_lot_count": sum(len(row["sale_lots"]) for row in rows),
            "candidate_later_buy_source_count": sum(
                len(row["candidate_later_buy_sources"]) for row in rows
            ),
        },
        "rows": rows,
    }

    assert validate_sold_marker_remediation_against_worklist(remediation, worklist) == []

    worklist["rows"][0]["sale_lots"].pop()
    worklist["summary"]["selected_sale_lot_count"] -= 1
    errors = validate_sold_marker_remediation_against_worklist(remediation, worklist)

    assert any("changes or reorders raw sale lots" in error for error in errors)


def test_sold_marker_schema3_preserves_raw_and_split_normalized_quantities():
    _, remediation = sold_marker_reconciled_payloads()
    remediation["schema_version"] = 3
    worklist_rows = []
    for recovery in remediation["rows"]:
        recovery["non_recovery_buy_inventory"] = []
        recovery["non_recovery_buy_quantity"] = 0
        recovery["normalized_sale_quantity_total"] = recovery["sold_quantity"]
        recovery["raw_sale_quantity_total"] = recovery["sold_quantity"]
        for lot in recovery["sale_lots"]:
            lot["raw_sold_quantity"] = lot["sold_quantity"]
            lot["quantity_normalization_factor"] = 1
        buy_sources = []
        seen_sources = set()
        for allocation in recovery["qualifying_fill_allocations"]:
            allocation["raw_source_quantity"] = allocation["source_quantity"]
            allocation["quantity_normalization_factor"] = 1
            source_id = allocation["buy_transaction_id"]
            if source_id in seen_sources:
                continue
            seen_sources.add(source_id)
            buy_sources.append({
                "buy_transaction_id": source_id,
                "bought_quantity": allocation["source_quantity"],
                "recovery_allocated_quantity": sum(
                    item["quantity"]
                    for item in recovery["qualifying_fill_allocations"]
                    if item["buy_transaction_id"] == source_id
                ),
                "non_recovery_quantity": 0,
            })
        worklist_rows.append({
            "tenant_session_id": recovery["tenant_session_id"],
            "account_id": recovery["account_id"],
            "orderbook_id": recovery["orderbook_id"],
            "sale_lots": [{
                key: lot[key]
                for key in (
                    "sale_transaction_id",
                    "sale_timestamp",
                    "raw_sold_quantity",
                    "sold_quantity",
                    "quantity_normalization_factor",
                )
            } for lot in recovery["sale_lots"]],
            "buy_sources": buy_sources,
        })
    worklist = {
        "artifact": "PORTFOLIO_R17_MULTI_SALE_MIGRATION_WORKLIST",
        "schema_version": 3,
        "summary": {
            "combined_prior_sale_identity_count": len(worklist_rows),
            "selected_sale_lot_count": sum(len(row["sale_lots"]) for row in worklist_rows),
            "candidate_later_buy_source_count": sum(len(row["buy_sources"]) for row in worklist_rows),
            "replay_exact_identity_count": len(worklist_rows),
            "unmodeled_boundary_or_allocation_identity_count": 0,
        },
        "rows": worklist_rows,
    }

    assert validate_sold_marker_remediation(remediation) == []
    assert validate_sold_marker_remediation_against_worklist(remediation, worklist) == []

    recovery = remediation["rows"][0]
    recovery["sale_lots"][0]["quantity_normalization_factor"] = 2
    errors = validate_sold_marker_remediation(remediation)

    assert any("normalized quantity is inconsistent" in error for error in errors)


def test_position_protection_repairs_are_independent_of_sold_cycle_repairs():
    _, remediation = sold_marker_reconciled_payloads()
    remediation["verification"]["primary"]["position_repair_required_orderbook_ids"].append("3674")

    assert validate_sold_marker_remediation(remediation) == []


def test_sold_marker_recovery_accepts_two_exact_sale_lots_in_one_cycle():
    dynamic, remediation = sold_marker_reconciled_payloads()
    add_second_amd_sale_lot(dynamic, remediation)

    assert validate_sold_marker_remediation(remediation) == []
    assert validate_dynamic_against_sold_marker_recovery(dynamic, remediation) == []
    rows = sold_marker_dynamic_reconciliation_rows(dynamic, remediation)
    amd = next(row for row in rows if row["orderbook_id"] == "9004")
    dynamic_amd = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9004")
    assert amd["dynamic_active_buy_volume"] == amd["sale_attributed_active_buy_quantity"]
    assert amd["dynamic_broker_active_buy_volume"] == dynamic_amd["active_buy_volume"]


def test_sold_marker_recovery_accepts_unproven_envelope_only_as_fail_closed_repair():
    _, remediation = sold_marker_reconciled_payloads()
    marvell = next(row for row in remediation["rows"] if row["orderbook_id"] == "9001")
    marvell["cycle_boundary_evidence"].update({
        "boundary_status": "UNPROVEN_CONSERVATIVE_ENVELOPE",
        "truncation_risk": True,
        "all_sale_transactions_in_cycle_included": False,
        "all_selected_sale_transactions_in_envelope_included": True,
    })

    assert validate_sold_marker_remediation(remediation) == []

    marvell["later_filled_quantity"] = 1
    marvell["remaining_open_quantity"] -= 1
    marvell["sale_lots"][0]["qualifying_filled_quantity"] = 1
    marvell["sale_lots"][0]["remaining_open_quantity"] -= 1
    marvell["qualifying_fill_allocations"] = [{
        "allocation_id": "unproven-fill-credit",
        "buy_transaction_id": "unproven-buy",
        "buy_timestamp": "2026-07-03T00:00:00+02:00",
        "source_quantity": 1,
        "sale_lot_id": marvell["sale_lots"][0]["sale_lot_id"],
        "quantity": 1,
    }]
    remediation["summary"]["remaining_open_quantity_across_material_rows"] -= 1

    errors = validate_sold_marker_remediation(remediation)

    assert any("cannot receive recovery or terminal credit" in error for error in errors)


def test_sold_marker_recovery_rejects_dynamic_dropping_older_sale_lot():
    dynamic, remediation = sold_marker_reconciled_payloads()
    add_second_amd_sale_lot(dynamic, remediation)
    amd = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9004")
    amd["sale_lot_ids"] = amd["sale_lot_ids"][-1:]

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)

    assert any("sale-lot set mismatch" in error for error in errors)


def test_sold_marker_recovery_rejects_duplicate_raw_sale_transaction():
    dynamic, remediation = sold_marker_reconciled_payloads()
    add_second_amd_sale_lot(dynamic, remediation)
    amd = next(row for row in remediation["rows"] if row["orderbook_id"] == "9004")
    amd["sale_lots"][1]["sale_transaction_id"] = amd["sale_lots"][0]["sale_transaction_id"]

    errors = validate_sold_marker_remediation(remediation)

    assert any("sale transaction id is duplicated" in error for error in errors)


def test_sold_marker_recovery_rejects_overallocated_buy_fill():
    _, remediation = sold_marker_reconciled_payloads()
    soundhound = next(row for row in remediation["rows"] if row["orderbook_id"] == "9003")
    soundhound["qualifying_fill_allocations"][0]["source_quantity"] = 100

    errors = validate_sold_marker_remediation(remediation)

    assert any("is overallocated" in error for error in errors)


def test_sold_marker_recovery_rejects_pre_sale_stop_credited_to_sale():
    dynamic, remediation = sold_marker_reconciled_payloads()
    amd = next(row for row in remediation["rows"] if row["orderbook_id"] == "9004")
    stop_id = amd["active_recovery_allocations"][0]["stop_loss_id"]
    amd["pre_sale_active_buy_inventory"] = [{"stop_loss_id": stop_id, "quantity": 3}]
    amd["pre_sale_active_buy_quantity"] = 3
    dynamic_amd = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9004")
    dynamic_amd["pre_sale_active_buy_quantity"] = 3

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)

    assert any("both sale-attributed and unattributed" in error for error in errors)


def test_sold_marker_recovery_rejects_missing_dynamic_no_reentry_evidence():
    dynamic, remediation = sold_marker_reconciled_payloads()
    coinbase = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9005")
    coinbase.pop("no_reentry_decision")

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)

    assert any("dynamic no-reentry decision is invalid" in error for error in errors)
    assert any("differs between remediation and dynamic coverage" in error for error in errors)


def test_sold_marker_recovery_rejects_expired_no_reentry_evidence():
    dynamic, remediation = sold_marker_reconciled_payloads()
    for payload in (dynamic, remediation):
        coinbase = next(row for row in payload["rows"] if row["orderbook_id"] == "9005")
        coinbase["no_reentry_decision"]["expires_at"] = "2026-08-19T00:09:00+02:00"

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)
    reconciliation = sold_marker_dynamic_reconciliation_rows(dynamic, remediation)
    gaps = sold_marker_governance_gap_rows(reconciliation)

    assert any("no-reentry decision is expired" in error for error in errors)
    assert any(row.get("orderbook_id") == "9005" for row in gaps)


def test_sold_marker_recovery_rejects_newer_no_reentry_contradiction():
    dynamic, remediation = sold_marker_reconciled_payloads()
    for payload in (dynamic, remediation):
        coinbase = next(row for row in payload["rows"] if row["orderbook_id"] == "9005")
        coinbase["no_reentry_decision"]["contradiction_status"] = "NEWER_EVIDENCE_CONTRADICTS"

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)

    assert any("newer evidence contradicts" in error for error in errors)


def test_sold_marker_recovery_rejects_wrong_no_reentry_closed_quantity():
    dynamic, remediation = sold_marker_reconciled_payloads()
    for payload in (dynamic, remediation):
        coinbase = next(row for row in payload["rows"] if row["orderbook_id"] == "9005")
        coinbase["no_reentry_decision"]["closed_quantity"] = 15

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)

    assert any("closed quantity does not equal the exact sold quantity" in error for error in errors)


def test_dynamic_buyback_rejects_noble_style_no_reentry_without_sale_identity():
    dynamic, _ = sold_marker_reconciled_payloads()
    coinbase = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9005")
    coinbase.pop("no_reentry_decision")
    coinbase["latest_recent_sale_date"] = None
    coinbase["coverage_reason"] = "Reviewed risk-off marker with no active recovery row."

    errors = validate_dynamic_live_coverage(dynamic)

    assert any("structured no-reentry decision is missing" in error for error in errors)


def test_dynamic_buyback_rejects_shopify_style_active_recovery_as_no_reentry():
    dynamic, _ = sold_marker_reconciled_payloads()
    coinbase = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9005")
    coinbase["active_buy_volume"] = 3
    coinbase["sale_attributed_active_buy_quantity"] = 3
    coinbase["coverage_reason"] = "Sale-attributed active BUY inventory remains open."

    errors = validate_dynamic_live_coverage(dynamic)

    assert any("exit/no-reentry row is contradicted by active same-sale BUY inventory" in error for error in errors)


def test_governed_dormant_ladder_is_not_an_open_completion_gap():
    dynamic, remediation = sold_marker_reconciled_payloads()
    promote_soundhound_to_governed_dormant_ladder(dynamic, remediation)

    assert validate_dynamic_against_sold_marker_recovery(dynamic, remediation) == []
    reconciliation = sold_marker_dynamic_reconciliation_rows(dynamic, remediation)
    gaps = sold_marker_governance_gap_rows(reconciliation)

    assert all(row.get("orderbook_id") != "9003" for row in gaps)


def test_underquantified_dormant_ladder_remains_a_completion_gap():
    dynamic, remediation = sold_marker_reconciled_payloads()
    promote_soundhound_to_governed_dormant_ladder(dynamic, remediation)
    soundhound = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9003")
    soundhound["stage_quantities"] = [79, 78]

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)
    reconciliation = sold_marker_dynamic_reconciliation_rows(dynamic, remediation)
    gaps = sold_marker_governance_gap_rows(reconciliation)

    assert any("stage quantities do not exactly cover" in error for error in errors)
    assert any(row.get("orderbook_id") == "9003" for row in gaps)


def test_sold_marker_recovery_rejects_rebound_erasing_missed_marvell_path():
    dynamic, remediation = sold_marker_reconciled_payloads()
    marvell = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9001")
    marvell.update({
        "current_protection_classification": "MARKER_EXCEPTION",
        "low_exposure_decision": "INTENTIONAL_MARKER_OR_CORE_HOLD",
        "buyback_coverage_state": "LEDGER_ONLY",
    })
    dynamic["summary"]["buyback_coverage_state_counts"] = dict(
        Counter(row["buyback_coverage_state"] for row in dynamic["rows"])
    )
    dynamic["summary"]["low_exposure_decision_counts"] = dict(
        Counter(row["low_exposure_decision"] for row in dynamic["rows"])
    )

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)

    assert any("missed sold-marker path is not REPAIR_REQUIRED" in error for error in errors)


def test_sold_marker_recovery_rejects_unsupported_material_path_as_ordinary_ledger():
    dynamic, remediation = sold_marker_reconciled_payloads()
    soundhound = next(row for row in dynamic["rows"] if row["orderbook_id"] == "9003")
    soundhound["buyback_coverage_state"] = "LEDGER_ONLY"
    dynamic["summary"]["buyback_coverage_state_counts"] = dict(
        Counter(row["buyback_coverage_state"] for row in dynamic["rows"])
    )

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)

    assert any("unsupported material sold-marker path is not LADDER_GAP" in error for error in errors)


def test_sold_marker_recovery_rejects_dynamic_snapshot_older_than_path_overlay():
    dynamic, remediation = sold_marker_reconciled_payloads()
    dynamic["generated_at"] = "2026-08-19T00:09:59+02:00"

    errors = validate_dynamic_against_sold_marker_recovery(dynamic, remediation)

    assert "dynamic buyback coverage predates the authoritative sold-marker remediation" in errors


def test_sold_marker_selector_is_dated_and_current():
    path = latest_sold_marker_remediation_path()

    assert SOLD_MARKER_REMEDIATION_GLOB == "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_[0-9]*.json"
    assert path is not None
    assert "REMEDIATION_LIVE_" in path.name


def test_ladder_source_records_the_verified_current_refresh():
    payload = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    freshness = payload["freshness"]

    assert freshness["status"] == "CURRENT_LIVE_REFRESH"
    assert freshness["live_state_current"] is True
    assert freshness["live_refresh_verified"] is True
    assert freshness["requires_new_scoped_live_refresh_before_action"] is False
    assert freshness["last_refresh_attempt_status"] == "LIVE_REFRESH_VERIFIED"


def test_repair_refresh_keeps_account_specific_designs_review_only():
    from scripts.governance_scope import load_governance_scope

    scope = load_governance_scope()
    primary_account = scope.primary.account_id
    secondary_account = scope.secondary.account_id
    payload = json.loads(REPAIR_REFRESH_PATH.read_text(encoding="utf-8"))

    assert payload["authority"] == {
        "trade_authority": False,
        "broker_mutation": False,
        "paper_mutation": False,
        "statement": (
            "These are review-stage ladder designs only. They do not authorize replacement, "
            "cancellation, repricing, editing, or stop mutation."
        ),
    }
    designs = {(row["account_id"], row["ticker"]): row for row in payload["designs"]}
    assert set(designs) == {(primary_account, "FFIV"), (primary_account, "MS"), (secondary_account, "MS")}
    assert [stage["pullback_percent"] for stage in designs[(primary_account, "FFIV")]["ladder_design"]["stages"]] == [5.0, 9.0, 12.0]
    assert [stage["pullback_percent"] for stage in designs[(primary_account, "MS")]["ladder_design"]["stages"]] == [5.0, 10.0]
    assert [stage["pullback_percent"] for stage in designs[(secondary_account, "MS")]["ladder_design"]["stages"]] == [5.0, 10.0]
    assert all(row["coverage_state"] == "REPAIR_REQUIRED" for row in payload["designs"])


def test_buyback_validator_accepts_an_explicit_current_live_refresh():
    plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    table = TABLE_PATH.read_text(encoding="utf-8")
    plan = copy.deepcopy(plan)
    plan["freshness"].update(
        {
            "status": "CURRENT_LIVE_REFRESH",
            "live_state_current": True,
            "live_refresh_verified": True,
            "requires_new_scoped_live_refresh_before_action": False,
            "last_refresh_attempt_status": "LIVE_REFRESH_VERIFIED",
        }
    )
    table = table.replace(
        "Latest stamped source snapshot: 2026-08-06 03:52 CEST",
        "Fresh exact live snapshot: 2026-08-06 03:52 CEST",
    ).replace("## Snapshot controls (not current live)", "## Snapshot controls (current live)")

    assert validate_live_refresh(plan, table) == []


def test_rendered_ladder_table_is_explicitly_current_but_read_only():
    table = TABLE_PATH.read_text(encoding="utf-8")

    assert "Fresh exact live snapshot:" in table
    assert "## Live snapshot controls" in table
    assert "no broker or paper mutation is authorized" in table


def test_candidate_metrics_are_derived_from_rows():
    rows = [
        {"tenant_session_id": "primary", "account_id": "100001", "holding": 1, "value_sek": 1000, "existing_buy": "None"},
        {"tenant_session_id": "primary", "account_id": "100001", "holding": 2, "value_sek": 5000, "existing_buy": "2 fixed"},
        {"tenant_session_id": "secondary", "account_id": "200002", "holding": 4, "value_sek": 5000.01, "existing_buy": ""},
    ]

    assert candidate_metrics(rows) == {
        "count": 3,
        "account_rows": {"primary_100001": 2, "secondary_200002": 1},
        "one_share_rows": 1,
        "low_sek_rows": 2,
        "without_active_buy_rows": 2,
    }


def test_freshness_contract_is_fail_closed_until_scoped_live_refresh():
    freshness = freshness_metadata("2026-08-06 03:38 CEST")

    assert freshness == {
        "status": "STAMPED_REVIEW_SNAPSHOT",
        "source_as_of": "2026-08-06 03:38 CEST",
        "live_state_current": False,
        "live_refresh_verified": False,
        "requires_new_scoped_live_refresh_before_action": True,
        "statement": (
            "This ledger is derived from a rendered snapshot. It is review evidence only; "
            "both exact tenant/account snapshots must succeed before any action proposal "
            "can be treated as current."
        ),
    }


def test_freshness_metadata_supports_explicit_current_live_state():
    freshness = freshness_metadata("2026-08-06 14:00 CEST", current_live=True)

    assert freshness["status"] == "CURRENT_LIVE_REFRESH"
    assert freshness["live_state_current"] is True
    assert freshness["live_refresh_verified"] is True
    assert freshness["requires_new_scoped_live_refresh_before_action"] is False


def test_source_timestamp_survives_buyback_label_migration():
    assert extract_source_as_of("Stamped source snapshot: 2026-08-06 03:38 CEST\n") == "2026-08-06 03:38 CEST"
    assert extract_source_as_of("Fresh exact live snapshot: 2026-08-06 03:52 CEST\n") == "2026-08-06 03:52 CEST"
    assert extract_source_as_of("Live refresh: 2026-08-06 03:38 CEST\n") == "2026-08-06 03:38 CEST"
    assert extract_source_as_of("No timestamp\n") == "UNSPECIFIED"


def test_latest_refresh_failure_boundary_survives_daily_ledger_rebuild():
    result = extract_latest_refresh_attempt(
        "Latest refresh attempt: `2026-08-06 13:52:45 CEST`; avanza_status failed because the MCP session was unavailable.\n"
    )

    assert result == {
        "last_refresh_attempt_as_of": "2026-08-06 13:52:45 CEST",
        "last_refresh_attempt_status": "SESSION_UNAVAILABLE",
        "last_refresh_error": "avanza_status failed because the MCP session was unavailable.",
    }


def test_staged_row_requires_stock_specific_gate_and_reachable_three_stage_shape():
    row = {
        "account_id": "100001",
        "tenant_session_id": "primary",
        "ticker": "TEST",
        "instrument": "Synthetic Analytics Co",
        "holding": 1,
        "current_value_sek": 1000.0,
        "reference": "account sale reference",
        "classification": "DORMANT_STAGED_REBUILD_NOT_VALIDATED_LADDER",
        "fx_presentation_rate_usd_sek": 10.0,
        "promotion_gate": "event and higher-low review",
        "stages": [
            {"volume": 2, "pullback_percent": 8, "review_price_usd": 92.0, "mark_implied_sek": 920.0},
            {"volume": 2, "pullback_percent": 12, "review_price_usd": 88.0, "mark_implied_sek": 880.0},
            {"volume": 2, "pullback_percent": 15, "review_price_usd": 85.0, "mark_implied_sek": 850.0},
        ],
    }

    assert validate_staged_row(row, (2, 2, 2)) == []


def test_staged_row_rejects_missing_gate_and_non_monotonic_pullback():
    row = {
        "account_id": "100001",
        "ticker": "TEST",
        "classification": "DORMANT_STAGED_REBUILD_NOT_VALIDATED_LADDER",
        "stages": [
            {"volume": 2, "pullback_percent": 12, "review_price_usd": 88, "mark_implied_sek": 880},
            {"volume": 2, "pullback_percent": 8, "review_price_usd": 92, "mark_implied_sek": 920},
            {"volume": 2, "pullback_percent": 15, "review_price_usd": 85, "mark_implied_sek": 850},
        ],
    }

    errors = validate_staged_row(row, (2, 2, 2))

    assert any(error.startswith("stock-specific ladder fields missing") for error in errors)
    assert any(error.startswith("promotion gate missing") for error in errors)
    assert any(error.startswith("pullback percentages must increase by stage") for error in errors)


def test_daily_ledger_requires_next_evidence_for_every_candidate():
    valid = {
        "account_id": "200002",
        "tenant_session_id": "secondary",
        "ticker": "PROC",
        "instrument": "Synthetic Processor Co",
        "orderbook_id": "9004",
        "holding": 1,
        "value_sek": 4500,
        "existing_buy": "3 fixed",
        "coverage_state": "LEDGER_ONLY",
        "next_daily_evidence": "Review event and regular-session reclaim.",
        "promotion_evidence": "A verified event followed by a regular-session higher low/reclaim and full-friction clearance.",
        "rejection_evidence": "Reject on a failed reclaim, thesis break, or failed full-friction hurdle.",
    }
    invalid = {**valid, "next_daily_evidence": "", "tenant_session_id": "primary"}

    errors = validate_candidate_rows([valid, invalid])

    assert any(error.startswith("candidate tenant scope mismatch") for error in errors)
    assert any(error.startswith("candidate next evidence missing") for error in errors)


def test_daily_ledger_requires_explicit_promotion_and_rejection_evidence():
    row = {
        "account_id": "200002",
        "tenant_session_id": "secondary",
        "ticker": "RETL",
        "instrument": "Synthetic Retail Co",
        "orderbook_id": "9006",
        "holding": 1,
        "value_sek": 1000,
        "existing_buy": "None",
        "coverage_state": "LEDGER_ONLY",
        "next_daily_evidence": "Review the event response.",
    }

    errors = validate_candidate_rows([row])

    assert any(error.startswith("candidate promotion evidence missing") for error in errors)
    assert any(error.startswith("candidate rejection evidence missing") for error in errors)


def _rehash_full_history(payload):
    boundary = payload["raw_boundary"]
    mappings = payload["source_identity_to_lineage_map"]
    lineages = payload["effective_lineages"]
    lots = payload["immutable_sale_lots"]
    sale_transaction_ids = [row["sale_transaction_id"] for row in lots]
    lot_ids = [row["sale_lot_id"] for row in lots]
    source_ids = [row["source_identity_id"] for row in mappings]
    lineage_ids = [row["effective_lineage_id"] for row in lineages]
    boundary.update(
        {
            "source_identity_count": len(source_ids),
            "effective_lineage_count": len(lineage_ids),
            "immutable_sale_lot_count": len(lot_ids),
            "unique_sale_transaction_id_count": len(set(sale_transaction_ids)),
            "duplicate_sale_transaction_id_count": len(sale_transaction_ids)
            - len(set(sale_transaction_ids)),
            "missing_sale_transaction_id_count": sum(
                not value for value in sale_transaction_ids
            ),
            "source_identity_set_sha256": _canonical_json_sha256(
                sorted(source_ids)
            ),
            "source_identity_to_lineage_map_sha256": _canonical_json_sha256(
                mappings
            ),
            "effective_lineage_set_sha256": _canonical_json_sha256(
                sorted(lineage_ids)
            ),
            "effective_lineage_content_sha256": _canonical_json_sha256(lineages),
            "sale_transaction_id_set_sha256": _canonical_json_sha256(
                sorted(sale_transaction_ids)
            ),
            "sale_lot_id_set_sha256": _canonical_json_sha256(sorted(lot_ids)),
            "immutable_sale_lot_content_sha256": _canonical_json_sha256(lots),
            "allocation_content_sha256": _canonical_json_sha256(
                payload["qualifying_fill_allocations"]
            ),
            "active_recovery_source_content_sha256": _canonical_json_sha256(
                payload["active_recovery_sources"]
            ),
            "active_recovery_allocation_content_sha256": _canonical_json_sha256(
                payload["active_recovery_allocations"]
            ),
            "terminal_closure_content_sha256": _canonical_json_sha256(
                payload["terminal_closures"]
            ),
        }
    )


def full_history_payload():
    payload = {
        "artifact": "PORTFOLIO_FULL_HISTORY_CANONICAL",
        "schema_version": 2,
        "generated_at": "2026-09-03T18:00:00+02:00",
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
        },
        "raw_boundary": {
            "truncation_risk": False,
            "live_raw_vs_canonical_sale_transaction_id_set_parity": True,
        },
        "source_identity_to_lineage_map": [
            {
                "source_identity_id": "primary/100001/orderbook-1001",
                "effective_lineage_id": "lineage-1",
            }
        ],
        "effective_lineages": [
            {
                "effective_lineage_id": "lineage-1",
                "source_identity_ids": ["primary/100001/orderbook-1001"],
                "sale_lot_ids": ["lot-1"],
            }
        ],
        "immutable_sale_lots": [
            {
                "sale_lot_id": "lot-1",
                "sale_transaction_id": "sell-1",
                "effective_lineage_id": "lineage-1",
                "source_identity_id": "primary/100001/orderbook-1001",
                "sale_timestamp": "2026-08-01T14:00:00+02:00",
                "raw_sold_quantity_exact": "10",
                "quantity_normalization_factor_exact": "1",
                "normalized_sold_quantity_exact": "10",
                "qualifying_filled_quantity_exact": "4",
                "active_recovery_quantity_exact": "0",
                "terminal_closure_quantity_exact": "0",
                "remaining_open_quantity_exact": "6",
                "terminal_closure_ids": [],
                "parity_delta_exact": "0",
            }
        ],
        "buy_sources": [
            {
                "buy_transaction_id": "buy-1",
                "effective_lineage_id": "lineage-1",
                "source_quantity_exact": "4",
                "allocated_recovery_quantity_exact": "4",
                "non_recovery_quantity_exact": "0",
                "unattributed_quantity_exact": "0",
                "classifications": ["QUALIFYING_FILLED_RECOVERY"],
            }
        ],
        "qualifying_fill_allocations": [
            {
                "allocation_id": "fill-1",
                "buy_transaction_id": "buy-1",
                "effective_lineage_id": "lineage-1",
                "sale_lot_id": "lot-1",
                "quantity_exact": "4",
            }
        ],
        "active_recovery_sources": [],
        "active_recovery_allocations": [],
        "terminal_closures": [],
        "dynamic_mirror_projection": [],
    }
    _rehash_full_history(payload)
    return payload


def full_history_raw_boundary(payload):
    boundary = payload["raw_boundary"]
    return {
        "artifact": "PORTFOLIO_R386_FULL_RAW_BOUNDARY_AFTER_ETH_SETTLEMENT",
        "current_boundary": {
            "source_identity_count": boundary["source_identity_count"],
            "effective_lineage_count_from_unchanged_corporate_action_map": boundary[
                "effective_lineage_count"
            ],
            "immutable_sale_lot_count": boundary["immutable_sale_lot_count"],
            "unique_sale_transaction_id_count": boundary[
                "unique_sale_transaction_id_count"
            ],
            "duplicate_sale_transaction_id_count": boundary[
                "duplicate_sale_transaction_id_count"
            ],
            "missing_sale_transaction_id_count": boundary[
                "missing_sale_transaction_id_count"
            ],
            "truncation_risk": False,
        },
        "parity": {
            "new_sale_transaction_ids": ["sell-1"],
            "prior_sale_transaction_id_omissions": [],
        },
    }


def full_dynamic_mirror(canonical, official=None):
    official = official or {"rows": []}
    lot = canonical["immutable_sale_lots"][0]
    active_ids = [
        row["active_recovery_source_id"]
        for row in canonical["active_recovery_sources"]
    ]
    closure_ids = [row["closure_id"] for row in canonical["terminal_closures"]]
    row = {
        "r390_dynamic_row_id": "lineage::lineage-1",
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "1001",
        "r137_canonical_lineage_ids": ["lineage-1"],
        "buyback_coverage_state": "LADDER_GAP",
        "r390_full_history": {
            "effective_lineage_ids": ["lineage-1"],
            "source_identity_ids": ["primary/100001/orderbook-1001"],
            "sale_lot_ids": ["lot-1"],
            "open_sale_lot_ids": (
                ["lot-1"]
                if float(lot["remaining_open_quantity_exact"]) > 0
                else []
            ),
            "active_recovery_source_ids": active_ids,
            "terminal_closure_ids": closure_ids,
            "normalized_sold_quantity_exact": lot[
                "normalized_sold_quantity_exact"
            ],
            "qualifying_filled_quantity_exact": lot[
                "qualifying_filled_quantity_exact"
            ],
            "active_recovery_quantity_exact": lot[
                "active_recovery_quantity_exact"
            ],
            "terminal_closure_quantity_exact": lot[
                "terminal_closure_quantity_exact"
            ],
            "remaining_open_quantity_exact": lot["remaining_open_quantity_exact"],
        },
    }
    official_rows = official.get("rows", [])
    if official_rows:
        row["r390_official_close_reachability"] = copy.deepcopy(official_rows[0])
    return {
        "artifact": "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR",
        "schema_version": 2,
        "authority": {
            "authoritative_dynamic_ledger": True,
            "trade_authority": False,
            "broker_mutation": False,
        },
        "objective_complete": False,
        "canonical_contract": {
            "payload_sha256": _canonical_json_sha256(canonical),
        },
        "official_close_contract": {
            "payload_sha256": _canonical_json_sha256(official),
            "later_rebound_erases_crossing": False,
            "row_identity_set_sha256": _canonical_json_sha256(
                sorted(
                    [
                        [
                            str(value.get("tenant_session_id") or ""),
                            str(value.get("account_id") or ""),
                            str(value.get("orderbook_id") or ""),
                        ]
                        for value in official_rows
                    ]
                )
            ),
        },
        "rows": [row],
        "summary": {
            "dynamic_row_count": 1,
            "mirrored_effective_lineage_count": 1,
            "mirrored_source_identity_count": 1,
            "mirrored_immutable_sale_lot_count": 1,
            "official_close_row_count": len(official_rows),
        },
    }


def _add_current_terminal_closure(payload):
    lot = payload["immutable_sale_lots"][0]
    lot.update(
        {
            "terminal_closure_quantity_exact": "1",
            "remaining_open_quantity_exact": "5",
            "terminal_closure_ids": ["closure-1"],
        }
    )
    payload["terminal_closures"] = [
        {
            "closure_id": "closure-1",
            "sale_lot_id": "lot-1",
            "sale_transaction_id": "sell-1",
            "canonical_terminal_closure_antal_exact": "1",
            "decision_time": "2026-09-01T10:00:00+02:00",
            "expires_at": "2026-09-10T10:00:00+02:00",
            "contradiction_status": "NONE",
        }
    ]
    _rehash_full_history(payload)


def test_full_history_and_dynamic_mirror_positive_contract():
    canonical = full_history_payload()
    official = {"rows": []}
    mirror = full_dynamic_mirror(canonical, official)

    assert validate_full_history_canonical(
        canonical, full_history_raw_boundary(canonical)
    ) == []
    assert validate_full_dynamic_governance_mirror(
        mirror, canonical, official
    ) == []


def test_full_history_rejects_source_identity_omission():
    payload = full_history_payload()
    payload["source_identity_to_lineage_map"] = []

    errors = validate_full_history_canonical(payload)

    assert any("lot source identity is unknown" in error for error in errors)


def test_full_history_rejects_duplicate_sale_transaction_id():
    payload = full_history_payload()
    duplicate = copy.deepcopy(payload["immutable_sale_lots"][0])
    duplicate["sale_lot_id"] = "lot-2"
    payload["immutable_sale_lots"].append(duplicate)
    payload["effective_lineages"][0]["sale_lot_ids"].append("lot-2")

    errors = validate_full_history_canonical(payload)

    assert "full-history sale transaction id is duplicated" in errors


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (
            "raw_sold_quantity_exact",
            "11",
            "full-history lot normalization parity failed",
        ),
        ("sale_timestamp", "not-a-time", "full-history sale timestamp is invalid"),
    ],
)
def test_full_history_rejects_lot_quantity_or_timestamp_mutation(
    field, value, message
):
    payload = full_history_payload()
    payload["immutable_sale_lots"][0][field] = value

    errors = validate_full_history_canonical(payload)

    assert any(message in error for error in errors)


def test_full_history_rejects_source_identity_mapped_twice():
    payload = full_history_payload()
    payload["source_identity_to_lineage_map"].append(
        {
            "source_identity_id": "primary/100001/orderbook-1001",
            "effective_lineage_id": "lineage-2",
        }
    )

    errors = validate_full_history_canonical(payload)

    assert "full-history source identity id is duplicated" in errors


def test_full_history_rejects_buy_source_overallocation():
    payload = full_history_payload()
    payload["qualifying_fill_allocations"][0]["quantity_exact"] = "5"

    errors = validate_full_history_canonical(payload)

    assert any("buy source allocation parity failed" in error for error in errors)


def test_full_history_accepts_exact_recovery_and_non_recovery_partition():
    payload = full_history_payload()
    source = payload["buy_sources"][0]
    source["source_quantity_exact"] = "5"
    source["non_recovery_quantity_exact"] = "1"
    source["classifications"].append("CORE_OR_SURPLUS_NON_RECOVERY")
    _rehash_full_history(payload)

    assert validate_full_history_canonical(payload) == []


def test_full_history_rejects_exact_and_unattributed_overlap():
    payload = full_history_payload()
    source = payload["buy_sources"][0]
    source["source_quantity_exact"] = "5"
    source["unattributed_quantity_exact"] = "1"
    _rehash_full_history(payload)

    errors = validate_full_history_canonical(payload)

    assert any(
        "both exactly classified and unattributed" in error for error in errors
    )


def test_full_history_rejects_source_as_both_filled_and_active():
    payload = full_history_payload()
    payload["active_recovery_sources"] = [
        {
            "active_recovery_source_id": "buy-1",
            "effective_lineage_id": "lineage-1",
            "source_quantity_exact": "1",
            "allocated_recovery_quantity_exact": "0",
            "unattributed_quantity_exact": "1",
        }
    ]

    errors = validate_full_history_canonical(payload)

    assert "full-history one source is classified as both filled and active" in errors


def test_full_history_rejects_expired_terminal_decision():
    payload = full_history_payload()
    _add_current_terminal_closure(payload)
    payload["terminal_closures"][0]["expires_at"] = "2026-09-02T10:00:00+02:00"
    _rehash_full_history(payload)

    errors = validate_full_history_canonical(payload)

    assert any("terminal closure is expired" in error for error in errors)


def test_full_history_rejects_current_raw_boundary_drift():
    payload = full_history_payload()
    boundary = full_history_raw_boundary(payload)
    boundary["current_boundary"]["immutable_sale_lot_count"] = 2

    errors = validate_full_history_canonical(payload, boundary)

    assert "full-history canonical does not match current raw boundary" in errors


def test_full_dynamic_mirror_rejects_omitted_lineage():
    canonical = full_history_payload()
    official = {"rows": []}
    mirror = full_dynamic_mirror(canonical, official)
    mirror["rows"][0]["r390_full_history"]["effective_lineage_ids"] = []

    errors = validate_full_dynamic_governance_mirror(mirror, canonical, official)

    assert "full dynamic lineage parity mismatch" in errors


def test_full_dynamic_mirror_rejects_sale_lot_membership_change():
    canonical = full_history_payload()
    official = {"rows": []}
    mirror = full_dynamic_mirror(canonical, official)
    mirror["rows"][0]["r390_full_history"]["sale_lot_ids"] = []

    errors = validate_full_dynamic_governance_mirror(mirror, canonical, official)

    assert any("sale-lot order or membership mismatch" in error for error in errors)


def test_full_dynamic_mirror_rejects_rebound_clearing_repair():
    canonical = full_history_payload()
    official = {
        "rows": [
            {
                "tenant_session_id": "primary",
                "account_id": "100001",
                "orderbook_id": "1001",
                "state": "HISTORICAL_STAGE_REACHED_REBOUNDED_REPAIR",
            }
        ]
    }
    mirror = full_dynamic_mirror(canonical, official)

    errors = validate_full_dynamic_governance_mirror(mirror, canonical, official)

    assert any("missed crossing was cleared" in error for error in errors)


def test_full_dynamic_mirror_rejects_unmirrored_terminal_decision():
    canonical = full_history_payload()
    _add_current_terminal_closure(canonical)
    official = {"rows": []}
    mirror = full_dynamic_mirror(canonical, official)
    mirror["rows"][0]["r390_full_history"]["terminal_closure_ids"] = []

    errors = validate_full_dynamic_governance_mirror(mirror, canonical, official)

    assert any("terminal-closure membership mismatch" in error for error in errors)


def _fail_closed_repair_component_mirror():
    canonical = full_history_payload()
    official = {"rows": []}
    mirror = full_dynamic_mirror(canonical, official)
    row = mirror["rows"][0]
    row.update(
        {
            "buyback_coverage_state": "REPAIR_REQUIRED",
            "stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
            "stage_quantities": None,
            "r390_recovery_components": [
                {
                    "component_id": "lot-1-residual",
                    "sale_date": "2026-08-01",
                    "exact_open_sale_lot_ids": ["lot-1"],
                    "target_rebuild_quantity": 6,
                    "state": "REPAIR_REQUIRED",
                    "stages_percent_below_sold_marker": "PERCENTAGE_NOT_SET",
                    "stage_quantities": None,
                    "execution_state": "NOT_PLACED",
                    "unfilled_recovery_credit_exact": "0",
                    "economic_restoration_credit_sek_exact": "0",
                    "promotion_evidence": "Fresh sale-lot path, reversal, risk, capacity and full friction required.",
                }
            ],
        }
    )
    return canonical, official, mirror


def test_full_dynamic_mirror_accepts_fail_closed_unquantified_component():
    canonical, official, mirror = _fail_closed_repair_component_mirror()

    assert validate_full_dynamic_governance_mirror(mirror, canonical, official) == []
    assert mirror["objective_complete"] is False


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("target_rebuild_quantity", 5, "dated repair component lot or quantity mismatch"),
        ("sale_date", "2026-08-02", "dated repair component lot or quantity mismatch"),
        ("execution_state", "AWAITING_TRIGGER", "neither quantified nor fail-closed"),
        ("unfilled_recovery_credit_exact", "1", "neither quantified nor fail-closed"),
        ("economic_restoration_credit_sek_exact", "1", "neither quantified nor fail-closed"),
        ("promotion_evidence", "", "neither quantified nor fail-closed"),
        ("state", "LADDER_DORMANT", "neither quantified nor fail-closed"),
        ("stages_percent_below_sold_marker", [8], "neither quantified nor fail-closed"),
    ],
)
def test_full_dynamic_mirror_rejects_false_repair_component(field, value, message):
    canonical, official, mirror = _fail_closed_repair_component_mirror()
    mirror["rows"][0]["r390_recovery_components"][0][field] = value

    errors = validate_full_dynamic_governance_mirror(mirror, canonical, official)

    assert any(message in error for error in errors)


def test_full_dynamic_mirror_rejects_repair_lot_omission_or_duplication():
    canonical, official, mirror = _fail_closed_repair_component_mirror()
    component = mirror["rows"][0]["r390_recovery_components"][0]

    component["exact_open_sale_lot_ids"] = []
    errors = validate_full_dynamic_governance_mirror(mirror, canonical, official)
    assert any("component lot parity failed" in error for error in errors)

    component["exact_open_sale_lot_ids"] = ["lot-1", "lot-1"]
    component["target_rebuild_quantity"] = 12
    errors = validate_full_dynamic_governance_mirror(mirror, canonical, official)
    assert any("component lot parity failed" in error for error in errors)


def test_full_dynamic_mirror_rejects_unvalidated_repair_component_field():
    canonical, official, mirror = _fail_closed_repair_component_mirror()
    row = mirror["rows"][0]
    row["r390_unquantified_repair_components"] = row.pop("r390_recovery_components")

    errors = validate_full_dynamic_governance_mirror(mirror, canonical, official)

    assert any("unvalidated recovery component field" in error for error in errors)


# Generalized posted-sale delta contract V8R coverage
import copy
import hashlib
import json

import pytest

from scripts.enrich_r17_economic_classification import (
    merge_posted_sale_delta_manifest,
)


def _sha256(value):
    encoded = json.dumps(
        value,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _base_state():
    return {
        "source_identity_to_lineage_map": [
            {
                "source_identity_id": "source-1",
                "tenant_session_id": "secondary",
                "account_id": "200002",
                "orderbook_id": "1001",
                "effective_lineage_id": "lineage-1",
            }
        ],
        "effective_lineages": [
            {
                "effective_lineage_id": "lineage-1",
                "source_identity_ids": ["source-1"],
                "sale_lot_ids": ["lot-1"],
            }
        ],
        "immutable_sale_lots": [
            {
                "sale_lot_id": "lot-1",
                "sale_transaction_id": "sell-1",
                "effective_lineage_id": "lineage-1",
                "source_identity_id": "source-1",
                "sale_timestamp": "2026-10-01T14:00:00+02:00",
                "normalized_sold_quantity_exact": "10",
                "qualifying_filled_quantity_exact": "0",
                "active_recovery_quantity_exact": "4",
                "terminal_closure_quantity_exact": "0",
                "remaining_open_quantity_exact": "6",
                "parity_delta_exact": "0",
            }
        ],
        "buy_sources": [],
        "qualifying_fill_allocations": [],
        "active_recovery_sources": [
            {
                "active_recovery_source_id": "stop-1",
                "tenant_session_id": "secondary",
                "account_id": "200002",
                "orderbook_id": "1001",
                "effective_lineage_id": "lineage-1",
                "source_quantity_exact": "4",
                "allocated_recovery_quantity_exact": "4",
                "unattributed_quantity_exact": "0",
            }
        ],
        "active_recovery_allocations": [
            {
                "allocation_id": "active-1",
                "active_recovery_source_id": "stop-1",
                "effective_lineage_id": "lineage-1",
                "sale_lot_id": "lot-1",
                "quantity_exact": "4",
            }
        ],
    }


def _posted_sale_row():
    return {
        "tenant_session_id": "secondary",
        "account_id": "200002",
        "orderbook_id": "1001",
        "source_identity_id": "source-1",
        "effective_lineage_id": "lineage-1",
        "transaction_id": "sell-2",
        "trade_timestamp": "2026-10-02T15:00:00+02:00",
        "side": "SELL",
        "sold_quantity_exact": "6",
        "canonical_lot_id": "lot-2",
        "qualifying_filled_quantity_exact": "0",
        "active_recovery_quantity_exact": "2",
        "terminal_closure_quantity_exact": "0",
        "remaining_open_quantity_exact": "4",
        "active_recovery_source_id": "stop-2",
        "active_recovery_allocation_id": "active-2",
        "replaces_provisional_identity": "provisional-sell-2",
    }


def _manifest(*, posted_rows=None, transitions=None, base=None):
    base = copy.deepcopy(base or _base_state())
    posted_rows = copy.deepcopy(
        [_posted_sale_row()] if posted_rows is None else posted_rows
    )
    transitions = copy.deepcopy([] if transitions is None else transitions)
    source_hashes = {
        "base_sale_transaction_id_set_sha256": _sha256(
            sorted(
                row["sale_transaction_id"]
                for row in base["immutable_sale_lots"]
            )
        ),
        "posted_sale_rows_sha256": _sha256(posted_rows),
        "active_to_fill_transitions_sha256": _sha256(transitions),
    }
    return {
        "artifact": "PORTFOLIO_POSTED_SALE_DELTA_MANIFEST",
        "schema_version": 1,
        "generated_at": "2026-10-07T08:00:00+02:00",
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
        },
        "source_hashes": source_hashes,
        "posted_sale_rows": posted_rows,
        "active_to_fill_transitions": transitions,
    }


def _transition():
    return {
        "tenant_session_id": "secondary",
        "account_id": "200002",
        "orderbook_id": "1001",
        "effective_lineage_id": "lineage-1",
        "sale_lot_id": "lot-1",
        "active_recovery_source_id": "stop-1",
        "active_recovery_allocation_id": "active-1",
        "buy_transaction_id": "buy-1",
        "buy_timestamp": "2026-10-03T15:30:00+02:00",
        "fill_allocation_id": "fill-1",
        "source_quantity_exact": "4",
        "filled_quantity_exact": "4",
    }


def _by_id(rows, field, value):
    return next(row for row in rows if row[field] == value)


def test_posted_sale_delta_rejects_duplicate_transaction_inside_manifest():
    state = _base_state()
    row = _posted_sale_row()
    manifest = _manifest(posted_rows=[row, copy.deepcopy(row)], base=state)

    with pytest.raises(ValueError, match="duplicate posted sale transaction.*sell-2"):
        merge_posted_sale_delta_manifest(state, manifest)


def test_posted_sale_delta_rejects_unknown_lineage_before_mutating_arrays():
    state = _base_state()
    manifest = _manifest(base=state)
    manifest["posted_sale_rows"][0]["effective_lineage_id"] = "lineage-missing"
    manifest["source_hashes"]["posted_sale_rows_sha256"] = _sha256(
        manifest["posted_sale_rows"]
    )
    before = copy.deepcopy(state)

    with pytest.raises(ValueError, match="unknown lineage.*lineage-missing"):
        merge_posted_sale_delta_manifest(state, manifest)

    assert state == before


def test_posted_sale_delta_rejects_quantity_parity_mismatch():
    state = _base_state()
    manifest = _manifest(base=state)
    manifest["posted_sale_rows"][0]["remaining_open_quantity_exact"] = "3"
    manifest["source_hashes"]["posted_sale_rows_sha256"] = _sha256(
        manifest["posted_sale_rows"]
    )

    with pytest.raises(ValueError, match="quantity parity.*sell-2"):
        merge_posted_sale_delta_manifest(state, manifest)


def test_posted_sale_delta_reapplication_is_an_exact_noop():
    state = _base_state()
    manifest = _manifest(base=state)

    first = merge_posted_sale_delta_manifest(state, manifest)
    second = merge_posted_sale_delta_manifest(first, manifest)

    for key in (
        "effective_lineages",
        "immutable_sale_lots",
        "buy_sources",
        "qualifying_fill_allocations",
        "active_recovery_sources",
        "active_recovery_allocations",
    ):
        assert second[key] == first[key]
    assert first["posted_sale_delta_verification"]["inserted_sale_count"] == 1
    assert second["posted_sale_delta_verification"]["inserted_sale_count"] == 0
    assert second["posted_sale_delta_verification"]["already_present_sale_count"] == 1
    assert (
        second["posted_sale_delta_verification"]["result_content_sha256"]
        == first["posted_sale_delta_verification"]["result_content_sha256"]
    )


def test_posted_sale_delta_rejects_conflicting_replay_of_existing_transaction():
    state = _base_state()
    manifest = _manifest(base=state)
    applied = merge_posted_sale_delta_manifest(state, manifest)
    conflicting = copy.deepcopy(manifest)
    conflicting["posted_sale_rows"][0]["sold_quantity_exact"] = "7"
    conflicting["posted_sale_rows"][0]["remaining_open_quantity_exact"] = "5"
    conflicting["source_hashes"]["posted_sale_rows_sha256"] = _sha256(
        conflicting["posted_sale_rows"]
    )

    with pytest.raises(ValueError, match="conflicting posted sale replay.*sell-2"):
        merge_posted_sale_delta_manifest(applied, conflicting)


def test_active_recovery_to_fill_transition_moves_credit_exactly_once():
    state = _base_state()
    transition = _transition()
    manifest = _manifest(posted_rows=[], transitions=[transition], base=state)

    result = merge_posted_sale_delta_manifest(state, manifest)

    assert result["active_recovery_sources"] == []
    assert result["active_recovery_allocations"] == []
    source = _by_id(result["buy_sources"], "buy_transaction_id", "buy-1")
    assert source["source_quantity_exact"] == "4"
    assert source["allocated_recovery_quantity_exact"] == "4"
    allocation = _by_id(
        result["qualifying_fill_allocations"], "allocation_id", "fill-1"
    )
    assert allocation["sale_lot_id"] == "lot-1"
    assert allocation["quantity_exact"] == "4"
    lot = _by_id(result["immutable_sale_lots"], "sale_lot_id", "lot-1")
    assert lot["normalized_sold_quantity_exact"] == "10"
    assert lot["qualifying_filled_quantity_exact"] == "4"
    assert lot["active_recovery_quantity_exact"] == "0"
    assert lot["remaining_open_quantity_exact"] == "6"
    assert lot["parity_delta_exact"] == "0"


@pytest.mark.parametrize("tamper", ["base", "manifest"])
def test_posted_sale_delta_rejects_source_hash_mismatch(tamper):
    state = _base_state()
    manifest = _manifest(base=state)
    if tamper == "base":
        state["immutable_sale_lots"][0]["sale_transaction_id"] = "sell-tampered"
        expected = "base sale transaction id set hash"
    else:
        manifest["posted_sale_rows"][0]["trade_timestamp"] = (
            "2026-10-02T15:01:00+02:00"
        )
        expected = "posted sale rows hash"

    with pytest.raises(ValueError, match=expected):
        merge_posted_sale_delta_manifest(state, manifest)


def test_posted_sale_delta_persists_verified_source_hashes():
    state = _base_state()
    manifest = _manifest(base=state)

    result = merge_posted_sale_delta_manifest(state, manifest)

    verification = result["posted_sale_delta_verification"]
    assert verification["source_hashes_verified"] is True
    assert verification["source_hashes"] == manifest["source_hashes"]
    assert verification["result_content_sha256"] == _sha256(
        {
            "immutable_sale_lots": result["immutable_sale_lots"],
            "buy_sources": result["buy_sources"],
            "qualifying_fill_allocations": result[
                "qualifying_fill_allocations"
            ],
            "active_recovery_sources": result["active_recovery_sources"],
            "active_recovery_allocations": result[
                "active_recovery_allocations"
            ],
        }
    )


# Generalized posted-sale delta adversarial V8R coverage
import base64
import copy
import hashlib
import json
import os
import fcntl
from decimal import Decimal
from pathlib import Path

import pytest

from scripts.enrich_r17_economic_classification import (
    POSTED_SALE_RECEIPT_ROLES,
    _posted_delta_recovery_content,
    _load_json_bytes_once,
    _load_receipt_source_artifacts,
    _publish_verified_json_pair,
    _publish_versioned_governance_release,
    _stage_verified_json,
    deterministic_posted_sale_lot_id,
    merge_posted_sale_delta_manifest as _merge_posted_sale_delta_manifest,
    read_pinned_governance_release,
)


def sha(value):
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def normalization_resolution(payload):
    proofs = []
    for row in payload.get("posted_sale_rows", []):
        reference = row.get("corporate_action_normalization_proof", {})
        proofs.append(
            {
                "tenant_session_id": row["tenant_session_id"],
                "account_id": row["account_id"],
                "orderbook_id": row["orderbook_id"],
                "effective_lineage_id": row["effective_lineage_id"],
                "resolution_id": reference.get("resolution_id"),
                "applicable_transaction_id": row["transaction_id"],
                "quantity_normalization_factor_exact": row[
                    "quantity_normalization_factor_exact"
                ],
                "effective_from": "2026-10-01T00:00:00+02:00",
                "effective_to": "2026-10-03T23:59:59+02:00",
                "effective_at": "2026-10-01T00:00:00+02:00",
                "authoritative": True,
            }
        )
    return {
        "artifact": "PORTFOLIO_R132_CORPORATE_ACTION_LINEAGE_RESOLUTION",
        "normalization_proofs": proofs,
    }


SOURCE_ORIGINS = {
    "NATIVE_POSTED_SALE": ("AVANZA_MCP_TRANSACTIONS_SNAPSHOT", "avanza_mcp", "avanza_transactions"),
    "NATIVE_ACTIVE_PARENT_BEFORE": ("AVANZA_MCP_ORDER_STATE_SNAPSHOT", "avanza_mcp", "avanza_orders"),
    "NATIVE_ACTIVE_PARENT_AFTER": ("AVANZA_MCP_ORDER_STATE_SNAPSHOT", "avanza_mcp", "avanza_orders"),
    "NATIVE_FILL": ("AVANZA_MCP_FILLS_SNAPSHOT", "avanza_mcp", "avanza_fills"),
    "TERMINAL_CLOSURE_DECISION": ("PORTFOLIO_TERMINAL_CLOSURE_VALIDATION", "portfolio_governance", "terminal_closure_validator"),
}
TRUST_BOUNDARY = {
    "authority_boundary": "LOCAL_AUTHENTICATED_AVANZA_MCP_CAPTURE_PRODUCER",
    "broker_cryptographic_attestation": "UNAVAILABLE",
    "signed_broker_provenance": False,
}
CAPTURE_RUNTIME_ID = "test-runtime-20261007"


def source_artifact_document(receipt):
    artifact, provider, tool = SOURCE_ORIGINS[receipt["role"]]
    identity = {
        "provider": provider,
        "mcp_tool": tool,
        "broker": "AVANZA",
        "capture_authority": "AUTHENTICATED_READ_ONLY",
        "snapshot_id": f"snapshot-{receipt['receipt_id']}",
        "capture_id": f"capture-{receipt['receipt_id']}",
        "runtime_instance_id": CAPTURE_RUNTIME_ID,
        "capture_freshness_contract": "CURRENT_RUNTIME",
        "tenant_session_id": receipt["payload"]["tenant_session_id"],
        "account_id": receipt["payload"]["account_id"],
        "observed_at": receipt["observed_at"],
    }
    receipt["source_artifact"] = artifact
    receipt["source_snapshot_identity"] = copy.deepcopy(identity)
    return {
        "artifact": artifact,
        "schema_version": 1,
        "trust_boundary": copy.deepcopy(TRUST_BOUNDARY),
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
        },
        "snapshot_identity": identity,
        "rows": [immutable_receipt(receipt)],
    }


def source_artifact_bytes(receipt):
    return json.dumps(source_artifact_document(receipt), indent=2).encode() + b"\n"


def verified_bindings(payload):
    bindings = {}
    for receipt in payload.get("source_receipts", []):
        raw = source_artifact_bytes(receipt)
        artifact = json.loads(raw)
        bindings[receipt["receipt_id"]] = {
            "source_path": receipt["source_path"],
            "source_file_sha256": receipt["source_file_sha256"],
            "source_row_sha256": receipt["source_row_sha256"],
            "immutable_receipt": immutable_receipt(receipt),
            "source_artifact_copy": artifact,
            "source_artifact_bytes_base64": base64.b64encode(raw).decode("ascii"),
        }
    return bindings


def publication_evidence(payload, bindings=None):
    manifest_raw = json.dumps(payload, indent=2).encode() + b"\n"
    bindings = verified_bindings(payload) if bindings is None else bindings
    return {
        "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
        "manifest_bytes_base64": base64.b64encode(manifest_raw).decode("ascii"),
        "receipt_artifacts": [
            {
                "receipt_id": receipt_id,
                "manifest_receipt_sha256": sha(
                    next(
                        receipt
                        for receipt in payload["source_receipts"]
                        if receipt["receipt_id"] == receipt_id
                    )
                ),
                **copy.deepcopy(binding),
            }
            for receipt_id, binding in sorted(bindings.items())
        ],
    }


def immutable_receipt(receipt):
    return {
        "receipt_id": receipt["receipt_id"],
        "role": receipt["role"],
        "source_artifact": receipt["source_artifact"],
        "generated_at": receipt["generated_at"],
        "observed_at": receipt["observed_at"],
        "payload": copy.deepcopy(receipt["payload"]),
    }


def merge_posted_sale_delta_manifest(
    state, payload, *, corporate_action_resolution=None
):
    if payload.get("schema_version") == 2:
        corporate_action_resolution = (
            corporate_action_resolution or normalization_resolution(payload)
        )
        return _merge_posted_sale_delta_manifest(
            state,
            payload,
            corporate_action_resolution=corporate_action_resolution,
            evaluation_time=payload["observed_at"],
            verified_source_artifacts=verified_bindings(payload),
        )
    return _merge_posted_sale_delta_manifest(
        state, payload, corporate_action_resolution=corporate_action_resolution
    )


def base_state():
    return {
        "source_identity_to_lineage_map": [
            {
                "source_identity_id": "source-1",
                "tenant_session_id": "primary",
                "account_id": "100001",
                "orderbook_id": "9010",
                "effective_lineage_id": "lineage-1",
            }
        ],
        "effective_lineages": [
            {
                "effective_lineage_id": "lineage-1",
                "source_identity_ids": ["source-1"],
                "sale_lot_ids": ["lot-1"],
            }
        ],
        "immutable_sale_lots": [
            {
                "sale_lot_id": "lot-1",
                "sale_transaction_id": "sell-1",
                "effective_lineage_id": "lineage-1",
                "source_identity_id": "source-1",
                "sale_timestamp": "2026-10-01T14:00:00+02:00",
                "normalized_sold_quantity_exact": "10",
                "qualifying_filled_quantity_exact": "0",
                "active_recovery_quantity_exact": "4",
                "terminal_closure_quantity_exact": "0",
                "remaining_open_quantity_exact": "6",
                "parity_delta_exact": "0",
            }
        ],
        "buy_sources": [],
        "qualifying_fill_allocations": [],
        "active_recovery_sources": [
            {
                "active_recovery_source_id": "stop-1",
                "tenant_session_id": "primary",
                "account_id": "100001",
                "orderbook_id": "9010",
                "effective_lineage_id": "lineage-1",
                "source_quantity_exact": "4",
                "allocated_recovery_quantity_exact": "4",
                "unattributed_quantity_exact": "0",
            }
        ],
        "active_recovery_allocations": [
            {
                "allocation_id": "active-1",
                "active_recovery_source_id": "stop-1",
                "effective_lineage_id": "lineage-1",
                "sale_lot_id": "lot-1",
                "quantity_exact": "4",
            }
        ],
    }


def posted_row():
    row = {
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "9010",
        "source_identity_id": "source-1",
        "effective_lineage_id": "lineage-1",
        "transaction_id": "sell-2",
        "trade_timestamp": "2026-10-02T15:00:00+02:00",
        "side": "SELL",
        "raw_sold_quantity_exact": "6",
        "sold_quantity_exact": "6",
        "quantity_normalization_factor_exact": "1",
        "corporate_action_normalization_proof": {
            "resolution_id": "factor-one-sell-2"
        },
        "qualifying_filled_quantity_exact": "0",
        "active_recovery_quantity_exact": "2",
        "terminal_closure_quantity_exact": "0",
        "remaining_open_quantity_exact": "4",
        "active_recovery_source_id": "stop-2",
        "active_recovery_allocation_id": "active-2",
        "replaces_provisional_identity": "provisional-sell-2",
        "source_receipt_ids": ["sale-sell-2", "active-stop-2"],
        "native_sale_receipt_id": "sale-sell-2",
        "native_active_parent_receipt_id": "active-stop-2",
        "native_child_order_id": "child-stop-2",
        "terminal_closures": [],
    }
    row["canonical_lot_id"] = deterministic_posted_sale_lot_id(row)
    row["provisional_replacement_proof"] = {
        "provisional_identity": "provisional-sell-2",
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "9010",
        "transaction_id": "sell-2",
        "evidence_receipt_id": "sale-sell-2",
        "membership_action": "ASSERT_ABSENT",
        "membership_set_sha256": sha([]),
    }
    return row


def transition(*, quantity="4", fill_id="fill-1", buy_id="buy-1"):
    full_fill = quantity == "4"
    remaining = str(Decimal("4") - Decimal(quantity))
    transition = {
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "9010",
        "source_identity_id": "source-1",
        "effective_lineage_id": "lineage-1",
        "sale_lot_id": "lot-1",
        "active_recovery_source_id": "stop-1",
        "active_recovery_allocation_id": "active-1",
        "buy_transaction_id": buy_id,
        "buy_timestamp": "2026-10-03T15:30:00+02:00",
        "fill_allocation_id": fill_id,
        "source_quantity_exact": quantity,
        "filled_quantity_exact": quantity,
        "source_receipt_ids": ["active-stop-1", f"fill-{buy_id}"],
        "active_parent_before_receipt_id": "active-stop-1",
        "fill_receipt_id": f"fill-{buy_id}",
        "native_child_order_id": "child-stop-1",
        "sale_sequence": 10,
        "source_lifecycle_after": {
            "status": "RETIRED_FILLED" if full_fill else "ACTIVE_REMAINDER",
            "remaining_source_quantity_exact": "0" if full_fill else remaining,
            "remaining_allocated_quantity_exact": "0" if full_fill else remaining,
            "remaining_allocation_quantity_exact": "0" if full_fill else remaining,
            "active_parent_after_receipt_id": (
                None if full_fill else "active-after-stop-1"
            ),
        },
    }
    if not full_fill:
        transition["source_receipt_ids"].append("active-after-stop-1")
    return transition


def manifest(*, state=None, rows=None, transitions=None):
    state = copy.deepcopy(state or base_state())
    rows = copy.deepcopy([posted_row()] if rows is None else rows)
    transitions = copy.deepcopy([] if transitions is None else transitions)
    receipts = []
    for row in rows:
        receipts.append(
            {
                "receipt_id": row["native_sale_receipt_id"],
                "role": "NATIVE_POSTED_SALE",
                "source_artifact": "native-transactions-snapshot",
                "generated_at": "2026-10-07T07:40:00+02:00",
                "payload": {
                    "tenant_session_id": row["tenant_session_id"],
                    "account_id": row["account_id"],
                    "orderbook_id": row["orderbook_id"],
                    "transaction_id": row["transaction_id"],
                    "side": "SELL",
                    "status": "POSTED",
                    "quantity_exact": row["raw_sold_quantity_exact"],
                    "trade_timestamp": row["trade_timestamp"],
                    "sequence": 10,
                },
            }
        )
        if row["active_recovery_quantity_exact"] != "0":
            receipts.append(
                {
                    "receipt_id": row["native_active_parent_receipt_id"],
                    "role": "NATIVE_ACTIVE_PARENT_BEFORE",
                    "source_artifact": "native-order-state-snapshot",
                    "generated_at": "2026-10-07T07:45:00+02:00",
                    "payload": {
                        "tenant_session_id": row["tenant_session_id"],
                        "account_id": row["account_id"],
                        "orderbook_id": row["orderbook_id"],
                        "active_recovery_source_id": row[
                            "active_recovery_source_id"
                        ],
                        "side": "BUY",
                        "status": "ACTIVE",
                        "order_quantity_exact": row[
                            "active_recovery_quantity_exact"
                        ],
                        "remaining_quantity_exact": row[
                            "active_recovery_quantity_exact"
                        ],
                        "valid_until": "2026-10-08T17:30:00+02:00",
                        "parent_order_id": row["active_recovery_source_id"],
                        "child_order_ids": [row["native_child_order_id"]],
                        "sequence": 20,
                        "state_timestamp": "2026-10-03T15:00:00+02:00",
                    },
                }
            )
    before_by_source = {}
    fill_groups = {}
    for item in transitions:
        source_id = item["active_recovery_source_id"]
        before_key = (source_id, item["buy_transaction_id"])
        if before_key not in before_by_source:
            source = next(
                source
                for source in state["active_recovery_sources"]
                if source["active_recovery_source_id"] == source_id
            ) if source_id not in {row.get("active_recovery_source_id") for row in rows} else None
            source_quantity = item.get("before_remaining_quantity_exact") or (
                source["source_quantity_exact"]
                if source is not None
                else next(
                    row["active_recovery_quantity_exact"]
                    for row in rows
                    if row.get("active_recovery_source_id") == source_id
                )
            )
            if not any(
                receipt["receipt_id"] == item["active_parent_before_receipt_id"]
                for receipt in receipts
            ):
                receipts.append(
                    {
                        "receipt_id": item["active_parent_before_receipt_id"],
                        "role": "NATIVE_ACTIVE_PARENT_BEFORE",
                        "source_artifact": "native-order-state-snapshot",
                        "generated_at": "2026-10-07T07:42:00+02:00",
                        "payload": {
                            "tenant_session_id": item["tenant_session_id"],
                            "account_id": item["account_id"],
                            "orderbook_id": item["orderbook_id"],
                            "active_recovery_source_id": source_id,
                            "side": "BUY",
                            "status": item.get("before_status", "ACTIVE"),
                            "remaining_quantity_exact": source_quantity,
                            "valid_until": "2026-10-08T17:30:00+02:00",
                            "parent_order_id": source_id,
                            "child_order_ids": [item["native_child_order_id"]],
                            "sequence": item.get("before_sequence", 20),
                            "state_timestamp": item.get(
                                "before_state_timestamp",
                                "2026-10-03T15:00:00+02:00",
                            ),
                        },
                    }
                )
            before_by_source[before_key] = source_quantity
        group = fill_groups.setdefault(
            item["buy_transaction_id"],
            {
                "items": [],
                "source_quantity": item["source_quantity_exact"],
            },
        )
        group["items"].append(item)
        if item["source_lifecycle_after"]["status"] == "ACTIVE_REMAINDER":
            after_id = item["source_lifecycle_after"][
                "active_parent_after_receipt_id"
            ]
            if after_id and not any(
                receipt["receipt_id"] == after_id for receipt in receipts
            ):
                receipts.append(
                {
                    "receipt_id": after_id,
                    "role": "NATIVE_ACTIVE_PARENT_AFTER",
                    "source_artifact": "native-order-state-after-fill",
                    "generated_at": "2026-10-07T07:50:00+02:00",
                    "payload": {
                        "tenant_session_id": item["tenant_session_id"],
                        "account_id": item["account_id"],
                        "orderbook_id": item["orderbook_id"],
                        "active_recovery_source_id": source_id,
                        "side": "BUY",
                        "status": "PARTIALLY_FILLED",
                        "remaining_quantity_exact": item[
                            "source_lifecycle_after"
                        ]["remaining_source_quantity_exact"],
                        "valid_until": "2026-10-08T17:30:00+02:00",
                        "parent_order_id": source_id,
                        "child_order_ids": [item["native_child_order_id"]],
                        "sequence": item.get("after_sequence", 40),
                        "state_timestamp": item.get(
                            "after_state_timestamp",
                            "2026-10-03T15:31:00+02:00",
                        ),
                    },
                }
            )
    for buy_id, group in fill_groups.items():
        items = group["items"]
        receipts.append(
            {
                "receipt_id": items[0]["fill_receipt_id"],
                "role": "NATIVE_FILL",
                "source_artifact": "native-fill-snapshot",
                "generated_at": "2026-10-07T07:48:00+02:00",
                "payload": {
                    "tenant_session_id": items[0]["tenant_session_id"],
                    "account_id": items[0]["account_id"],
                    "orderbook_id": items[0]["orderbook_id"],
                    "buy_transaction_id": buy_id,
                    "side": "BUY",
                    "status": (
                        "FILLED"
                        if sum(
                            Decimal(item["filled_quantity_exact"])
                            for item in items
                        )
                        == Decimal(group["source_quantity"])
                        else "PARTIALLY_FILLED"
                    ),
                    "buy_timestamp": items[0]["buy_timestamp"],
                    "source_quantity_exact": group["source_quantity"],
                    "filled_quantity_exact": str(
                        sum(int(item["filled_quantity_exact"]) for item in items)
                    ),
                    "parent_order_ids": [
                        item["active_recovery_source_id"] for item in items
                    ],
                    "child_order_ids": [
                        item["native_child_order_id"] for item in items
                    ],
                    "sequence": items[0].get("fill_sequence", 30),
                },
            }
        )
    for receipt in receipts:
        receipt["observed_at"] = receipt["generated_at"]
        receipt["payload"]["native_receipt_id"] = receipt["receipt_id"]
        receipt["sha256"] = sha(receipt["payload"])
        receipt["source_path"] = f"/virtual/{receipt['receipt_id']}.json"
        artifact = source_artifact_document(receipt)
        raw = json.dumps(artifact, indent=2).encode() + b"\n"
        immutable = immutable_receipt(receipt)
        receipt["source_file_sha256"] = hashlib.sha256(raw).hexdigest()
        receipt["source_row_sha256"] = sha(immutable)
        receipt["source_row_identity"] = {
            "receipt_id": receipt["receipt_id"]
        }
    source_hashes = {
        "base_sale_transaction_id_set_sha256": sha(
            sorted(row["sale_transaction_id"] for row in state["immutable_sale_lots"])
        ),
        "base_recovery_content_sha256": sha(_posted_delta_recovery_content(state)),
        "posted_sale_rows_sha256": sha(rows),
        "active_to_fill_transitions_sha256": sha(transitions),
        "source_receipts_sha256": sha(receipts),
    }
    payload = {
        "artifact": "PORTFOLIO_POSTED_SALE_DELTA_MANIFEST",
        "schema_version": 2,
        "generated_at": "2026-10-07T08:00:00+02:00",
        "observed_at": "2026-10-07T08:00:00+02:00",
        "freshness_max_seconds": 3600,
        "trust_boundary": copy.deepcopy(TRUST_BOUNDARY),
        "capture_runtime_id": CAPTURE_RUNTIME_ID,
        "authority": {
            "trade_authority": False,
            "broker_mutation": False,
            "paper_mutation": False,
            "tracked_repository_mutation": False,
        },
        "source_receipts": receipts,
        "source_hashes": source_hashes,
        "posted_sale_rows": rows,
        "active_to_fill_transitions": transitions,
    }
    content = copy.deepcopy(payload)
    content["source_hashes"].pop("manifest_content_sha256", None)
    payload["source_hashes"]["manifest_content_sha256"] = sha(content)
    return payload


def rehash(payload):
    payload["source_hashes"]["posted_sale_rows_sha256"] = sha(
        payload["posted_sale_rows"]
    )
    payload["source_hashes"]["active_to_fill_transitions_sha256"] = sha(
        payload["active_to_fill_transitions"]
    )
    content = copy.deepcopy(payload)
    content["source_hashes"].pop("manifest_content_sha256", None)
    payload["source_hashes"]["manifest_content_sha256"] = sha(content)


def rehash_receipts(payload):
    for receipt in payload["source_receipts"]:
        receipt.setdefault("observed_at", receipt["generated_at"])
        receipt["payload"].setdefault("native_receipt_id", receipt["receipt_id"])
        receipt["sha256"] = sha(receipt["payload"])
        artifact = source_artifact_document(receipt)
        raw = json.dumps(artifact, indent=2).encode() + b"\n"
        immutable = immutable_receipt(receipt)
        receipt["source_row_sha256"] = sha(immutable)
        receipt["source_file_sha256"] = hashlib.sha256(raw).hexdigest()
        receipt.setdefault("source_path", f"/virtual/{receipt['receipt_id']}.json")
        receipt.setdefault(
            "source_row_identity", {"receipt_id": receipt["receipt_id"]}
        )
    payload["source_hashes"]["source_receipts_sha256"] = sha(
        payload["source_receipts"]
    )
    rehash(payload)


def terminal_manifest():
    payload = manifest()
    row = payload["posted_sale_rows"][0]
    row["terminal_closure_quantity_exact"] = "1"
    row["remaining_open_quantity_exact"] = "3"
    closure = {
        "closure_id": "closure-1",
        "decision_id": "decision-1",
        "quantity_exact": "1",
        "selected_outcome": "NO_REENTRY",
        "decided_at": "2026-10-07T07:30:00+02:00",
        "expires_at": "2026-10-08T07:30:00+02:00",
        "contradiction_status": "NONE",
        "validator_complete": True,
        "validator_name": "terminal-closure-v4",
        "validated_at": "2026-10-07T07:31:00+02:00",
        "evidence_receipt_id": "closure-receipt-1",
    }
    row["terminal_closures"] = [closure]
    row["source_receipt_ids"].append("closure-receipt-1")
    payload["source_receipts"].append(
        {
            "receipt_id": "closure-receipt-1",
            "role": "TERMINAL_CLOSURE_DECISION",
            "source_artifact": "terminal-decision-snapshot",
            "generated_at": "2026-10-07T07:31:00+02:00",
            "payload": {
                "tenant_session_id": row["tenant_session_id"],
                "account_id": row["account_id"],
                "orderbook_id": row["orderbook_id"],
                "closure_id": closure["closure_id"],
                "decision_id": closure["decision_id"],
                "transaction_id": row["transaction_id"],
                "quantity_exact": "1",
                "selected_outcome": closure["selected_outcome"],
                "decided_at": closure["decided_at"],
                "expires_at": closure["expires_at"],
                "contradiction_status": "NONE",
                "validator_complete": True,
                "validator_name": closure["validator_name"],
                "validated_at": closure["validated_at"],
            },
        }
    )
    rehash_receipts(payload)
    return payload


def test_v2_valid_manifest_and_exact_replay_are_stable():
    payload = manifest()
    first = merge_posted_sale_delta_manifest(base_state(), payload)
    second = merge_posted_sale_delta_manifest(first, payload)
    assert second["immutable_sale_lots"] == first["immutable_sale_lots"]
    assert second["posted_sale_delta_verification"]["already_present_sale_count"] == 1
    assert second["posted_sale_delta_verification"]["result_content_sha256"] == (
        first["posted_sale_delta_verification"]["result_content_sha256"]
    )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("trade_timestamp", "2026-10-02T15:00:00", "timezone-aware"),
        ("trade_timestamp", "2026-10-08T15:00:00+02:00", "chronology"),
        ("remaining_open_quantity_exact", "-1", "nonnegative"),
    ],
)
def test_timestamp_chronology_and_nonnegative_components(field, value, message):
    payload = manifest()
    payload["posted_sale_rows"][0][field] = value
    rehash(payload)
    with pytest.raises(ValueError, match=message):
        merge_posted_sale_delta_manifest(base_state(), payload)


def test_full_identity_and_deterministic_lot_identity_are_strict():
    payload = manifest()
    payload["posted_sale_rows"][0]["account_id"] = "other-account"
    rehash(payload)
    with pytest.raises(ValueError, match="full identity mismatch"):
        merge_posted_sale_delta_manifest(base_state(), payload)

    payload = manifest()
    payload["posted_sale_rows"][0]["canonical_lot_id"] = "caller-chosen-lot"
    rehash(payload)
    with pytest.raises(ValueError, match="not deterministic"):
        merge_posted_sale_delta_manifest(base_state(), payload)


def test_source_receipt_payload_hash_and_provisional_proof_are_verified():
    payload = manifest()
    payload["source_receipts"][0]["payload"]["row_count"] = 999
    payload["source_hashes"]["source_receipts_sha256"] = sha(payload["source_receipts"])
    rehash(payload)
    with pytest.raises(ValueError, match="receipt payload hash mismatch|immutable timestamp envelope"):
        merge_posted_sale_delta_manifest(base_state(), payload)


def test_stale_receipt_and_non_buy_active_parent_are_rejected():
    payload = manifest()
    payload["source_receipts"][0]["generated_at"] = "2026-10-06T06:00:00+02:00"
    payload["source_receipts"][0]["observed_at"] = "2026-10-06T06:00:00+02:00"
    rehash_receipts(payload)
    with pytest.raises(ValueError, match="receipt is stale"):
        merge_posted_sale_delta_manifest(base_state(), payload)

    payload = manifest()
    active = next(
        receipt
        for receipt in payload["source_receipts"]
        if receipt["role"] == "NATIVE_ACTIVE_PARENT_BEFORE"
    )
    active["payload"]["side"] = "SELL"
    rehash_receipts(payload)
    with pytest.raises(ValueError, match="field mismatch for side"):
        merge_posted_sale_delta_manifest(base_state(), payload)


def test_terminal_quantity_requires_explicit_semantic_closure_evidence():
    payload = manifest()
    row = payload["posted_sale_rows"][0]
    row["terminal_closure_quantity_exact"] = "1"
    row["remaining_open_quantity_exact"] = "3"
    rehash(payload)
    with pytest.raises(ValueError, match="terminal closure evidence quantity parity"):
        merge_posted_sale_delta_manifest(base_state(), payload)

    closure = {
        "closure_id": "closure-1",
        "decision_id": "decision-1",
        "quantity_exact": "1",
        "selected_outcome": "NO_REENTRY",
        "decided_at": "2026-10-07T07:30:00+02:00",
        "expires_at": "2026-10-08T07:30:00+02:00",
        "contradiction_status": "NONE",
        "validator_complete": True,
        "validator_name": "terminal-closure-v4",
        "validated_at": "2026-10-07T07:31:00+02:00",
        "evidence_receipt_id": "closure-receipt-1",
    }
    row["terminal_closures"] = [closure]
    row["source_receipt_ids"].append("closure-receipt-1")
    receipt = {
        "receipt_id": "closure-receipt-1",
        "role": "TERMINAL_CLOSURE_DECISION",
        "source_artifact": "terminal-decision-snapshot",
        "generated_at": "2026-10-07T07:31:00+02:00",
        "payload": {
            "tenant_session_id": row["tenant_session_id"],
            "account_id": row["account_id"],
            "orderbook_id": row["orderbook_id"],
            "closure_id": closure["closure_id"],
            "decision_id": closure["decision_id"],
            "transaction_id": row["transaction_id"],
            "quantity_exact": "1",
            "selected_outcome": "NO_REENTRY",
                "decided_at": closure["decided_at"],
                "expires_at": closure["expires_at"],
                "contradiction_status": "NONE",
                "validator_complete": True,
                "validator_name": closure["validator_name"],
                "validated_at": closure["validated_at"],
        },
    }
    payload["source_receipts"].append(receipt)
    rehash_receipts(payload)
    result = merge_posted_sale_delta_manifest(base_state(), payload)
    assert result["terminal_closures"][-1]["closure_id"] == "closure-1"


def test_terminal_closure_exact_replay_and_validator_metadata_are_bound():
    payload = terminal_manifest()
    first = merge_posted_sale_delta_manifest(base_state(), payload)
    second = merge_posted_sale_delta_manifest(first, payload)
    assert second["terminal_closures"] == first["terminal_closures"]
    assert second["posted_sale_delta_verification"][
        "already_present_sale_count"
    ] == 1

    expired = terminal_manifest()
    closure = expired["posted_sale_rows"][0]["terminal_closures"][0]
    closure["expires_at"] = "2026-10-25T07:30:00+02:00"
    receipt = next(
        item
        for item in expired["source_receipts"]
        if item["role"] == "TERMINAL_CLOSURE_DECISION"
    )
    receipt["payload"]["expires_at"] = closure["expires_at"]
    rehash_receipts(expired)
    with pytest.raises(ValueError, match="terminal closure chronology"):
        merge_posted_sale_delta_manifest(base_state(), expired)

    contradicted = terminal_manifest()
    closure = contradicted["posted_sale_rows"][0]["terminal_closures"][0]
    closure["contradiction_status"] = "CONTRADICTED"
    receipt = next(
        item
        for item in contradicted["source_receipts"]
        if item["role"] == "TERMINAL_CLOSURE_DECISION"
    )
    receipt["payload"]["contradiction_status"] = "CONTRADICTED"
    rehash_receipts(contradicted)
    with pytest.raises(ValueError, match="terminal closure chronology"):
        merge_posted_sale_delta_manifest(base_state(), contradicted)


def test_provisional_identity_coexistence_and_duplicate_factor_proofs_reject():
    state = base_state()
    state["effective_lineages"][0]["sale_lot_ids"].append("provisional-sell-2")
    payload = manifest(state=state)
    proof = payload["posted_sale_rows"][0]["provisional_replacement_proof"]
    proof["membership_set_sha256"] = sha(["provisional-sell-2"])
    rehash(payload)
    with pytest.raises(ValueError, match="still coexists"):
        merge_posted_sale_delta_manifest(state, payload)

    payload = manifest()
    row = payload["posted_sale_rows"][0]
    row["raw_sold_quantity_exact"] = "3"
    row["quantity_normalization_factor_exact"] = "2"
    row["corporate_action_normalization_proof"] = {"resolution_id": "split-1"}
    row["canonical_lot_id"] = deterministic_posted_sale_lot_id(row)
    sale = next(r for r in payload["source_receipts"] if r["role"] == "NATIVE_POSTED_SALE")
    sale["payload"]["quantity_exact"] = "3"
    rehash_receipts(payload)
    proof_row = normalization_resolution(payload)["normalization_proofs"][0]
    resolution = {
        "artifact": "PORTFOLIO_R132_CORPORATE_ACTION_LINEAGE_RESOLUTION",
        "normalization_proofs": [proof_row, copy.deepcopy(proof_row)],
    }
    with pytest.raises(ValueError, match="proof key is duplicated"):
        merge_posted_sale_delta_manifest(
            base_state(), payload, corporate_action_resolution=resolution
        )

    payload = manifest()
    payload["posted_sale_rows"][0]["provisional_replacement_proof"][
        "transaction_id"
    ] = "wrong"
    rehash(payload)
    with pytest.raises(ValueError, match="provisional replacement proof"):
        merge_posted_sale_delta_manifest(base_state(), payload)


def test_all_factors_require_authoritative_applicable_proof():
    payload = manifest()
    with pytest.raises(ValueError, match="authoritative normalization proof"):
        merge_posted_sale_delta_manifest(
            base_state(),
            payload,
            corporate_action_resolution={
                "artifact": "PORTFOLIO_R132_CORPORATE_ACTION_LINEAGE_RESOLUTION",
                "normalization_proofs": [],
            },
        )

    payload = manifest()
    row = payload["posted_sale_rows"][0]
    row["raw_sold_quantity_exact"] = "3"
    row["quantity_normalization_factor_exact"] = "2"
    row["corporate_action_normalization_proof"] = {"resolution_id": "split-1"}
    row["canonical_lot_id"] = deterministic_posted_sale_lot_id(row)
    sale_receipt = next(
        receipt
        for receipt in payload["source_receipts"]
        if receipt["receipt_id"] == row["native_sale_receipt_id"]
    )
    sale_receipt["payload"]["quantity_exact"] = "3"
    rehash_receipts(payload)
    resolution = normalization_resolution(payload)
    result = merge_posted_sale_delta_manifest(
        base_state(), payload, corporate_action_resolution=resolution
    )
    assert result["immutable_sale_lots"][-1]["quantity_normalization_factor_exact"] == "2"

    future = normalization_resolution(payload)
    future["normalization_proofs"][0]["effective_at"] = (
        "2026-10-03T00:00:00+02:00"
    )
    with pytest.raises(ValueError, match="not applicable|missing or conflicting"):
        merge_posted_sale_delta_manifest(
            base_state(), payload, corporate_action_resolution=future
        )

    unrelated = normalization_resolution(payload)
    unrelated["normalization_proofs"][0]["effective_lineage_id"] = "other-lineage"
    with pytest.raises(ValueError, match="authoritative normalization proof"):
        merge_posted_sale_delta_manifest(
            base_state(), payload, corporate_action_resolution=unrelated
        )


def test_partial_fill_decrements_source_allocation_and_lot_exactly():
    payload = manifest(rows=[], transitions=[transition(quantity="2")])
    result = merge_posted_sale_delta_manifest(base_state(), payload)
    assert result["active_recovery_sources"][0]["source_quantity_exact"] == "2"
    assert result["active_recovery_sources"][0]["allocated_recovery_quantity_exact"] == "2"
    assert result["active_recovery_allocations"][0]["quantity_exact"] == "2"
    lot = result["immutable_sale_lots"][0]
    assert lot["active_recovery_quantity_exact"] == "2"
    assert lot["qualifying_filled_quantity_exact"] == "2"
    assert lot["remaining_open_quantity_exact"] == "6"


def test_multiple_fills_chain_prior_after_to_fresh_monotonic_before():
    first = transition(quantity="2", fill_id="fill-first", buy_id="buy-first")
    first["source_quantity_exact"] = "4"
    second = transition(quantity="2", fill_id="fill-second", buy_id="buy-second")
    second.update(
        {
            "buy_timestamp": "2026-10-03T15:40:00+02:00",
            "source_quantity_exact": "2",
            "active_parent_before_receipt_id": "active-before-second",
            "before_remaining_quantity_exact": "2",
            "before_status": "PARTIALLY_FILLED",
            "before_sequence": 50,
            "before_state_timestamp": "2026-10-03T15:35:00+02:00",
            "fill_sequence": 60,
            "source_receipt_ids": ["active-before-second", "fill-buy-second"],
            "source_lifecycle_after": {
                "status": "RETIRED_FILLED",
                "remaining_source_quantity_exact": "0",
                "remaining_allocated_quantity_exact": "0",
                "remaining_allocation_quantity_exact": "0",
                "active_parent_after_receipt_id": None,
            },
        }
    )
    payload = manifest(rows=[], transitions=[first, second])
    result = merge_posted_sale_delta_manifest(base_state(), payload)
    assert result["active_recovery_sources"] == []
    assert len(result["buy_sources"]) == 2

    stale = copy.deepcopy(payload)
    second_row = stale["active_to_fill_transitions"][1]
    second_row["active_parent_before_receipt_id"] = "active-stop-1"
    second_row["source_receipt_ids"][0] = "active-stop-1"
    rehash(stale)
    with pytest.raises(ValueError, match="field mismatch|reused|chained"):
        merge_posted_sale_delta_manifest(base_state(), stale)


def test_transition_exact_replay_is_noop_and_conflict_is_rejected():
    payload = manifest(rows=[], transitions=[transition()])
    first = merge_posted_sale_delta_manifest(base_state(), payload)
    second = merge_posted_sale_delta_manifest(first, payload)
    assert second["buy_sources"] == first["buy_sources"]
    assert second["qualifying_fill_allocations"] == first[
        "qualifying_fill_allocations"
    ]
    assert second["posted_sale_delta_verification"][
        "already_present_transition_count"
    ] == 1

    conflict = copy.deepcopy(payload)
    conflict["active_to_fill_transitions"][0]["source_quantity_exact"] = "5"
    rehash(conflict)
    with pytest.raises(ValueError):
        merge_posted_sale_delta_manifest(first, conflict)


def test_cumulative_transition_overallocation_rejects_without_mutation():
    state = base_state()
    before = copy.deepcopy(state)
    transitions = [
        transition(quantity="3", fill_id="fill-a", buy_id="buy-a"),
        transition(quantity="3", fill_id="fill-b", buy_id="buy-b"),
    ]
    payload = manifest(state=state, rows=[], transitions=transitions)
    with pytest.raises(ValueError, match="overallocation"):
        merge_posted_sale_delta_manifest(state, payload)
    assert state == before


def test_one_native_buy_source_can_fill_multiple_lot_allocations_with_total_parity():
    state = base_state()
    second_lot = copy.deepcopy(state["immutable_sale_lots"][0])
    second_lot.update(
        {
            "sale_lot_id": "lot-2",
            "sale_transaction_id": "sell-2",
            "sold_quantity_exact": "8",
            "normalized_sold_quantity_exact": "8",
            "qualifying_filled_quantity_exact": "0",
            "active_recovery_quantity_exact": "4",
            "remaining_open_quantity_exact": "4",
        }
    )
    state["immutable_sale_lots"].append(second_lot)
    state["active_recovery_sources"][0].update(
        {
            "source_quantity_exact": "8",
            "allocated_recovery_quantity_exact": "8",
        }
    )
    state["active_recovery_allocations"].append(
        {
            "allocation_id": "active-2",
            "active_recovery_source_id": "stop-1",
            "effective_lineage_id": "lineage-1",
            "sale_lot_id": "lot-2",
            "quantity_exact": "4",
        }
    )
    first = transition(quantity="4", fill_id="fill-a", buy_id="buy-shared")
    first["source_quantity_exact"] = "8"
    first["source_lifecycle_after"] = {
        "status": "RETIRED_FILLED",
        "remaining_source_quantity_exact": "0",
        "remaining_allocated_quantity_exact": "0",
        "remaining_allocation_quantity_exact": "0",
        "active_parent_after_receipt_id": None,
    }
    second = transition(quantity="4", fill_id="fill-b", buy_id="buy-shared")
    second.update(
        {
            "sale_lot_id": "lot-2",
            "active_recovery_allocation_id": "active-2",
            "source_quantity_exact": "8",
        }
    )
    payload = manifest(state=state, rows=[], transitions=[first, second])
    result = merge_posted_sale_delta_manifest(state, payload)
    assert len(result["buy_sources"]) == 1
    assert result["buy_sources"][0]["source_quantity_exact"] == "8"
    assert len(result["qualifying_fill_allocations"]) == 2
    assert result["active_recovery_sources"] == []
    assert result["active_recovery_allocations"] == []


def test_new_sale_and_its_current_fill_apply_in_one_manifest():
    row = posted_row()
    item = transition(quantity="2", fill_id="fill-new", buy_id="buy-new")
    item.update(
        {
            "source_identity_id": row["source_identity_id"],
            "effective_lineage_id": row["effective_lineage_id"],
            "sale_lot_id": row["canonical_lot_id"],
            "active_recovery_source_id": row["active_recovery_source_id"],
            "active_recovery_allocation_id": row[
                "active_recovery_allocation_id"
            ],
            "source_quantity_exact": "2",
            "native_child_order_id": row["native_child_order_id"],
            "active_parent_before_receipt_id": row[
                "native_active_parent_receipt_id"
            ],
            "source_receipt_ids": [
                row["native_active_parent_receipt_id"],
                "fill-buy-new",
            ],
        }
    )
    item["source_lifecycle_after"] = {
        "status": "RETIRED_FILLED",
        "remaining_source_quantity_exact": "0",
        "remaining_allocated_quantity_exact": "0",
        "remaining_allocation_quantity_exact": "0",
        "active_parent_after_receipt_id": None,
    }
    payload = manifest(rows=[row], transitions=[item])
    result = merge_posted_sale_delta_manifest(base_state(), payload)
    inserted = next(
        lot
        for lot in result["immutable_sale_lots"]
        if lot["sale_lot_id"] == row["canonical_lot_id"]
    )
    assert inserted["active_recovery_quantity_exact"] == "0"
    assert inserted["qualifying_filled_quantity_exact"] == "2"
    assert inserted["remaining_open_quantity_exact"] == "4"


@pytest.mark.parametrize(
    "outcome", ["BUILD_REVIEW", "NON_STOP_ELIGIBLE", "UNKNOWN", ""]
)
def test_terminal_selected_outcome_is_a_strict_closure_enum(outcome):
    payload = terminal_manifest()
    closure = payload["posted_sale_rows"][0]["terminal_closures"][0]
    closure["selected_outcome"] = outcome
    receipt = next(
        item
        for item in payload["source_receipts"]
        if item["receipt_id"] == closure["evidence_receipt_id"]
    )
    receipt["payload"]["selected_outcome"] = outcome
    rehash_receipts(payload)
    with pytest.raises(ValueError, match="terminal closure chronology"):
        merge_posted_sale_delta_manifest(base_state(), payload)


def test_manifest_and_every_receipt_generated_time_are_fresh_to_evaluation():
    payload = manifest()
    payload["generated_at"] = "2026-10-07T07:00:00+02:00"
    payload["observed_at"] = "2026-10-07T08:55:00+02:00"
    for receipt in payload["source_receipts"]:
        receipt["generated_at"] = "2026-10-07T08:55:00+02:00"
        receipt["observed_at"] = "2026-10-07T08:55:00+02:00"
    rehash_receipts(payload)
    with pytest.raises(ValueError, match="observation is stale"):
        _merge_posted_sale_delta_manifest(
            base_state(),
            payload,
            corporate_action_resolution=normalization_resolution(payload),
            evaluation_time="2026-10-07T09:00:01+02:00",
            verified_source_artifacts=verified_bindings(payload),
        )

    payload = manifest()
    payload["source_receipts"][0]["generated_at"] = "2026-10-07T06:00:00+02:00"
    payload["source_receipts"][0]["observed_at"] = "2026-10-07T08:00:00+02:00"
    rehash_receipts(payload)
    with pytest.raises(ValueError, match="source receipt is stale"):
        _merge_posted_sale_delta_manifest(
            base_state(),
            payload,
            corporate_action_resolution=normalization_resolution(payload),
            evaluation_time="2026-10-07T08:00:01+02:00",
            verified_source_artifacts=verified_bindings(payload),
        )


def test_active_validity_is_compared_to_trusted_evaluation_time():
    payload = manifest()
    active = next(
        item
        for item in payload["source_receipts"]
        if item["role"] == "NATIVE_ACTIVE_PARENT_BEFORE"
    )
    active["payload"]["valid_until"] = "2026-10-07T08:10:00+02:00"
    rehash_receipts(payload)
    with pytest.raises(ValueError, match="active parent is expired"):
        _merge_posted_sale_delta_manifest(
            base_state(),
            payload,
            corporate_action_resolution=normalization_resolution(payload),
            evaluation_time="2026-10-07T08:30:00+02:00",
            verified_source_artifacts=verified_bindings(payload),
        )


def test_outer_timestamp_rehash_cannot_replace_immutable_source_envelope():
    payload = manifest()
    bindings = verified_bindings(payload)
    receipt = payload["source_receipts"][0]
    receipt["generated_at"] = "2026-10-07T07:59:00+02:00"
    receipt["observed_at"] = "2026-10-07T07:59:00+02:00"
    payload["source_hashes"]["source_receipts_sha256"] = sha(
        payload["source_receipts"]
    )
    rehash(payload)
    with pytest.raises(ValueError, match="immutable timestamp envelope|artifact binding"):
        _merge_posted_sale_delta_manifest(
            base_state(),
            payload,
            corporate_action_resolution=normalization_resolution(payload),
            evaluation_time=payload["observed_at"],
            verified_source_artifacts=bindings,
        )


def test_same_resolution_can_prove_two_exact_transactions_without_key_collision():
    first = posted_row()
    first["corporate_action_normalization_proof"] = {"resolution_id": "shared"}
    first["canonical_lot_id"] = deterministic_posted_sale_lot_id(first)
    second = copy.deepcopy(first)
    second.update(
        {
            "transaction_id": "sell-3",
            "trade_timestamp": "2026-10-02T15:05:00+02:00",
            "active_recovery_quantity_exact": "0",
            "remaining_open_quantity_exact": "6",
            "active_recovery_source_id": "",
            "active_recovery_allocation_id": "",
            "native_sale_receipt_id": "sale-sell-3",
            "native_active_parent_receipt_id": "",
            "native_child_order_id": "",
            "source_receipt_ids": ["sale-sell-3"],
            "replaces_provisional_identity": "provisional-sell-3",
        }
    )
    second["canonical_lot_id"] = deterministic_posted_sale_lot_id(second)
    second["provisional_replacement_proof"] = {
        "provisional_identity": "provisional-sell-3",
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "9010",
        "transaction_id": "sell-3",
        "evidence_receipt_id": "sale-sell-3",
        "membership_action": "ASSERT_ABSENT",
        "membership_set_sha256": sha([]),
    }
    payload = manifest(rows=[first, second])
    result = merge_posted_sale_delta_manifest(
        base_state(), payload, corporate_action_resolution=normalization_resolution(payload)
    )
    assert {"sell-2", "sell-3"}.issubset(
        {item["sale_transaction_id"] for item in result["immutable_sale_lots"]}
    )


def test_overlapping_normalization_proofs_cannot_conflict_across_resolution_ids():
    payload = manifest()
    resolution = normalization_resolution(payload)
    conflict = copy.deepcopy(resolution["normalization_proofs"][0])
    conflict["resolution_id"] = "different-resolution"
    conflict["quantity_normalization_factor_exact"] = "2"
    resolution["normalization_proofs"].append(conflict)
    with pytest.raises(ValueError, match="missing or conflicting"):
        merge_posted_sale_delta_manifest(
            base_state(), payload, corporate_action_resolution=resolution
        )

    agreement = copy.deepcopy(resolution)
    agreement["normalization_proofs"][1]["quantity_normalization_factor_exact"] = "1"
    result = merge_posted_sale_delta_manifest(
        base_state(), payload, corporate_action_resolution=agreement
    )
    assert result["immutable_sale_lots"][-1]["sale_transaction_id"] == "sell-2"


def test_chained_fill_rejects_nonincreasing_state_timestamp_even_with_new_sequence():
    first = transition(quantity="2", fill_id="fill-first", buy_id="buy-first")
    first["source_quantity_exact"] = "4"
    second = transition(quantity="2", fill_id="fill-second", buy_id="buy-second")
    second.update(
        {
            "buy_timestamp": "2026-10-03T15:40:00+02:00",
            "source_quantity_exact": "2",
            "active_parent_before_receipt_id": "active-before-second",
            "before_remaining_quantity_exact": "2",
            "before_status": "PARTIALLY_FILLED",
            "before_sequence": 50,
            "before_state_timestamp": "2026-10-03T15:31:00+02:00",
            "fill_sequence": 60,
            "source_receipt_ids": ["active-before-second", "fill-buy-second"],
            "source_lifecycle_after": {
                "status": "RETIRED_FILLED",
                "remaining_source_quantity_exact": "0",
                "remaining_allocated_quantity_exact": "0",
                "remaining_allocation_quantity_exact": "0",
                "active_parent_after_receipt_id": None,
            },
        }
    )
    payload = manifest(rows=[], transitions=[first, second])
    with pytest.raises(ValueError, match="chained before snapshot"):
        merge_posted_sale_delta_manifest(base_state(), payload)


def test_versioned_publication_switches_one_atomic_pointer(tmp_path):
    first = _publish_versioned_governance_release(
        tmp_path, "canonical.json", "mirror.json", {"v": 1}, {"v": 1},
        expected_current_release_id="ABSENT",
    )
    assert json.loads((tmp_path / "current" / "canonical.json").read_text()) == {
        "v": 1
    }
    second = _publish_versioned_governance_release(
        tmp_path, "canonical.json", "mirror.json", {"v": 2}, {"v": 2},
        expected_current_release_id=first["release_id"],
    )
    assert first["release_id"] != second["release_id"]
    assert json.loads((tmp_path / "current" / "canonical.json").read_text()) == {
        "v": 2
    }
    assert json.loads((tmp_path / "current" / "mirror.json").read_text()) == {
        "v": 2
    }


def test_publication_receipt_binds_manifest_files_rows_and_immutable_copies(tmp_path):
    payload = manifest()
    manifest_raw = json.dumps(payload, indent=2).encode() + b"\n"
    bindings = verified_bindings(payload)
    evidence = {
        "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
        "manifest_bytes_base64": base64.b64encode(manifest_raw).decode("ascii"),
        "receipt_artifacts": [
            {
                "receipt_id": receipt_id,
                "manifest_receipt_sha256": sha(
                    next(
                        row
                        for row in payload["source_receipts"]
                        if row["receipt_id"] == receipt_id
                    )
                ),
                **copy.deepcopy(binding),
            }
            for receipt_id, binding in sorted(bindings.items())
        ],
    }
    published = _publish_versioned_governance_release(
        tmp_path,
        "canonical.json",
        "mirror.json",
        {"v": 1},
        {"v": 1},
        expected_current_release_id="ABSENT",
        publication_evidence=evidence,
    )
    pinned = read_pinned_governance_release(tmp_path)
    assert pinned["release_id"] == published["release_id"]
    assert pinned["receipt"]["posted_sale_evidence"] == evidence

    publication_path = Path(published["release_dir"]) / "publication.json"
    tampered = json.loads(publication_path.read_text())
    tampered["posted_sale_evidence"]["manifest_sha256"] = "b" * 64
    publication_path.write_text(json.dumps(tampered) + "\n")
    with pytest.raises(ValueError, match="evidence is incomplete|release identity"):
        read_pinned_governance_release(tmp_path)


def test_publication_rejects_active_to_revoked_manifest_rehash_against_active_source(tmp_path):
    payload = manifest()
    preserved = verified_bindings(payload)
    active = next(
        receipt
        for receipt in payload["source_receipts"]
        if receipt["role"] == "NATIVE_ACTIVE_PARENT_BEFORE"
    )
    active["payload"]["status"] = "REVOKED"
    active["sha256"] = sha(active["payload"])
    payload["source_hashes"]["source_receipts_sha256"] = sha(
        payload["source_receipts"]
    )
    rehash(payload)
    manifest_raw = json.dumps(payload, indent=2).encode() + b"\n"
    evidence = {
        "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
        "manifest_bytes_base64": base64.b64encode(manifest_raw).decode("ascii"),
        "receipt_artifacts": [
            {
                "receipt_id": receipt_id,
                "manifest_receipt_sha256": sha(
                    next(
                        row
                        for row in payload["source_receipts"]
                        if row["receipt_id"] == receipt_id
                    )
                ),
                **copy.deepcopy(binding),
            }
            for receipt_id, binding in sorted(preserved.items())
        ],
    }
    with pytest.raises(ValueError, match="publication receipt evidence is invalid"):
        _publish_versioned_governance_release(
            tmp_path,
            "canonical.json",
            "mirror.json",
            {"v": 1},
            {"v": 1},
            expected_current_release_id="ABSENT",
            publication_evidence=evidence,
        )


def test_empty_schema_two_delta_publishes_without_base_canonical_receipt(tmp_path):
    assert "BASE_CANONICAL" not in POSTED_SALE_RECEIPT_ROLES
    payload = manifest(rows=[], transitions=[])
    result = merge_posted_sale_delta_manifest(base_state(), payload)
    assert result["immutable_sale_lots"] == base_state()["immutable_sale_lots"]
    assert payload["source_receipts"] == []
    manifest_raw = json.dumps(payload, indent=2).encode() + b"\n"
    evidence = {
        "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
        "manifest_bytes_base64": base64.b64encode(manifest_raw).decode("ascii"),
        "receipt_artifacts": [],
    }
    published = _publish_versioned_governance_release(
        tmp_path,
        "canonical.json",
        "mirror.json",
        {"state": "unchanged"},
        {"state": "unchanged"},
        expected_current_release_id="ABSENT",
        publication_evidence=evidence,
    )
    pinned = read_pinned_governance_release(tmp_path)
    assert pinned["release_id"] == published["release_id"]
    assert pinned["receipt"]["posted_sale_evidence"]["receipt_artifacts"] == []


def test_empty_schema_two_delta_rejects_orphan_receipts_in_merge_and_publication(
    tmp_path,
):
    payload = manifest()
    bindings = verified_bindings(payload)
    payload["posted_sale_rows"] = []
    payload["active_to_fill_transitions"] = []
    rehash(payload)
    with pytest.raises(ValueError, match="emptiness is inconsistent"):
        _merge_posted_sale_delta_manifest(
            base_state(),
            payload,
            corporate_action_resolution=normalization_resolution(payload),
            evaluation_time=payload["observed_at"],
            verified_source_artifacts=bindings,
        )
    with pytest.raises(ValueError, match="publication manifest arrays are invalid"):
        _publish_versioned_governance_release(
            tmp_path,
            "canonical.json",
            "mirror.json",
            {"state": "unchanged"},
            {"state": "unchanged"},
            expected_current_release_id="ABSENT",
            publication_evidence=publication_evidence(payload, bindings),
        )


def test_publication_rejects_manifest_selector_that_cannot_select_preserved_row(
    tmp_path,
):
    payload = manifest()
    bindings = verified_bindings(payload)
    sale_receipt = next(
        receipt
        for receipt in payload["source_receipts"]
        if receipt["role"] == "NATIVE_POSTED_SALE"
    )
    sale_receipt["source_row_identity"] = {"receipt_id": "nonexistent-row"}
    payload["source_hashes"]["source_receipts_sha256"] = sha(
        payload["source_receipts"]
    )
    rehash(payload)
    with pytest.raises(ValueError, match="publication receipt evidence is invalid"):
        _publish_versioned_governance_release(
            tmp_path,
            "canonical.json",
            "mirror.json",
            {"v": 1},
            {"v": 1},
            expected_current_release_id="ABSENT",
            publication_evidence=publication_evidence(payload, bindings),
        )


def test_pinned_reader_rejects_rehashed_manifest_selector_bypass(tmp_path):
    payload = manifest()
    published = _publish_versioned_governance_release(
        tmp_path,
        "canonical.json",
        "mirror.json",
        {"v": 1},
        {"v": 1},
        expected_current_release_id="ABSENT",
        publication_evidence=publication_evidence(payload),
    )
    publication_path = Path(published["release_dir"]) / "publication.json"
    publication = json.loads(publication_path.read_text())
    evidence = publication["posted_sale_evidence"]
    preserved_manifest = json.loads(
        base64.b64decode(evidence["manifest_bytes_base64"])
    )
    sale_receipt = next(
        receipt
        for receipt in preserved_manifest["source_receipts"]
        if receipt["role"] == "NATIVE_POSTED_SALE"
    )
    sale_receipt["source_row_identity"] = {"receipt_id": "nonexistent-row"}
    preserved_manifest["source_hashes"]["source_receipts_sha256"] = sha(
        preserved_manifest["source_receipts"]
    )
    rehash(preserved_manifest)
    manifest_raw = json.dumps(preserved_manifest, indent=2).encode() + b"\n"
    evidence["manifest_bytes_base64"] = base64.b64encode(manifest_raw).decode(
        "ascii"
    )
    evidence["manifest_sha256"] = hashlib.sha256(manifest_raw).hexdigest()
    artifact = next(
        item
        for item in evidence["receipt_artifacts"]
        if item["receipt_id"] == sale_receipt["receipt_id"]
    )
    artifact["manifest_receipt_sha256"] = sha(sale_receipt)
    publication_path.write_text(json.dumps(publication, indent=2) + "\n")
    with pytest.raises(ValueError, match="publication receipt evidence is invalid"):
        read_pinned_governance_release(tmp_path)


def test_publication_rejects_rehashed_source_without_snapshot_id(tmp_path):
    payload = manifest()
    bindings = verified_bindings(payload)
    sale_receipt = next(
        receipt
        for receipt in payload["source_receipts"]
        if receipt["role"] == "NATIVE_POSTED_SALE"
    )
    receipt_id = sale_receipt["receipt_id"]
    binding = bindings[receipt_id]
    source_copy = copy.deepcopy(binding["source_artifact_copy"])
    source_copy["snapshot_identity"].pop("snapshot_id")
    source_raw = json.dumps(source_copy, indent=2).encode() + b"\n"
    binding["source_artifact_copy"] = source_copy
    binding["source_artifact_bytes_base64"] = base64.b64encode(source_raw).decode(
        "ascii"
    )
    binding["source_file_sha256"] = hashlib.sha256(source_raw).hexdigest()
    sale_receipt["source_snapshot_identity"].pop("snapshot_id")
    sale_receipt["source_file_sha256"] = binding["source_file_sha256"]
    payload["source_hashes"]["source_receipts_sha256"] = sha(
        payload["source_receipts"]
    )
    rehash(payload)
    with pytest.raises(ValueError, match="publication receipt origin is invalid"):
        _publish_versioned_governance_release(
            tmp_path,
            "canonical.json",
            "mirror.json",
            {"v": 1},
            {"v": 1},
            expected_current_release_id="ABSENT",
            publication_evidence=publication_evidence(payload, bindings),
        )


def test_publication_rejects_arbitrary_manifest_envelope_and_internal_hashes(
    tmp_path,
):
    cases = []
    invalid_artifact = manifest(rows=[], transitions=[])
    invalid_artifact["artifact"] = "NOT_A_POSTED_SALE_MANIFEST"
    rehash(invalid_artifact)
    cases.append(invalid_artifact)
    invalid_schema = manifest(rows=[], transitions=[])
    invalid_schema["schema_version"] = 999
    rehash(invalid_schema)
    cases.append(invalid_schema)
    invalid_authority = manifest(rows=[], transitions=[])
    invalid_authority["authority"]["trade_authority"] = True
    rehash(invalid_authority)
    cases.append(invalid_authority)
    invalid_hash = manifest(rows=[], transitions=[])
    invalid_hash["source_hashes"]["posted_sale_rows_sha256"] = "0" * 64
    content = copy.deepcopy(invalid_hash)
    content["source_hashes"].pop("manifest_content_sha256")
    invalid_hash["source_hashes"]["manifest_content_sha256"] = sha(content)
    cases.append(invalid_hash)
    for index, payload in enumerate(cases):
        with pytest.raises(ValueError, match="publication manifest"):
            _publish_versioned_governance_release(
                tmp_path / str(index),
                "canonical.json",
                "mirror.json",
                {"v": 1},
                {"v": 1},
                expected_current_release_id="ABSENT",
                publication_evidence=publication_evidence(payload),
            )


def test_publication_evidence_durably_reconstructs_manifest_and_source_artifacts(tmp_path):
    payload = manifest()
    manifest_raw = json.dumps(payload, indent=2).encode() + b"\n"
    bindings = verified_bindings(payload)
    evidence = {
        "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
        "manifest_bytes_base64": base64.b64encode(manifest_raw).decode("ascii"),
        "receipt_artifacts": [
            {
                "receipt_id": receipt_id,
                "manifest_receipt_sha256": sha(
                    next(
                        row
                        for row in payload["source_receipts"]
                        if row["receipt_id"] == receipt_id
                    )
                ),
                **copy.deepcopy(binding),
            }
            for receipt_id, binding in sorted(bindings.items())
        ],
    }
    reconstruction = tmp_path / "reconstruction"
    reconstruction.mkdir()
    reconstructed_manifest = reconstruction / "manifest.json"
    reconstructed_manifest.write_bytes(base64.b64decode(evidence["manifest_bytes_base64"]))
    reconstructed_payload = json.loads(reconstructed_manifest.read_text())
    for item in evidence["receipt_artifacts"]:
        source = reconstruction / f"{item['receipt_id']}.json"
        source.write_bytes(base64.b64decode(item["source_artifact_bytes_base64"]))
        manifest_receipt = next(
            row
            for row in reconstructed_payload["source_receipts"]
            if row["receipt_id"] == item["receipt_id"]
        )
        manifest_receipt["source_path"] = source.name
    reconstructed_manifest.write_text(json.dumps(reconstructed_payload, indent=2) + "\n")
    verified = _load_receipt_source_artifacts(
        reconstructed_payload, reconstructed_manifest
    )
    assert set(verified) == {
        row["receipt_id"] for row in reconstructed_payload["source_receipts"]
    }


def test_pointer_swap_failure_keeps_previous_pair_visible(tmp_path, monkeypatch):
    from scripts import enrich_r17_economic_classification as module

    first = _publish_versioned_governance_release(
        tmp_path, "canonical.json", "mirror.json", {"v": 1}, {"v": 1},
        expected_current_release_id="ABSENT",
    )
    real_replace = module.os.replace

    def fail_pointer(source, target):
        if Path(target) == tmp_path / "current":
            raise OSError("injected pointer crash")
        return real_replace(source, target)

    monkeypatch.setattr(module.os, "replace", fail_pointer)
    with pytest.raises(OSError, match="injected pointer crash"):
        _publish_versioned_governance_release(
            tmp_path, "canonical.json", "mirror.json", {"v": 2}, {"v": 2},
            expected_current_release_id=first["release_id"],
        )
    assert os.readlink(tmp_path / "current") == f"releases/{first['release_id']}"
    assert json.loads((tmp_path / "current" / "canonical.json").read_text()) == {
        "v": 1
    }
    assert json.loads((tmp_path / "current" / "mirror.json").read_text()) == {
        "v": 1
    }


def test_publication_reader_pins_one_release_and_writer_lock_cas(tmp_path, monkeypatch):
    from scripts import enrich_r17_economic_classification as module

    first = _publish_versioned_governance_release(
        tmp_path,
        "canonical.json",
        "mirror.json",
        {"v": 1},
        {"v": 1},
        expected_current_release_id="ABSENT",
    )
    with pytest.raises(RuntimeError, match="CAS conflict"):
        _publish_versioned_governance_release(
            tmp_path,
            "canonical.json",
            "mirror.json",
            {"v": 9},
            {"v": 9},
            expected_current_release_id="wrong-release",
        )

    lock_path = tmp_path / ".writer.lock"
    with lock_path.open("a+b") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="writer lock"):
            _publish_versioned_governance_release(
                tmp_path,
                "canonical.json",
                "mirror.json",
                {"v": 2},
                {"v": 2},
                expected_current_release_id=first["release_id"],
            )

    real_load = module._load_json_bytes_once
    switched = False

    def switch_after_pin(path):
        nonlocal switched
        if Path(path).name == "canonical.json" and not switched:
            switched = True
            _publish_versioned_governance_release(
                tmp_path,
                "canonical.json",
                "mirror.json",
                {"v": 2},
                {"v": 2},
                expected_current_release_id=first["release_id"],
            )
        return real_load(path)

    monkeypatch.setattr(module, "_load_json_bytes_once", switch_after_pin)
    pinned = read_pinned_governance_release(tmp_path)
    assert pinned["release_id"] == first["release_id"]
    assert pinned["canonical"] == {"v": 1}
    assert pinned["mirror"] == {"v": 1}
    assert os.readlink(tmp_path / "current") != f"releases/{first['release_id']}"


def test_receipt_input_is_hashed_and_parsed_from_one_byte_read():
    class OneRead:
        calls = 0

        def read_bytes(self):
            self.calls += 1
            if self.calls > 1:
                raise AssertionError("input was read more than once")
            return b'{"stable":true}'

        def __str__(self):
            return "one-read.json"

    source = OneRead()
    payload, digest = _load_json_bytes_once(source)
    assert payload == {"stable": True}
    assert digest == hashlib.sha256(b'{"stable":true}').hexdigest()
    assert source.calls == 1


def test_receipt_payload_is_bound_to_independently_loaded_native_row(tmp_path):
    payload = manifest()
    for receipt in payload["source_receipts"]:
        source = tmp_path / f"{receipt['receipt_id']}.json"
        source.write_bytes(source_artifact_bytes(receipt))
        receipt["source_path"] = source.name
        receipt["source_file_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    payload["source_hashes"]["source_receipts_sha256"] = sha(
        payload["source_receipts"]
    )
    rehash(payload)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(payload, indent=2) + "\n")
    verified = _load_receipt_source_artifacts(payload, manifest_path)
    result = _merge_posted_sale_delta_manifest(
        base_state(),
        payload,
        corporate_action_resolution=normalization_resolution(payload),
        evaluation_time=payload["observed_at"],
        verified_source_artifacts=verified,
    )
    assert result["posted_sale_delta_verification"]["source_hashes_verified"] is True

    active_receipt = next(
        receipt
        for receipt in payload["source_receipts"]
        if receipt["role"] == "NATIVE_ACTIVE_PARENT_BEFORE"
    )
    active_source = tmp_path / f"{active_receipt['receipt_id']}.json"
    active_source_raw = active_source.read_bytes()
    active_identity = copy.deepcopy(active_receipt["source_snapshot_identity"])
    stale_runtime_source = json.loads(active_source_raw)
    stale_runtime_source["snapshot_identity"]["runtime_instance_id"] = (
        "prior-runtime-instance"
    )
    active_source.write_text(json.dumps(stale_runtime_source, indent=2) + "\n")
    active_receipt["source_snapshot_identity"]["runtime_instance_id"] = (
        "prior-runtime-instance"
    )
    active_receipt["source_file_sha256"] = hashlib.sha256(
        active_source.read_bytes()
    ).hexdigest()
    with pytest.raises(ValueError, match="origin is not allowlisted"):
        _load_receipt_source_artifacts(payload, manifest_path)
    active_source.write_bytes(active_source_raw)
    active_receipt["source_snapshot_identity"] = active_identity
    active_receipt["source_file_sha256"] = hashlib.sha256(active_source_raw).hexdigest()

    source = tmp_path / f"{payload['source_receipts'][0]['receipt_id']}.json"
    original_source = json.loads(source.read_text())
    mutable = copy.deepcopy(original_source)
    mutable["authority"]["trade_authority"] = True
    source.write_text(json.dumps(mutable, indent=2) + "\n")
    payload["source_receipts"][0]["source_file_sha256"] = hashlib.sha256(
        source.read_bytes()
    ).hexdigest()
    with pytest.raises(ValueError, match="origin is not allowlisted"):
        _load_receipt_source_artifacts(payload, manifest_path)

    source.write_text(json.dumps(original_source, indent=2) + "\n")
    arbitrary = json.loads(source.read_text())
    arbitrary["artifact"] = "LOCAL_ARBITRARY_JSON"
    source.write_text(json.dumps(arbitrary, indent=2) + "\n")
    payload["source_receipts"][0]["source_file_sha256"] = hashlib.sha256(
        source.read_bytes()
    ).hexdigest()
    with pytest.raises(ValueError, match="origin is not allowlisted"):
        _load_receipt_source_artifacts(payload, manifest_path)

    source.write_text('{"rows":[]}\n')
    with pytest.raises(ValueError, match="file hash mismatch"):
        _load_receipt_source_artifacts(payload, manifest_path)


def test_verified_pair_staging_reparses_hashes_and_publishes(tmp_path):
    first_target = tmp_path / "canonical.json"
    second_target = tmp_path / "mirror.json"
    first_staged, first_hash = _stage_verified_json(first_target, {"value": 1})
    second_staged, second_hash = _stage_verified_json(second_target, {"value": 2})
    _publish_verified_json_pair(
        first_target, first_staged, second_target, second_staged
    )
    assert json.loads(first_target.read_text()) == {"value": 1}
    assert json.loads(second_target.read_text()) == {"value": 2}
    assert hashlib.sha256(first_target.read_bytes()).hexdigest() == first_hash
    assert hashlib.sha256(second_target.read_bytes()).hexdigest() == second_hash


def test_pair_publication_rolls_back_both_outputs_on_second_replace_failure(
    tmp_path, monkeypatch
):
    from scripts import enrich_r17_economic_classification as module

    first_target = tmp_path / "canonical.json"
    second_target = tmp_path / "mirror.json"
    first_target.write_text('{"old":1}\n')
    second_target.write_text('{"old":2}\n')
    first_staged, _ = _stage_verified_json(first_target, {"new": 1})
    second_staged, _ = _stage_verified_json(second_target, {"new": 2})
    real_replace = module.os.replace
    staged_promotions = 0

    def fail_second_staged_promotion(source, target):
        nonlocal staged_promotions
        if Path(source).suffix == ".staged":
            staged_promotions += 1
            if staged_promotions == 2:
                raise OSError("simulated second promotion failure")
        return real_replace(source, target)

    monkeypatch.setattr(module.os, "replace", fail_second_staged_promotion)
    with pytest.raises(OSError, match="second promotion failure"):
        _publish_verified_json_pair(
            first_target, first_staged, second_target, second_staged
        )
    assert json.loads(first_target.read_text()) == {"old": 1}
    assert json.loads(second_target.read_text()) == {"old": 2}


# V8R dynamic CLI fixture and end-to-end integration coverage
def _v8r_generate_cli_fixture(repo, proposal_root, run, legacy_canonical, corporate_base):
    import importlib.util
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from scripts.governance_scope import load_governance_scope

    run.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("v5", proposal_root / "scripts/enrich_r17_economic_classification.py")
    m = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(m)
    base = json.loads(legacy_canonical.read_text())
    primary = load_governance_scope().primary
    mappings = [
        item for item in base["source_identity_to_lineage_map"]
        if item.get("tenant_session_id") == primary.tenant_session_id
        and item.get("account_id") == primary.account_id
        and all(isinstance(item.get(key), str) and item[key] for key in (
            "orderbook_id", "source_identity_id", "effective_lineage_id",
        ))
    ]
    if not mappings:
        raise ValueError("private CLI fixture requires a canonical identity in the configured primary account")
    # The synthetic delta can use any existing identity; never remap the base.
    mapping = min(mappings, key=lambda item: (
        item["orderbook_id"], item["source_identity_id"], item["effective_lineage_id"],
    ))
    source_scope = {key: mapping[key] for key in (
        "tenant_session_id", "account_id", "orderbook_id",
    )}

    now = datetime.now(ZoneInfo("Europe/Stockholm")).replace(microsecond=0)
    stamp = lambda value: value.isoformat(timespec="seconds")
    sale_at = stamp(now - timedelta(minutes=20))
    decision_at = stamp(now - timedelta(minutes=18))
    validated_at = stamp(now - timedelta(minutes=17))
    before_at = stamp(now - timedelta(minutes=15))
    buy_at = stamp(now - timedelta(minutes=10))
    receipt_at = stamp(now - timedelta(minutes=2))
    manifest_at = stamp(now - timedelta(minutes=1))
    valid_until = stamp(now + timedelta(days=7))

    row = {
        **source_scope,
        "source_identity_id": mapping["source_identity_id"], "effective_lineage_id": mapping["effective_lineage_id"],
        "transaction_id": "v5-sale-nonempty-1", "trade_timestamp": sale_at, "side": "SELL",
        "raw_sold_quantity_exact": "1.5", "sold_quantity_exact": "3", "quantity_normalization_factor_exact": "2",
        "corporate_action_normalization_proof": {"resolution_id": "v5-factor-2"},
        "qualifying_filled_quantity_exact": "0", "active_recovery_quantity_exact": "1",
        "terminal_closure_quantity_exact": "1", "remaining_open_quantity_exact": "1",
        "active_recovery_source_id": "v5-parent-1", "active_recovery_allocation_id": "v5-active-alloc-1",
        "source_receipt_ids": ["v5-sale-receipt", "v5-parent-before", "v5-terminal-receipt"],
        "native_sale_receipt_id": "v5-sale-receipt", "native_active_parent_receipt_id": "v5-parent-before",
        "native_child_order_id": "v5-child-1",
        "terminal_closures": [{
            "closure_id": "v5-closure-1", "decision_id": "v5-decision-1", "quantity_exact": "1",
            "selected_outcome": "NO_REENTRY", "decided_at": decision_at, "expires_at": valid_until,
            "contradiction_status": "NONE", "validator_complete": True, "validator_name": "v5-cli-validator",
            "validated_at": validated_at, "evidence_receipt_id": "v5-terminal-receipt",
        }],
    }
    row["canonical_lot_id"] = m.deterministic_posted_sale_lot_id(row)
    transition = {
        **source_scope,
        "source_identity_id": mapping["source_identity_id"], "effective_lineage_id": mapping["effective_lineage_id"],
        "sale_lot_id": row["canonical_lot_id"], "active_recovery_source_id": "v5-parent-1",
        "active_recovery_allocation_id": "v5-active-alloc-1", "buy_transaction_id": "v5-buy-1",
        "buy_timestamp": buy_at, "fill_allocation_id": "v5-fill-alloc-1", "source_quantity_exact": "1",
        "filled_quantity_exact": "1", "source_receipt_ids": ["v5-parent-before", "v5-fill-receipt"],
        "active_parent_before_receipt_id": "v5-parent-before", "fill_receipt_id": "v5-fill-receipt",
        "native_child_order_id": "v5-child-1", "sale_sequence": 100,
        "source_lifecycle_after": {"status": "RETIRED_FILLED", "remaining_source_quantity_exact": "0",
            "remaining_allocated_quantity_exact": "0", "remaining_allocation_quantity_exact": "0",
            "active_parent_after_receipt_id": None},
    }
    native = [
        ("v5-sale-receipt", "NATIVE_POSTED_SALE", {**source_scope, "transaction_id": row["transaction_id"], "side": "SELL", "status": "POSTED", "quantity_exact": "1.5", "trade_timestamp": sale_at, "sequence": 100}),
        ("v5-parent-before", "NATIVE_ACTIVE_PARENT_BEFORE", {**source_scope, "active_recovery_source_id": "v5-parent-1", "side": "BUY", "status": "ACTIVE", "order_quantity_exact": "1", "remaining_quantity_exact": "1", "valid_until": valid_until, "parent_order_id": "v5-parent-1", "child_order_ids": ["v5-child-1"], "sequence": 110, "state_timestamp": before_at}),
        ("v5-fill-receipt", "NATIVE_FILL", {**source_scope, "buy_transaction_id": "v5-buy-1", "side": "BUY", "status": "FILLED", "buy_timestamp": buy_at, "source_quantity_exact": "1", "filled_quantity_exact": "1", "parent_order_ids": ["v5-parent-1"], "child_order_ids": ["v5-child-1"], "sequence": 120}),
        ("v5-terminal-receipt", "TERMINAL_CLOSURE_DECISION", {**source_scope, "transaction_id": row["transaction_id"], "closure_id": "v5-closure-1", "quantity_exact": "1", "decision_id": "v5-decision-1", "decided_at": decision_at, "expires_at": valid_until, "selected_outcome": "NO_REENTRY", "contradiction_status": "NONE", "validator_complete": True, "validator_name": "v5-cli-validator", "validated_at": validated_at}),
    ]
    origins = {
        "NATIVE_POSTED_SALE": ("AVANZA_MCP_TRANSACTIONS_SNAPSHOT", "avanza_mcp", "avanza_transactions"),
        "NATIVE_ACTIVE_PARENT_BEFORE": ("AVANZA_MCP_ORDER_STATE_SNAPSHOT", "avanza_mcp", "avanza_orders"),
        "NATIVE_ACTIVE_PARENT_AFTER": ("AVANZA_MCP_ORDER_STATE_SNAPSHOT", "avanza_mcp", "avanza_orders"),
        "NATIVE_FILL": ("AVANZA_MCP_FILLS_SNAPSHOT", "avanza_mcp", "avanza_fills"),
        "TERMINAL_CLOSURE_DECISION": ("PORTFOLIO_TERMINAL_CLOSURE_VALIDATION", "portfolio_governance", "terminal_closure_validator"),
    }
    trust_boundary = {"authority_boundary": "LOCAL_AUTHENTICATED_AVANZA_MCP_CAPTURE_PRODUCER", "broker_cryptographic_attestation": "UNAVAILABLE", "signed_broker_provenance": False}
    capture_runtime_id = f"cli-runtime-{now.isoformat()}"

    def artifact_for_receipt(receipt):
        artifact_name, provider, tool = origins[receipt["role"]]
        identity = {"provider": provider, "mcp_tool": tool, "broker": "AVANZA", "capture_authority": "AUTHENTICATED_READ_ONLY", "snapshot_id": f"snapshot-{receipt['receipt_id']}", "capture_id": f"capture-{receipt['receipt_id']}", "runtime_instance_id": capture_runtime_id, "capture_freshness_contract": "CURRENT_RUNTIME", "tenant_session_id": receipt["payload"]["tenant_session_id"], "account_id": receipt["payload"]["account_id"], "observed_at": receipt["observed_at"]}
        receipt["source_artifact"] = artifact_name
        receipt["source_snapshot_identity"] = copy.deepcopy(identity)
        immutable = {key: copy.deepcopy(receipt[key]) for key in ("receipt_id", "role", "source_artifact", "generated_at", "observed_at", "payload")}
        return {"artifact": artifact_name, "schema_version": 1, "trust_boundary": copy.deepcopy(trust_boundary), "authority": {"trade_authority": False, "broker_mutation": False, "paper_mutation": False}, "snapshot_identity": identity, "rows": [immutable]}, immutable

    receipt_rows = []
    for receipt_id, role, payload in native:
        payload["native_receipt_id"] = receipt_id
        receipt = {"receipt_id": receipt_id, "role": role, "generated_at": receipt_at, "observed_at": receipt_at, "payload": payload}
        artifact, immutable = artifact_for_receipt(receipt)
        source = run / f"{receipt_id}.json"
        source.write_text(json.dumps(artifact, indent=2) + "\n")
        receipt_rows.append({**receipt, "source_path": source.name,
            "source_file_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "source_row_sha256": m._posted_delta_json_sha256(immutable),
            "source_row_identity": {"receipt_id": receipt_id}, "sha256": m._posted_delta_json_sha256(payload)})
    manifest = {
        "artifact": m.POSTED_SALE_DELTA_ARTIFACT, "schema_version": 2, "generated_at": manifest_at,
        "observed_at": manifest_at, "freshness_max_seconds": 3600,
        "trust_boundary": copy.deepcopy(trust_boundary), "capture_runtime_id": capture_runtime_id,
        "authority": {"trade_authority": False, "broker_mutation": False, "paper_mutation": False, "tracked_repository_mutation": False},
        "source_receipts": receipt_rows,
        "source_hashes": {
            "base_sale_transaction_id_set_sha256": m._posted_delta_json_sha256(sorted(str(item["sale_transaction_id"]) for item in base["immutable_sale_lots"])),
            "base_recovery_content_sha256": m._posted_delta_json_sha256(m._posted_delta_recovery_content(base)),
            "posted_sale_rows_sha256": m._posted_delta_json_sha256([row]),
            "active_to_fill_transitions_sha256": m._posted_delta_json_sha256([transition]),
            "source_receipts_sha256": m._posted_delta_json_sha256(receipt_rows),
        }, "posted_sale_rows": [row], "active_to_fill_transitions": [transition],
    }
    manifest["source_hashes"]["manifest_content_sha256"] = m._posted_delta_json_sha256(m._posted_delta_manifest_content(manifest))
    (run / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    corporate = json.loads(corporate_base.read_text())
    corporate.setdefault("normalization_proofs", []).append({
        **source_scope,
        "effective_lineage_id": mapping["effective_lineage_id"], "resolution_id": "v5-factor-2",
        "applicable_transaction_id": row["transaction_id"], "quantity_normalization_factor_exact": "2",
        "effective_from": stamp(now - timedelta(days=1)), "effective_to": stamp(now + timedelta(days=1)),
        "effective_at": stamp(now - timedelta(days=1)), "authoritative": True,
    })
    (run / "corp.json").write_text(json.dumps(corporate, indent=2) + "\n")

    def rebuild_manifest_sources(value, name, directory):
        target_dir = run / directory
        target_dir.mkdir(exist_ok=True)
        for receipt in value["source_receipts"]:
            artifact, immutable = artifact_for_receipt(receipt)
            source = target_dir / f"{receipt['receipt_id']}.json"
            source.write_text(json.dumps(artifact, indent=2) + "\n")
            receipt["source_path"] = f"{directory}/{source.name}"
            receipt["source_file_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
            receipt["source_row_sha256"] = m._posted_delta_json_sha256(immutable)
            receipt["source_row_identity"] = {"receipt_id": receipt["receipt_id"]}
            receipt["sha256"] = m._posted_delta_json_sha256(receipt["payload"])
        value["source_hashes"]["posted_sale_rows_sha256"] = m._posted_delta_json_sha256(value["posted_sale_rows"])
        value["source_hashes"]["active_to_fill_transitions_sha256"] = m._posted_delta_json_sha256(value["active_to_fill_transitions"])
        value["source_hashes"]["source_receipts_sha256"] = m._posted_delta_json_sha256(value["source_receipts"])
        value["source_hashes"]["manifest_content_sha256"] = m._posted_delta_json_sha256(m._posted_delta_manifest_content(value))
        (run / name).write_text(json.dumps(value, indent=2) + "\n")

    stale = copy.deepcopy(manifest)
    stale_at = stamp(now - timedelta(hours=2))
    stale["generated_at"] = stale_at
    stale["observed_at"] = stale_at
    for receipt in stale["source_receipts"]:
        receipt["generated_at"] = stale_at
        receipt["observed_at"] = stale_at
    rebuild_manifest_sources(stale, "stale.json", "stale-sources")

    multi = copy.deepcopy(manifest)
    multi_row = multi["posted_sale_rows"][0]
    multi_row.update({"raw_sold_quantity_exact": "2", "sold_quantity_exact": "4", "active_recovery_quantity_exact": "2"})
    multi_row["canonical_lot_id"] = m.deterministic_posted_sale_lot_id(multi_row)
    by_id = {item["receipt_id"]: item for item in multi["source_receipts"]}
    by_id["v5-sale-receipt"]["payload"]["quantity_exact"] = "2"
    parent = by_id["v5-parent-before"]["payload"]
    parent["order_quantity_exact"] = "2"
    parent["remaining_quantity_exact"] = "2"
    first = multi["active_to_fill_transitions"][0]
    first.update({"sale_lot_id": multi_row["canonical_lot_id"], "source_quantity_exact": "2", "filled_quantity_exact": "1", "buy_timestamp": stamp(now - timedelta(minutes=12))})
    first["source_lifecycle_after"] = {"status": "ACTIVE_REMAINDER", "remaining_source_quantity_exact": "1", "remaining_allocated_quantity_exact": "1", "remaining_allocation_quantity_exact": "1", "active_parent_after_receipt_id": "v5-parent-after"}
    first["source_receipt_ids"].append("v5-parent-after")
    fill_one = by_id["v5-fill-receipt"]["payload"]
    fill_one.update({"status": "PARTIALLY_FILLED", "buy_timestamp": first["buy_timestamp"], "source_quantity_exact": "2", "filled_quantity_exact": "1"})

    def add_receipt(receipt_id, role, payload):
        payload["native_receipt_id"] = receipt_id
        multi["source_receipts"].append({"receipt_id": receipt_id, "role": role, "generated_at": receipt_at, "observed_at": receipt_at, "payload": payload})

    common = {**source_scope, "active_recovery_source_id": "v5-parent-1", "side": "BUY", "status": "PARTIALLY_FILLED", "remaining_quantity_exact": "1", "valid_until": valid_until, "parent_order_id": "v5-parent-1", "child_order_ids": ["v5-child-1"]}
    add_receipt("v5-parent-after", "NATIVE_ACTIVE_PARENT_AFTER", {**common, "sequence": 130, "state_timestamp": stamp(now - timedelta(minutes=11))})
    add_receipt("v5-parent-before-2", "NATIVE_ACTIVE_PARENT_BEFORE", {**common, "sequence": 140, "state_timestamp": stamp(now - timedelta(minutes=7))})
    second_buy_at = stamp(now - timedelta(minutes=5))
    add_receipt("v5-fill-receipt-2", "NATIVE_FILL", {**source_scope, "buy_transaction_id": "v5-buy-2", "side": "BUY", "status": "FILLED", "buy_timestamp": second_buy_at, "source_quantity_exact": "1", "filled_quantity_exact": "1", "parent_order_ids": ["v5-parent-1"], "child_order_ids": ["v5-child-1"], "sequence": 150})
    second = copy.deepcopy(first)
    second.update({"buy_transaction_id": "v5-buy-2", "buy_timestamp": second_buy_at, "fill_allocation_id": "v5-fill-alloc-2", "source_quantity_exact": "1", "filled_quantity_exact": "1", "source_receipt_ids": ["v5-parent-before-2", "v5-fill-receipt-2"], "active_parent_before_receipt_id": "v5-parent-before-2", "fill_receipt_id": "v5-fill-receipt-2", "source_lifecycle_after": {"status": "RETIRED_FILLED", "remaining_source_quantity_exact": "0", "remaining_allocated_quantity_exact": "0", "remaining_allocation_quantity_exact": "0", "active_parent_after_receipt_id": None}})
    multi["active_to_fill_transitions"] = [first, second]
    rebuild_manifest_sources(multi, "multifill.json", "multifill-sources")
    return run


@pytest.mark.parametrize("scope_mismatch", [None, "tenant_session_id", "account_id"])
def test_v8r_cli_fixture_uses_configured_canonical_scope_without_rewriting_sources(
    tmp_path, monkeypatch, scope_mismatch,
):
    # Model a fresh CLI process without changing the suite's pinned consumers.
    monkeypatch.setattr("scripts.governance_scope._pinned_scope_path", None)
    configured = {
        "schema_version": 1,
        "accounts": {
            "primary": {
                "tenant_session_id": "test-primary",
                "account_id": "300003",
                "display_name": "Account C",
            },
            "secondary": {
                "tenant_session_id": "test-secondary",
                "account_id": "400004",
                "display_name": "Account D",
            },
        },
    }
    config_path = tmp_path / "governance-scope.json"
    config_path.write_text(json.dumps(configured), encoding="utf-8")
    monkeypatch.setenv("AVANZA_GOVERNANCE_SCOPE_FILE", str(config_path))
    expected_scope = {
        "tenant_session_id": "test-primary",
        "account_id": "300003",
        "orderbook_id": "9020",
    }
    state = base_state()
    mapping = state["source_identity_to_lineage_map"][0]
    mapping.update(expected_scope)
    if scope_mismatch is not None:
        mapping[scope_mismatch] = configured["accounts"]["secondary"][scope_mismatch]
    canonical_path = tmp_path / "canonical.json"
    canonical_path.write_text(json.dumps(state), encoding="utf-8")
    corporate_path = tmp_path / "corporate.json"
    corporate_path.write_text(json.dumps({"normalization_proofs": []}), encoding="utf-8")
    before = canonical_path.read_bytes(), corporate_path.read_bytes()

    if scope_mismatch is not None:
        with pytest.raises(ValueError, match="configured primary account"):
            _v8r_generate_cli_fixture(
                ROOT, ROOT, tmp_path / "fixture", canonical_path, corporate_path,
            )
        assert (canonical_path.read_bytes(), corporate_path.read_bytes()) == before
        assert not (tmp_path / "fixture" / "manifest.json").exists()
        return

    fixture = _v8r_generate_cli_fixture(
        ROOT, ROOT, tmp_path / "fixture", canonical_path, corporate_path,
    )
    assert (canonical_path.read_bytes(), corporate_path.read_bytes()) == before
    for name in ("manifest.json", "stale.json", "multifill.json"):
        manifest = json.loads((fixture / name).read_text(encoding="utf-8"))
        for row in manifest["posted_sale_rows"] + manifest["active_to_fill_transitions"]:
            assert {key: row[key] for key in expected_scope} == expected_scope
            assert row["source_identity_id"] == mapping["source_identity_id"]
            assert row["effective_lineage_id"] == mapping["effective_lineage_id"]
        assert manifest["source_hashes"]["base_recovery_content_sha256"] == sha(
            _posted_delta_recovery_content(state)
        )
        for receipt in manifest["source_receipts"]:
            source_bytes = (fixture / receipt["source_path"]).read_bytes()
            source = json.loads(source_bytes)
            assert receipt["source_file_sha256"] == hashlib.sha256(source_bytes).hexdigest()
            assert receipt["source_row_sha256"] == sha(source["rows"][0])
            assert receipt["sha256"] == sha(receipt["payload"])
            assert {key: receipt["payload"][key] for key in expected_scope} == expected_scope
    proof = json.loads((fixture / "corp.json").read_text(encoding="utf-8"))["normalization_proofs"][-1]
    assert {key: proof[key] for key in expected_scope} == expected_scope
    assert proof["effective_lineage_id"] == mapping["effective_lineage_id"]


def test_posted_sale_delta_v8r_full_cli_integration(tmp_path):
    import os
    import subprocess
    import sys
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    repo = Path(os.environ.get("AVANZA_REPO", ROOT))
    proposal_root = ROOT
    script = proposal_root / "scripts/enrich_r17_economic_classification.py"
    output = repo / "output"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(proposal_root), str(repo)))

    def execute(arguments, *, check=True):
        return subprocess.run(
            [sys.executable, str(script), *arguments],
            cwd=repo,
            env=env,
            check=check,
            capture_output=True,
            text=True,
        )

    legacy_arguments = [
        "--build-full-governance",
        "--full-history-base",
        str(output / "PORTFOLIO_R208_R137_STRUCTURAL_CANONICAL_INPUT_20260901_1621.json"),
        "--posted-sales",
        str(output / "PORTFOLIO_R385_SEP2_ETH_POSTED_SETTLEMENT_IDENTITIES_20260903_1450.json"),
        "--raw-boundary",
        str(output / "PORTFOLIO_R386_FULL_RAW_BOUNDARY_AFTER_ETH_SETTLEMENT_20260903_1454.json"),
        "--remediation-input",
        str(output / "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_20260902_0555.json"),
        "--corporate-action-resolution",
        str(output / "PORTFOLIO_R132_CORPORATE_ACTION_LINEAGE_RESOLUTION_20260901_0633.json"),
        "--readiness",
        str(output / "PORTFOLIO_R389_FULL_GOVERNANCE_ENFORCEMENT_READINESS_20260903_1641.json"),
        "--dynamic-projection",
        str(output / "PORTFOLIO_R210_R137_FULL_DYNAMIC_MIRROR_PROJECTION_20260901_1629.json"),
        "--official-close",
        str(output / "PORTFOLIO_R376_SEP2_ALL_38_OFFICIAL_CLOSE_REACHABILITY_20260902_2224.json"),
        "--eth-plan",
        str(output / "PORTFOLIO_R352_ETH_ALL_BUYBACK_GAPS_EXACT_PREFLIGHT_20260902_1509.json"),
    ]
    legacy_canonical = tmp_path / "legacy-canonical.json"
    legacy_mirror = tmp_path / "legacy-mirror.json"
    execute(
        [
            *legacy_arguments,
            "--full-history-output",
            str(legacy_canonical),
            "--full-dynamic-output",
            str(legacy_mirror),
            "--generated-at",
            "2026-09-03T20:30:00+02:00",
        ]
    )
    assert json.loads(legacy_canonical.read_text())["generated_at"] == (
        "2026-09-03T20:30:00+02:00"
    )

    refreshed = tmp_path / "synthetic-current-revalidation"
    refreshed.mkdir()
    now = datetime.now(ZoneInfo("Europe/Stockholm")).replace(microsecond=0)
    decided = (now - timedelta(minutes=2)).isoformat()
    reviewed = (now - timedelta(minutes=1)).isoformat()
    expiry = (now + timedelta(days=7)).isoformat()

    def refresh(value):
        if isinstance(value, dict):
            if "expires_at" in value:
                value["expires_at"] = expiry
                for key in ("decision_time", "decision_at", "decided_at"):
                    if key in value:
                        value[key] = decided
            for key in (
                "last_revalidation",
                "last_revalidated_at",
                "reviewed_at",
                "validated_at",
            ):
                if key in value:
                    value[key] = reviewed
            for item in value.values():
                refresh(item)
        elif isinstance(value, list):
            for item in value:
                refresh(item)

    refresh_names = (
        "PORTFOLIO_R208_R137_STRUCTURAL_CANONICAL_INPUT_20260901_1621.json",
        "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE_20260902_0555.json",
        "PORTFOLIO_R210_R137_FULL_DYNAMIC_MIRROR_PROJECTION_20260901_1629.json",
    )
    for name in refresh_names:
        value = json.loads((output / name).read_text())
        refresh(value)
        (refreshed / name).write_text(json.dumps(value, indent=2) + "\n")
    corporate = json.loads(
        (
            output
            / "PORTFOLIO_R132_CORPORATE_ACTION_LINEAGE_RESOLUTION_20260901_0633.json"
        ).read_text()
    )
    corporate["generated_at"] = reviewed
    corporate_path = refreshed / "corp.json"
    corporate_path.write_text(json.dumps(corporate, indent=2) + "\n")
    current_canonical = tmp_path / "current-canonical.json"
    current_mirror = tmp_path / "current-mirror.json"
    current_arguments = [
        value
        for pair in (
            ("--full-history-base", str(refreshed / refresh_names[0])),
            ("--posted-sales", str(output / "PORTFOLIO_R385_SEP2_ETH_POSTED_SETTLEMENT_IDENTITIES_20260903_1450.json")),
            ("--raw-boundary", str(output / "PORTFOLIO_R386_FULL_RAW_BOUNDARY_AFTER_ETH_SETTLEMENT_20260903_1454.json")),
            ("--remediation-input", str(refreshed / refresh_names[1])),
            ("--corporate-action-resolution", str(corporate_path)),
            ("--readiness", str(output / "PORTFOLIO_R389_FULL_GOVERNANCE_ENFORCEMENT_READINESS_20260903_1641.json")),
            ("--dynamic-projection", str(refreshed / refresh_names[2])),
            ("--official-close", str(output / "PORTFOLIO_R376_SEP2_ALL_38_OFFICIAL_CLOSE_REACHABILITY_20260902_2224.json")),
            ("--eth-plan", str(output / "PORTFOLIO_R352_ETH_ALL_BUYBACK_GAPS_EXACT_PREFLIGHT_20260902_1509.json")),
        )
        for value in pair
    ]
    execute(
        [
            "--build-full-governance",
            *current_arguments,
            "--full-history-output",
            str(current_canonical),
            "--full-dynamic-output",
            str(current_mirror),
            "--generated-at",
            now.isoformat(),
        ]
    )
    fixture = _v8r_generate_cli_fixture(
        repo, proposal_root, tmp_path / "fixture", current_canonical, corporate_path
    )
    raw = json.loads(
        (
            output
            / "PORTFOLIO_R386_FULL_RAW_BOUNDARY_AFTER_ETH_SETTLEMENT_20260903_1454.json"
        ).read_text()
    )
    expected_lot_count = len(
        json.loads(current_canonical.read_text())["immutable_sale_lots"]
    ) + 1
    raw["current_boundary"]["immutable_sale_lot_count"] = expected_lot_count
    raw["current_boundary"]["unique_sale_transaction_id_count"] = expected_lot_count
    raw_path = fixture / "raw.json"
    raw_path.write_text(json.dumps(raw, indent=2) + "\n")

    def overlay(manifest_name, publication_name, *, check=True):
        return execute(
            [
                "--build-full-governance",
                *current_arguments,
                "--posted-sale-delta-manifest",
                str(fixture / manifest_name),
                "--publication-root",
                str(tmp_path / publication_name),
                "--expected-current-release-id",
                "ABSENT",
                "--raw-boundary",
                str(raw_path),
                "--corporate-action-resolution",
                str(fixture / "corp.json"),
                "--full-history-output",
                "canonical.json",
                "--full-dynamic-output",
                "mirror.json",
                "--generated-at",
                "2026-09-03T20:30:00+02:00",
            ],
            check=check,
        )

    overlay("manifest.json", "publication-single")
    overlay("multifill.json", "publication-multifill")
    stale = overlay("stale.json", "publication-stale", check=False)
    assert stale.returncode != 0
    assert "stale" in (stale.stdout + stale.stderr).lower()

    official = json.loads(
        (
            output
            / "PORTFOLIO_R376_SEP2_ALL_38_OFFICIAL_CLOSE_REACHABILITY_20260902_2224.json"
        ).read_text()
    )
    for publication_name, manifest_name in (
        ("publication-single", "manifest.json"),
        ("publication-multifill", "multifill.json"),
    ):
        release = tmp_path / publication_name / "current"
        canonical = json.loads((release / "canonical.json").read_text())
        mirror = json.loads((release / "mirror.json").read_text())
        receipt = json.loads((release / "publication.json").read_text())
        assert validate_full_history_canonical(canonical, raw) == []
        assert validate_full_dynamic_governance_mirror(
            mirror, canonical, official
        ) == []
        assert len(canonical["immutable_sale_lots"]) == expected_lot_count
        assert canonical["generated_at"] == mirror["generated_at"]
        assert canonical["generated_at"] != "2026-09-03T20:30:00+02:00"
        manifest_bytes = (fixture / manifest_name).read_bytes()
        evidence = receipt["posted_sale_evidence"]
        assert evidence["manifest_sha256"] == hashlib.sha256(
            manifest_bytes
        ).hexdigest()
        assert base64.b64decode(evidence["manifest_bytes_base64"]) == manifest_bytes
        assert evidence["receipt_artifacts"]


def _five_role_native_fixture_sources(tmp_path, *, paper_mode=False, absent_source_ids=()):
    generated_at = "2026-10-15T09:55:00+02:00"
    evidence_started_at = "2026-10-15T09:54:00+02:00"
    generation_id = "native-generation-1"
    authorization = {
        "authorization_state": "NONE",
        "authorized_account_count": 0,
        "authorized_accounts": [],
        "live_trading": False,
    }
    primary_active_buy_stops = [
        {
            "stop_loss_id": "active-recovery-1",
            "account_id": "100001",
            "orderbook_id": "111",
            "side": "BUY",
            "status": "ACTIVE",
            "volume": 5,
        },
        {
            "stop_loss_id": "synthetic-target-build-buy-1",
            "account_id": "100001",
            "orderbook_id": "791709",
            "side": "BUY",
            "status": "ACTIVE",
            "volume": 25,
        },
    ]
    primary_active_buy_stops = [row for row in primary_active_buy_stops if row["stop_loss_id"] not in absent_source_ids]
    semantic_tools = (
        ("ACCOUNT_INVENTORY", "avanza_accounts", None),
        ("INITIAL_CAPABILITY_STATE", "avanza_capabilities", None),
        ("LIVE_PORTFOLIO_SNAPSHOT", "avanza_live_snapshot", None),
        ("POSITION_STRATEGY_AUDIT", "avanza_position_strategy_audit", None),
        ("STOPLOSS_STRATEGY_AUDIT", "avanza_stoploss_strategy_audit", None),
        ("ONGOING_ORDER_STATE", "avanza_ongoing_orders", None),
        ("RAW_OPEN_ORDER_STATE", "avanza_open_orders_raw", None),
        ("RAW_FAILED_ORDER_VERIFICATION", "avanza_verify_no_raw_failed_orders", None),
        ("RECENT_FILL_PROTECTION", "avanza_recent_fills_needing_protection", None),
        ("TRANSACTION_CHRONOLOGY", "avanza_transactions", None),
        ("PROTECTION_GAP_AUDIT", "avanza_protection_gaps", None),
        ("RECOVERY_REACHABILITY", "avanza_recovery_reachability", None),
        ("FINAL_AUTHORIZATION_READBACK", "avanza_status", None),
    )

    def capability_surface(account_id):
        return {
            "selected_account_id": account_id,
            "paper_trading_enabled": paper_mode,
            "live_trading_allowed_for_this_session": False,
            "live_trading_allowed_for_account": False,
            "live_authorization": copy.deepcopy(authorization),
        }

    def semantic_result(semantic_role, tool, account_id):
        if semantic_role == "ACCOUNT_INVENTORY":
            inner = [{"ID": account_id, "Status": "ACTIVE"}]
        elif semantic_role in {
            "INITIAL_CAPABILITY_STATE",
            "FINAL_AUTHORIZATION_READBACK",
        }:
            inner = capability_surface(account_id)
        elif semantic_role == "LIVE_PORTFOLIO_SNAPSHOT":
            stops = (
                copy.deepcopy(primary_active_buy_stops)
                if account_id == "100001"
                else []
            )
            inner = {
                "account_id": account_id,
                "portfolio": {"account_id": account_id, "positions": []},
                "realtime_quotes": [],
                "open_orders": {"account_id": account_id, "orders": []},
                "stoplosses": {"account_id": account_id, "stoplosses": stops},
                "capabilities": capability_surface(account_id),
                "live_trading_allowed_for_this_session": False,
                "live_trading_allowed_for_account": False,
            }
        elif semantic_role == "POSITION_STRATEGY_AUDIT":
            inner = {
                "account_id": account_id,
                "position_strategy": {},
                "stoploss_strategy": {},
            }
        elif semantic_role == "STOPLOSS_STRATEGY_AUDIT":
            inner = {"account_id": account_id, "stoplosses": []}
        elif semantic_role == "ONGOING_ORDER_STATE":
            inner = {
                "account_id": account_id,
                "open_orders": [],
                "stoplosses": (
                    copy.deepcopy(primary_active_buy_stops)
                    if account_id == "100001"
                    else []
                ),
            }
        elif semantic_role == "RAW_OPEN_ORDER_STATE":
            inner = {
                "account_id": account_id,
                "orders": [],
                "raw": {"orders": [], "cancelledOrders": []},
            }
        elif semantic_role == "RAW_FAILED_ORDER_VERIFICATION":
            inner = {"account_id": account_id, "failed_orders": []}
        elif semantic_role == "RECENT_FILL_PROTECTION":
            inner = {"account_id": account_id, "items": [], "review_items": []}
        elif semantic_role == "TRANSACTION_CHRONOLOGY":
            transactions = [
                {
                    "id": f"transaction-{account_id}-1",
                    "type": "SELL",
                    "executed": True,
                }
            ]
            inner = {
                "account_id": account_id,
                "executed_only": True,
                "types": ["BUY", "SELL"],
                "transactions_from": "2026-10-14",
                "transactions_to": "2026-10-15",
                "max_elements": 1000,
                "truncation_risk": False,
                "transactions": transactions,
                "raw_payload": {"transactions": copy.deepcopy(transactions)},
                "returned_count": 1,
                "fetched_count": 1,
                "raw_scope": {
                    "exact_account_scope": True,
                    "account_id": account_id,
                    "foreign_rows_filtered": 0,
                },
            }
        elif semantic_role == "PROTECTION_GAP_AUDIT":
            inner = {"account_id": account_id, "gaps": []}
        elif semantic_role == "RECOVERY_REACHABILITY":
            inner = {"account_id": account_id, "rows": []}
        else:
            raise AssertionError(semantic_role)
        return {"ok": True, "tool": tool, "result": inner}

    account_bundles = []
    generation_source_results = {}
    generation_source_bindings = {}
    for tenant_session_id, account_id in (
        ("primary", "100001"),
        ("secondary", "200002"),
    ):
        rows = []
        for semantic_role, tool, purpose in semantic_tools:
            args = {"tenant_session_id": tenant_session_id}
            if semantic_role != "ACCOUNT_INVENTORY":
                args["account_id"] = account_id
            if semantic_role == "TRANSACTION_CHRONOLOGY":
                args.update(
                    {
                        "transactions_from": "2026-10-14",
                        "transactions_to": "2026-10-15",
                        "types": ["BUY", "SELL"],
                        "executed_only": True,
                        "include_raw": True,
                        "max_elements": 1000,
                    }
                )
            result = semantic_result(semantic_role, tool, account_id)
            row = {
                "tool": tool,
                "args": args,
                "evidence_timestamp": generated_at,
                "ok": True,
                "result": result,
                "payload_sha256": _canonical_json_sha256(result),
            }
            if purpose is not None:
                row["purpose"] = purpose
            rows.append(row)
            source_id = f"{tenant_session_id}_{semantic_role.lower()}"
            generation_source_results[source_id] = copy.deepcopy(result)
            generation_source_bindings[source_id] = {
                "scope_kind": (
                    "TENANT_ACCOUNT_INVENTORY"
                    if semantic_role == "ACCOUNT_INVENTORY"
                    else "EXACT_ACCOUNT"
                ),
                "tenant_session_id": tenant_session_id,
                "account_id": (
                    None if semantic_role == "ACCOUNT_INVENTORY" else account_id
                ),
                "required_account_id": (
                    account_id if semantic_role == "ACCOUNT_INVENTORY" else None
                ),
                "required_account_present": (
                    True if semantic_role == "ACCOUNT_INVENTORY" else None
                ),
                "tool": tool,
                "ok": True,
                "evidence_timestamp": generated_at,
                "payload_sha256": _canonical_json_sha256(result),
            }
        account_bundles.append(
            {
                "artifact": "TEST_NATIVE_MCP_ACCOUNT_BUNDLE",
                "schema_version": 1,
                "generation_id": generation_id,
                "generated_at": generated_at,
                "scope": {
                    "tenant_session_id": tenant_session_id,
                    "account_id": account_id,
                },
                "live_authorization_state": copy.deepcopy(authorization),
                "safety_state": {
                    "paper_trading_enabled": paper_mode,
                    "can_place_live_orders": False,
                    "can_cancel_live_orders": False,
                },
                "source_count": 13,
                "successful_source_count": 13,
                "failed_sources": [],
                "sources": rows,
            }
        )

    generation_bundle = {
        "artifact": "TEST_NATIVE_MCP_GENERATION_BUNDLE",
        "schema_version": 1,
        "generation_id": generation_id,
        "evidence_started_at": evidence_started_at,
        "evidence_completed_at": generated_at,
        "scope": [
            {"tenant_session_id": "primary", "account_id": "100001"},
            {"tenant_session_id": "secondary", "account_id": "200002"},
        ],
        "source_results": generation_source_results,
    }
    generation_bundle_path = tmp_path / "native-generation-bundle.json"
    generation_bundle_path.write_text(
        json.dumps(generation_bundle, indent=2) + "\n", encoding="utf-8"
    )
    declared_sources = sorted(generation_source_results)
    declared_digest = _canonical_json_sha256(declared_sources)
    consumer_digest = _canonical_json_sha256(generation_source_bindings)
    generation_receipt = {
        "artifact": "TEST_NATIVE_MCP_GENERATION_RECEIPT",
        "schema_version": 1,
        "generation_id": generation_id,
        "evidence_started_at": evidence_started_at,
        "evidence_completed_at": generated_at,
        "bundle_path": str(generation_bundle_path),
        "bundle_file_sha256": hashlib.sha256(
            generation_bundle_path.read_bytes()
        ).hexdigest(),
        "source_bindings": generation_source_bindings,
        "identity_bindings": {
            "declared_source_set": declared_sources,
            "declared_source_set_sha256": declared_digest,
            "consumer_binding_set_sha256": consumer_digest,
        },
        "assertions": {
            "primary_live_authorization_state": "NONE",
            "primary_authorized_accounts": [],
            "secondary_live_authorization_state": "NONE",
            "secondary_authorized_accounts": [],
        },
    }
    generation_receipt_path = tmp_path / "native-generation-receipt.json"
    generation_receipt_path.write_text(
        json.dumps(generation_receipt, indent=2) + "\n", encoding="utf-8"
    )

    bindings = [
        {"role": "native_mcp_generation_receipt", "path": str(generation_receipt_path)}
    ]
    for payload in account_bundles:
        tenant_session_id = payload["scope"]["tenant_session_id"]
        path = tmp_path / f"native-{tenant_session_id}.json"
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        bindings.append(
            {"role": f"native_mcp_{tenant_session_id}", "path": str(path)}
        )
    return bindings, {
        "generation_id": generation_id,
        "declared_source_set_sha256": declared_digest,
        "consumer_binding_set_sha256": consumer_digest,
    }

def _five_role_schema_two_fixture(
    tmp_path,
    *,
    buy_source_classifications=None,
    extra_source_payloads=None,
    fail_closed_path=False,
    path_payload_mutator=None,
    expected_current_release_id="ABSENT",
    seed_summary=None,
    seed_post_base_history=None,
    sale_lot_mutator=None,
    paper_mode=False,
):
    source_bindings, native_mcp_binding = _five_role_native_fixture_sources(tmp_path, paper_mode=paper_mode)
    for index, (role, payload) in enumerate(extra_source_payloads or []):
        path = tmp_path / f"extra-source-{index}.json"
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        source_bindings.append({"role": role, "path": str(path)})
    lineage_id = "primary-100001-111-lineage"
    lots = [
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "111",
            "recovery_cycle_id": "cycle-1",
            "sale_lot_id": "lot-1",
            "effective_lineage_id": lineage_id,
            "sale_transaction_id": "sell-1",
            "sale_timestamp": "2026-10-01T15:35:00+02:00",
            "normalized_sold_quantity_exact": "10",
            "qualifying_filled_quantity_exact": "2",
            "active_recovery_quantity_exact": "3",
            "terminal_closure_quantity_exact": "0",
            "remaining_open_quantity_exact": "5",
            "economic_unrestored_quantity_exact": "8",
            "explicit_current_target_reduction_quantity_exact": "0",
            "parity_delta_exact": "0",
        },
        {
            "tenant_session_id": "primary",
            "account_id": "100001",
            "orderbook_id": "111",
            "recovery_cycle_id": "cycle-1",
            "sale_lot_id": "lot-2",
            "effective_lineage_id": lineage_id,
            "sale_transaction_id": "sell-2",
            "sale_timestamp": "2026-10-02T15:35:00+02:00",
            "normalized_sold_quantity_exact": "8",
            "qualifying_filled_quantity_exact": "1",
            "active_recovery_quantity_exact": "2",
            "terminal_closure_quantity_exact": "1",
            "remaining_open_quantity_exact": "4",
            "economic_unrestored_quantity_exact": "6",
            "explicit_current_target_reduction_quantity_exact": "0",
            "parity_delta_exact": "0",
        },
    ]
    if sale_lot_mutator is not None:
        sale_lot_mutator(lots)
    graph_input = {
        "effective_lineages": [
            {
                "effective_lineage_id": lineage_id,
                "sale_lot_ids": ["lot-1", "lot-2"],
            }
        ],
        "immutable_sale_lots": lots,
        "buy_sources": [
            {
                "source_id": "buy-fill-1",
                "source_quantity_exact": "5",
                "allocated_recovery_quantity_exact": "3",
                "non_recovery_quantity_exact": "2",
                "unattributed_quantity_exact": "0",
                "classifications": copy.deepcopy(
                    buy_source_classifications
                    if buy_source_classifications is not None
                    else [
                        "QUALIFYING_FILLED_RECOVERY",
                        "CORE_OR_SURPLUS_NON_RECOVERY",
                    ]
                ),
            }
        ],
        "qualifying_fill_allocations": [
            {
                "allocation_id": "fill-allocation-1",
                "source_id": "buy-fill-1",
                "sale_lot_id": "lot-1",
                "effective_lineage_id": lineage_id,
                "quantity_exact": "2",
            },
            {
                "allocation_id": "fill-allocation-2",
                "source_id": "buy-fill-1",
                "sale_lot_id": "lot-2",
                "effective_lineage_id": lineage_id,
                "quantity_exact": "1",
            },
        ],
        "active_recovery_sources": [
            {
                "source_id": "active-recovery-1",
                "tenant_session_id": "primary",
                "account_id": "100001",
                "orderbook_id": "111",
                "effective_lineage_id": lineage_id,
                "source_quantity_exact": "5",
                "allocated_recovery_quantity_exact": "5",
                "unattributed_quantity_exact": "0",
                "economic_restoration_credit_quantity_exact": "0",
                "executed_recovery_credit_quantity_exact": "0",
            },
            {
                "source_id": "synthetic-target-build-buy-1",
                "tenant_session_id": "primary",
                "account_id": "100001",
                "orderbook_id": "791709",
                "classification": "INDEPENDENT_TARGET_BUILD_ACTIVE_BUY",
                "source_quantity_exact": "25",
                "allocated_recovery_quantity_exact": "0",
                "economic_restoration_credit_quantity_exact": "0",
                "executed_recovery_credit_quantity_exact": "0",
            },
        ],
        "active_recovery_allocations": [
            {
                "allocation_id": "active-allocation-1",
                "source_id": "active-recovery-1",
                "sale_lot_id": "lot-1",
                "effective_lineage_id": lineage_id,
                "quantity_exact": "3",
            },
            {
                "allocation_id": "active-allocation-2",
                "source_id": "active-recovery-1",
                "sale_lot_id": "lot-2",
                "effective_lineage_id": lineage_id,
                "quantity_exact": "2",
            },
        ],
        "current_terminal_closures": [
            {
                "decision_id": "expired-decision-1",
                "sale_lot_id": "lot-2",
                "terminal_closure_antal_exact": "1",
                "expires_at": "2026-10-10T00:00:00+02:00",
                "contradiction_status": "NONE",
            }
        ],
        "historical_terminal_closures": [],
        "terminal_withdrawal_events": [],
        "immutable_terminal_withdrawal_history": [],
    }
    if seed_summary is not None:
        graph_input["summary"] = copy.deepcopy(seed_summary)
    if seed_post_base_history is not None:
        graph_input["post_base_transaction_history"] = copy.deepcopy(
            seed_post_base_history
        )
    withdrawal = {
        "events": [
            {
                "event_id": "expired-withdrawal-1",
                "event_type": "EXPIRED_TERMINAL_DECISION_WITHDRAWAL",
                "decision_id": "expired-decision-1",
                "tenant_session_id": "primary",
                "account_id": "100001",
                "orderbook_id": "111",
                "recovery_cycle_id": "cycle-1",
                "sale_lot_id": "lot-2",
                "sale_transaction_id": "sell-2",
                "sale_timestamp": "2026-10-02T15:35:00+02:00",
                "expires_at": "2026-10-10T00:00:00+02:00",
                "prior_current_credit_antal": "1",
                "withdrawal_antal": "1",
                "post_event_current_credit_antal": "0",
                "historical_record_action": "PRESERVE_IMMUTABLY",
                "current_projection_action": "REMOVE_CREDIT",
            }
        ]
    }
    normalized = normalize_five_role_governance_graph(
        graph_input,
        generation_id="test-generation-1",
        evaluated_at="2026-10-15T10:00:00+02:00",
        source_bindings=source_bindings,
        native_mcp_binding=native_mcp_binding,
        terminal_withdrawal_manifest=withdrawal,
    )
    normalized_lots = normalized["normalized_graph_preimage"][
        "immutable_sale_lots"
    ]
    path_lots = []
    for index, lot in enumerate(normalized_lots):
        crossed = lot["sale_lot_id"] == "lot-1"
        expected_sessions = ["2026-10-05", "2026-10-06"]
        low = "91" if crossed else "95"
        maximum_drop = "9" if crossed else "5"
        first_crossing = "2026-10-05T16:00:00+02:00" if crossed else None
        path_lots.append(
            {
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
                "terminal_current_credit_quantity_exact": lot[
                    "terminal_closure_quantity_exact"
                ],
                "accounting_unreserved_quantity_exact": lot[
                    "remaining_open_quantity_exact"
                ],
                "exclusive_post_sale_start": lot["sale_timestamp"],
                "first_completed_session": expected_sessions[0],
                "last_completed_session": expected_sessions[-1],
                "minimum_low": low,
                "minimum_low_date": expected_sessions[0],
                "maximum_positive_drop_percent": maximum_drop,
                "latest_completed_close": "98",
                "current_quote_separate": True,
                "rebound_from_trailing_low": (
                    "8.791208791208791208791208791" if crossed else "4.210526315789473684210526316"
                ),
                "session_set_status": "COMPLETE",
                "unfilled_reservation_economic_credit_quantity_exact": "0",
                "strict_schema2_status": "COMPLETE",
                "path_governance_state": "COMPLETE",
                "blocker_codes": [],
                "expected_session_dates": expected_sessions,
                "observed_session_dates": expected_sessions,
                "first_8pct_review_alarm": {
                    "threshold_drop_percent": "8",
                    "crossed": crossed,
                    "first_crossing_at": first_crossing,
                    "first_crossing_date": (
                        expected_sessions[0] if crossed else None
                    ),
                    "review_alarm_only": True,
                    "creates_order_stage": False,
                },
                "eight_percent_alarm_creates_stage": False,
                "recorded_stages": [
                    {
                        "stage_id": f"stage-{index + 1}",
                        "stage_decision_id": f"decision-{index + 1}",
                        "exact_applicable_lot_ids": [lot["sale_lot_id"]],
                        "applies_to_this_exact_lot": True,
                        "threshold_drop_percent": "8" if crossed else "7",
                        "quantity_exact": "1",
                        "crossed": crossed,
                        "first_crossing_at": first_crossing,
                        "service_at_crossing": {
                            "status": (
                                "VALID_ACTIVE_SAME_SALE_ROW_AT_CROSSING"
                                if crossed
                                else "NOT_CROSSED"
                            )
                        },
                    }
                ],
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
                    "active_order_source_ids": ["active-recovery-1"],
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
                    "point_count": 2,
                    "truncation_risk": False,
                    "chart_payload_sha256": "4" * 64,
                    "chart_point_set_sha256": "5" * 64,
                },
                "exchange_calendar": {
                    "calendar_id": "XSTO",
                    "timezone": "Europe/Stockholm",
                    "expected_session_dates": expected_sessions,
                    "observed_session_dates": expected_sessions,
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
                    "end_inclusive": "2026-10-15T10:00:00+02:00",
                    "boundary_payload_sha256": "8" * 64,
                },
                "session_coverage": {
                    "expected_session_dates": expected_sessions,
                    "observed_session_dates": expected_sessions,
                    "missing_session_dates": [],
                    "unexpected_session_dates": [],
                    "gap_explanations": [],
                    "truncation_risk": False,
                    "complete": True,
                },
                "price_path": {
                    "sale_marker": "100",
                    "post_sale_low": low,
                    "maximum_drop_below_sale_percent": maximum_drop,
                    "post_sale_low_at": f"{expected_sessions[0]}T16:00:00+02:00",
                    "completed_close": "98",
                    "completed_close_at": f"{expected_sessions[-1]}T22:00:00+02:00",
                    "current_price": "99",
                    "current_price_as_of": "2026-10-15T10:00:00+02:00",
                    "values_are_separate_observations": True,
                },
            }
        )
    path_completion_blockers = []
    if fail_closed_path:
        fail_closed_state = (
            "PATH_EVIDENCE_INCOMPLETE"
            if fail_closed_path is True
            else str(fail_closed_path)
        )
        row = path_lots[0]
        unavailable_surfaces = sorted(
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
            }
        )
        for field in (
            "raw_transaction_chronology",
            "active_order_stop_evidence",
            "native_chart_evidence",
            "exchange_calendar",
            "adjustment_corporate_action_basis",
            "path_boundary",
            "session_coverage",
            "price_path",
        ):
            row.pop(field)
        row["first_8pct_review_alarm"] = {
            "crossed": True,
            "status": "FIRST_CROSSING_UNAVAILABLE",
        }
        row["strict_schema2_status"] = fail_closed_state
        row["path_governance_state"] = fail_closed_state
        row["blocker_codes"] = sorted(
            {"PATH_EVIDENCE_INCOMPLETE", fail_closed_state}
        )
        if fail_closed_state == "REPAIR_REQUIRED_MISSED_PATH":
            row["recorded_stages"][0]["service_at_crossing"][
                "status"
            ] = "MISSED_UNSERVED_CROSSING"
        attempts = []
        for surface in unavailable_surfaces:
            attempt = {
                "attempt_id": f"lot-1-{surface.lower()}",
                "attempted_at": "2026-10-15T09:50:00+02:00",
                "evidence_surfaces": [surface],
                "method": f"reconstruct_{surface.lower()}",
                "outcome": "UNAVAILABLE",
                "reason_code": "PINNED_EXACT_EVIDENCE_UNAVAILABLE",
                "tenant_session_id": row["tenant_session_id"],
                "account_id": row["account_id"],
                "orderbook_id": row["orderbook_id"],
                "sale_lot_id": row["sale_lot_id"],
                "sale_transaction_id": row["sale_transaction_id"],
                "source_binding_roles": ["native_mcp_primary"],
                "completion_eligible": False,
            }
            attempt["attempt_record_sha256"] = _canonical_json_sha256(attempt)
            attempts.append(attempt)
        row["fail_closed_evidence"] = {
            "schema_version": 1,
            "state": fail_closed_state,
            "immutable": True,
            "attempts": attempts,
            "attempt_set_sha256": _canonical_json_sha256(attempts),
            "governance_credit": {
                "planning_credit_quantity_exact": "0",
                "accounting_credit_quantity_exact": "0",
                "executed_recovery_credit_quantity_exact": "0",
                "economic_restoration_credit_quantity_exact": "0",
            },
        }
        path_completion_blockers = sorted(
            {"PATH_EVIDENCE_INCOMPLETE", fail_closed_state}
        )
    role_payloads = {
        "canonical": {
            "artifact": "PORTFOLIO_FULL_HISTORY_CANONICAL",
            "schema_version": 3,
        },
        "remediation": {
            "artifact": "PORTFOLIO_SOLD_MARKER_REMEDIATION_LIVE",
            "schema_version": 6,
            "rows": [],
        },
        "dynamic": {
            "artifact": "PORTFOLIO_BUYBACK_LIVE_COVERAGE",
            "schema_version": 10,
            "rows": [],
        },
        "path": {
            "artifact": "PORTFOLIO_R17_OPEN_SALE_PATH_EVIDENCE",
            "schema_version": 2,
            "lots": path_lots,
            "current_accounting_open_lot_ids": ["lot-1", "lot-2"],
            "current_economically_unrestored_lot_ids": ["lot-1", "lot-2"],
            "completion_blocker_codes": path_completion_blockers,
        },
        "mirror": {
            "artifact": "PORTFOLIO_FULL_DYNAMIC_GOVERNANCE_MIRROR",
            "schema_version": 3,
            "rows": [],
        },
    }
    if seed_post_base_history is not None:
        role_payloads["canonical"]["post_base_transaction_history"] = copy.deepcopy(
            seed_post_base_history
        )
    if path_payload_mutator is not None:
        path_payload_mutator(role_payloads["path"])
    publication_root = tmp_path / "five-role-publication"
    published = publish_five_role_governance_release(
        publication_root,
        normalized,
        role_payloads,
        expected_current_release_id=expected_current_release_id,
        publication_evidence={"test_case": "five-role-schema-two"},
    )
    pinned = read_pinned_five_role_governance_release(publication_root)
    return publication_root, published, pinned


def test_five_role_schema_two_publication_validates_normalized_lifecycle(tmp_path):
    _, published, pinned = _five_role_schema_two_fixture(tmp_path)

    assert validate_five_role_governance_publication(
        pinned, expected_release_id=published["release_id"]
    ) == []
    assert validate_five_role_cas_readback(published, pinned) == []
    parity = pinned["receipt"]["current_parity"]
    assert parity["current_source_count"] == 2
    assert parity["sold_lot_recovery_source_count"] == 1
    assert parity["independent_target_build_source_count"] == 1
    assert parity["independent_target_build_source_quantity_antal"] == "25"
    graph = pinned["normalized_graph"]["normalized_graph_preimage"]
    mixed_source = graph["buy_sources"][0]
    assert mixed_source["source_quantity_exact"] == "5"
    assert mixed_source["allocated_recovery_quantity_exact"] == "3"
    assert mixed_source["non_recovery_quantity_exact"] == "2"
    assert mixed_source["unattributed_quantity_exact"] == "0"
    assert graph["current_terminal_closures"] == []
    assert graph["historical_terminal_closures"][0]["current_closure_credit"] is False


def test_five_role_publication_replaces_stale_seed_summary_with_current_rows(tmp_path):
    stale_summary = {
        "buy_source_count": 0,
        "qualifying_fill_allocation_count": 0,
        "active_recovery_source_count": 13,
        "current_unfilled_active_source_quantity_exact": "999",
        "open_sale_quantity_exact": "123.5",
        "economically_unrestored_quantity_exact": "1122.5",
    }
    _, _, pinned = _five_role_schema_two_fixture(
        tmp_path, seed_summary=stale_summary
    )
    preimage = pinned["normalized_graph"]["normalized_graph_preimage"]
    summary = preimage["summary"]
    assert pinned["roles"]["canonical"]["summary"] == summary
    assert summary["buy_source_count"] == len(preimage["buy_sources"])
    assert summary["qualifying_fill_allocation_count"] == len(
        preimage["qualifying_fill_allocations"]
    )
    assert summary["active_recovery_source_count"] == len(
        preimage["active_recovery_sources"]
    )
    for summary_field, rows, quantity_field in (
        (
            "current_unfilled_active_source_quantity_exact",
            "active_recovery_sources",
            "source_quantity_exact",
        ),
        ("open_sale_quantity_exact", "immutable_sale_lots", "remaining_open_quantity_exact"),
        (
            "economically_unrestored_quantity_exact",
            "immutable_sale_lots",
            "economic_unrestored_quantity_exact",
        ),
    ):
        assert Decimal(summary[summary_field]) == sum(
            (Decimal(row[quantity_field]) for row in preimage[rows]), Decimal("0")
        )
    assert summary != stale_summary
    assert validate_five_role_governance_publication(pinned) == []


def _synthetic_post_base_seed_history():
    return [
        {
            "trade_date": "2026-10-05" if index < 32 else "2026-10-14",
            "side": "SELL" if index < 32 else "BUY",
            "raw_transaction_identity": {
                "broker_transaction_id": f"synthetic-seed-{index}"
            },
        }
        for index in range(80)
    ]


def test_post_base_seed_counters_are_labeled_historical_after_later_fills():
    seed_history = _synthetic_post_base_seed_history()
    preimage = {
        "summary": {
            "post_base_sale_lot_count": 32,
            "post_base_buy_source_count": 48,
            "post_base_exact_fill_source_count": 11,
            "post_base_exact_fill_quantity_exact": "110",
            "post_base_metrics_scope": {"classification": "CURRENT_CUMULATIVE"},
        },
        "post_base_transaction_history": seed_history,
        "source_transition_evidence": {
            "durable_fill_events": [
                {
                    "durable_source_id": f"synthetic-later-fill-{index}",
                    "trade_date": "2026-10-15",
                }
                for index in range(6)
            ]
        },
        "immutable_sale_lots": [],
        "buy_sources": [{"buy_transaction_id": f"synthetic-later-fill-{index}"}
                        for index in range(6)],
        "qualifying_fill_allocations": [
            {"allocation_id": f"synthetic-later-allocation-{index}"}
            for index in range(6)
        ],
        "active_recovery_sources": [],
        "active_recovery_allocations": [],
        "current_terminal_closures": [],
        "terminal_withdrawal_events": [],
    }

    _five_role_refresh_current_summary(preimage)

    summary = preimage["summary"]
    assert summary["post_base_metrics_scope"] == {
        "classification": "HISTORICAL_SEED_WINDOW_ONLY",
        "first_trade_date": "2026-10-05",
        "through_trade_date": "2026-10-14",
        "source_row_count": 80,
        "source_set_sha256": _canonical_json_sha256(seed_history),
        "later_durable_fill_transition_count": 6,
    }
    assert summary["post_base_buy_source_count"] == 48
    assert summary["post_base_exact_fill_source_count"] == 11
    assert summary["post_base_exact_fill_quantity_exact"] == "110"
    assert summary["buy_source_count"] == 6
    assert summary["qualifying_fill_allocation_count"] == 6


def _post_base_scope_pinned_fixture(tmp_path):
    seed_summary = {
        "post_base_sale_lot_count": 32,
        "post_base_buy_source_count": 48,
        "post_base_exact_fill_source_count": 11,
        "post_base_exact_fill_quantity_exact": "110",
    }
    _, _, pinned = _five_role_schema_two_fixture(
        tmp_path,
        seed_summary=seed_summary,
        seed_post_base_history=_synthetic_post_base_seed_history(),
    )
    return pinned


def _post_base_scope_parity_errors(pinned):
    return _validate_normalized_graph_source_parity(
        pinned["normalized_graph"], pinned["roles"]["canonical"],
        pinned["receipt"],
    )


@pytest.mark.parametrize("tamper", ("cutoff", "row_count", "digest"))
def test_five_role_verifier_rejects_tampered_historical_seed_scope(tmp_path, tamper):
    pinned = _post_base_scope_pinned_fixture(tmp_path)
    assert _post_base_scope_parity_errors(pinned) == []
    corrupt = copy.deepcopy(pinned)
    scope = corrupt["normalized_graph"]["normalized_graph_preimage"]["summary"][
        "post_base_metrics_scope"
    ]
    if tamper == "cutoff":
        scope["through_trade_date"] = "2026-10-15"
    elif tamper == "row_count":
        scope["source_row_count"] = 79
    else:
        scope["source_set_sha256"] = "0" * 64

    assert any(
        "five-role historical seed metrics scope is missing or stale" in error
        for error in _post_base_scope_parity_errors(corrupt)
    )


def test_five_role_verifier_rejects_seed_scope_without_contract_marker(tmp_path):
    pinned = _post_base_scope_pinned_fixture(tmp_path)
    assert _post_base_scope_parity_errors(pinned) == []
    corrupt = copy.deepcopy(pinned)
    corrupt["normalized_graph"]["normalized_graph_preimage"].pop(
        "post_base_scope_contract_version"
    )

    assert any(
        "five-role post-base scope is missing its contract marker" in error
        for error in _post_base_scope_parity_errors(corrupt)
    )


def test_five_role_verifier_rejects_changed_later_fill_trade_date(tmp_path):
    pinned = _post_base_scope_pinned_fixture(tmp_path)
    preimage = pinned["normalized_graph"]["normalized_graph_preimage"]
    preimage["source_transition_evidence"]["durable_fill_events"] = [
        {"durable_source_id": "synthetic-later-fill", "trade_date": "2026-10-15"}
    ]
    preimage["summary"]["post_base_metrics_scope"][
        "later_durable_fill_transition_count"
    ] = 1
    pinned["roles"]["canonical"]["summary"] = copy.deepcopy(
        preimage["summary"]
    )
    assert not any(
        "five-role historical seed metrics scope is missing or stale" in error
        for error in _post_base_scope_parity_errors(pinned)
    )

    preimage["source_transition_evidence"]["durable_fill_events"][0][
        "trade_date"
    ] = "2026-10-14"
    assert any(
        "five-role historical seed metrics scope is missing or stale" in error
        for error in _post_base_scope_parity_errors(pinned)
    )


def test_five_role_legacy_seed_counters_without_scope_marker_stay_compatible(
    tmp_path,
):
    pinned = _post_base_scope_pinned_fixture(tmp_path)
    preimage = pinned["normalized_graph"]["normalized_graph_preimage"]
    preimage.pop("post_base_scope_contract_version")
    preimage["summary"].pop("post_base_metrics_scope")
    pinned["roles"]["canonical"]["summary"].pop("post_base_metrics_scope")

    assert _post_base_scope_parity_errors(pinned) == []


@pytest.mark.parametrize("role_name", ("canonical", "normalized graph"))
def test_five_role_verifier_rejects_stale_current_summary(tmp_path, role_name):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    summary = (
        corrupt["roles"]["canonical"]["summary"]
        if role_name == "canonical"
        else corrupt["normalized_graph"]["normalized_graph_preimage"]["summary"]
    )
    summary.update({
        "buy_source_count": 0,
        "qualifying_fill_allocation_count": 0,
        "active_recovery_source_count": 13,
        "current_unfilled_active_source_quantity_exact": "999",
        "open_sale_quantity_exact": "123.5",
        "economically_unrestored_quantity_exact": "1122.5",
    })
    errors = validate_five_role_governance_publication(corrupt)
    for field in (
        "buy_source_count",
        "qualifying_fill_allocation_count",
        "active_recovery_source_count",
        "current_unfilled_active_source_quantity_exact",
        "open_sale_quantity_exact",
        "economically_unrestored_quantity_exact",
    ):
        assert any(
            f"five-role {role_name} current summary {field} differs from current rows"
            in error
            for error in errors
        ), errors


@pytest.mark.parametrize(
    "classifications",
    (
        ["MIXED_RECOVERY_AND_NON_RECOVERY"],
        [
            "REVIEWED_ECONOMIC_FILLED_RECOVERY",
            "SURPLUS_CORE_NON_RECOVERY",
        ],
    ),
)
def test_five_role_accepts_explicit_mixed_source_semantics(
    tmp_path, classifications
):
    _, published, pinned = _five_role_schema_two_fixture(
        tmp_path,
        buy_source_classifications=classifications,
    )

    assert validate_five_role_governance_publication(
        pinned, expected_release_id=published["release_id"]
    ) == []


def test_five_role_pinned_reader_rejects_wrong_release_and_extra_files(tmp_path):
    publication_root, published, _ = _five_role_schema_two_fixture(tmp_path)

    with pytest.raises(ValueError, match="current release mismatch"):
        read_pinned_five_role_governance_release(
            publication_root,
            expected_release_id="f" * 64,
        )
    release_dir = Path(published["release_dir"])
    (release_dir / "unexpected.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing or extra files"):
        read_pinned_five_role_governance_release(publication_root)


@pytest.mark.parametrize(
    ("corruption", "expected_error"),
    (
        ("mixed_generation", "governance binding mismatch"),
        ("buy410_credit", "independent target-build semantics are invalid"),
        ("mixed_lot_overallocation", "active-source allocation parity mismatch"),
        ("partial_source", "active-source quantity parity mismatch"),
        (
            "buy_source_unattributed_overlap",
            "buy-source is both exactly classified and unattributed",
        ),
        ("buy_source_quantity_mismatch", "buy-source quantity parity mismatch"),
        (
            "buy_source_missing_exact_classification",
            "buy-source exact quantity classifications are missing or invalid",
        ),
        (
            "buy_source_missing_non_recovery_semantic_classification",
            "buy-source semantic classifications do not cover exact quantity buckets",
        ),
        (
            "duplicate_fill_allocation",
            "fill allocation identity is missing or duplicated",
        ),
        ("expired_credit_restored", "expired terminal decision retains current credit"),
        ("withdrawal_history_removed", "withdrawn terminal history is missing"),
        ("path_lineage", "schema-2 path lineage mismatch"),
    ),
)
def test_five_role_schema_two_verifier_fails_closed_on_corruption(
    tmp_path, corruption, expected_error
):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    preimage = corrupt["normalized_graph"]["normalized_graph_preimage"]

    if corruption == "mixed_generation":
        corrupt["roles"]["dynamic"]["governance_binding"][
            "generation_id"
        ] = "mixed-generation"
    elif corruption == "buy410_credit":
        preimage["independent_target_build_sources"][0][
            "economic_restoration_credit_quantity_exact"
        ] = "1"
    elif corruption == "mixed_lot_overallocation":
        preimage["active_recovery_allocations"][1]["quantity_exact"] = "3"
    elif corruption == "partial_source":
        preimage["active_recovery_sources"][0]["source_quantity_exact"] = "6"
        preimage["active_recovery_sources"][0]["unattributed_quantity_exact"] = "1"
    elif corruption == "buy_source_unattributed_overlap":
        source = preimage["buy_sources"][0]
        source["non_recovery_quantity_exact"] = "0"
        source["unattributed_quantity_exact"] = "2"
    elif corruption == "buy_source_quantity_mismatch":
        preimage["buy_sources"][0]["source_quantity_exact"] = "6"
    elif corruption == "buy_source_missing_exact_classification":
        del preimage["buy_sources"][0]["non_recovery_quantity_exact"]
    elif corruption == "buy_source_missing_non_recovery_semantic_classification":
        preimage["buy_sources"][0]["classifications"] = [
            "QUALIFYING_FILLED_RECOVERY"
        ]
    elif corruption == "duplicate_fill_allocation":
        preimage["qualifying_fill_allocations"].append(
            copy.deepcopy(preimage["qualifying_fill_allocations"][0])
        )
    elif corruption == "expired_credit_restored":
        preimage["current_terminal_closures"] = [
            copy.deepcopy(preimage["historical_terminal_closures"][0])
        ]
    elif corruption == "withdrawal_history_removed":
        preimage["historical_terminal_closures"] = []
    elif corruption == "path_lineage":
        corrupt["roles"]["path"]["lots"][0][
            "effective_lineage_id"
        ] = "wrong-lineage"

    errors = validate_five_role_governance_publication(corrupt)
    assert any(expected_error in error for error in errors), errors


@pytest.mark.parametrize("explicit_references", [False, True])
def test_five_role_withdrawn_lot_accepts_exact_event_and_legacy_index_omission(
    tmp_path, explicit_references
):
    def annotate(lots):
        lots[1]["current_terminal_credit_state"] = "WITHDRAWN_EXPIRED_HISTORY_RETAINED"
        if explicit_references:
            lots[1]["withdrawal_event_ids"] = ["expired-withdrawal-1"]

    _, _, pinned = _five_role_schema_two_fixture(tmp_path, sale_lot_mutator=annotate)
    assert validate_five_role_governance_publication(pinned) == []


@pytest.mark.parametrize(
    ("lot_index", "references", "credit_state", "expected_error"),
    [
        (0, ["expired-withdrawal-1"], None, "different exact lot"),
        (1, ["unknown-event"], None, "reference is unknown"),
        (1, ["expired-withdrawal-1"] * 2, None, "malformed or duplicated"),
        (1, "expired-withdrawal-1", None, "malformed or duplicated"),
        (1, None, None, "malformed or duplicated"),
        (1, [{}], None, "malformed or duplicated"),
        (1, [""], None, "malformed or duplicated"),
        (0, [], "WITHDRAWN_EXPIRED_HISTORY_RETAINED", "no same-lot withdrawal event"),
    ],
)
def test_five_role_rejects_false_or_malformed_lot_withdrawal_references(
    tmp_path, lot_index, references, credit_state, expected_error
):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    lot = corrupt["normalized_graph"]["normalized_graph_preimage"]["immutable_sale_lots"][lot_index]
    lot["withdrawal_event_ids"] = references
    if credit_state is not None:
        lot["current_terminal_credit_state"] = credit_state
    errors = validate_five_role_governance_publication(corrupt)
    assert any(expected_error in error for error in errors), errors


@pytest.mark.parametrize(
    "field",
    ["tenant_session_id", "account_id", "orderbook_id", "recovery_cycle_id",
     "sale_transaction_id", "sale_timestamp"],
)
def test_five_role_withdrawal_reference_requires_exact_source_scope(tmp_path, field):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    preimage = corrupt["normalized_graph"]["normalized_graph_preimage"]
    preimage["immutable_sale_lots"][1]["withdrawal_event_ids"] = ["expired-withdrawal-1"]
    preimage["terminal_withdrawal_events"][0][field] = "foreign-source"
    errors = validate_five_role_governance_publication(corrupt)
    assert any("different exact lot" in error for error in errors), errors


def test_five_role_cas_readback_rejects_stale_compare_and_receipt(tmp_path):
    _, published, pinned = _five_role_schema_two_fixture(tmp_path)
    stale_compare = copy.deepcopy(published)
    stale_compare["previous_release_id"] = "c" * 64
    errors = validate_five_role_cas_readback(stale_compare, pinned)
    assert any("previous release" in error for error in errors)

    stale_receipt = copy.deepcopy(published)
    stale_receipt["receipt_raw_sha256"] = "d" * 64
    errors = validate_five_role_cas_readback(stale_receipt, pinned)
    assert any("receipt hash" in error for error in errors)


@pytest.mark.parametrize(
    ("role", "replacement", "expected_error"),
    (
        (
            "remediation",
            [],
            "remediation semantic rows are missing or empty",
        ),
        (
            "dynamic",
            [{"sale_lot_ids": ["foreign-lot"]}],
            "dynamic[0] sale-lot scope is duplicated or unknown",
        ),
        (
            "mirror",
            [],
            "mirror semantic rows are missing or empty",
        ),
    ),
)
def test_five_role_semantic_role_rows_must_cover_normalized_graph(
    tmp_path, role, replacement, expected_error
):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    corrupt["roles"][role]["rows"] = replacement

    errors = validate_five_role_governance_publication(corrupt)
    assert any(expected_error in error for error in errors), errors


def test_five_role_ordinary_active_source_cannot_receive_execution_credit(tmp_path):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    source = corrupt["normalized_graph"]["normalized_graph_preimage"][
        "active_recovery_sources"
    ][0]
    source["executed_recovery_credit_quantity_exact"] = "1"

    errors = validate_five_role_governance_publication(corrupt)
    assert any(
        "active unfilled source grants economic or executed credit" in error
        for error in errors
    ), errors


def _five_role_rewrite_native_source(pinned, role, mutate):
    binding = next(
        row
        for row in pinned["normalized_graph"]["source_bindings"]
        if row["role"] == role
    )
    path = Path(binding["path"])
    payload = json.loads(path.read_text(encoding="utf-8"))
    mutate(payload)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _five_role_generic_scoped_sources():
    return [
        (
            "buy_source_classification_correction",
            {
                "artifact": "TEST_BUY_SOURCE_CLASSIFICATION_CORRECTION",
                "schema_version": 1,
                "scope": {
                    "tenant_session_id": "primary",
                    "account_id": "100001",
                },
                "source_id": "buy-fill-1",
                "classification": "CORE_OR_SURPLUS_NON_RECOVERY",
            },
        ),
        (
            "stop_metadata_refresh",
            {
                "artifact": "TEST_STOP_METADATA_REFRESH",
                "schema_version": 1,
                "scope": {
                    "tenant_session_id": "secondary",
                    "account_id": "200002",
                },
                "rows": [{"stop_loss_id": "stop-1", "status": "CURRENT"}],
            },
        ),
    ]


def test_five_role_generic_scoped_sources_do_not_shadow_native_bundles(tmp_path):
    _, published, pinned = _five_role_schema_two_fixture(
        tmp_path,
        extra_source_payloads=_five_role_generic_scoped_sources(),
    )

    assert validate_five_role_governance_publication(
        pinned, expected_release_id=published["release_id"]
    ) == []
    assert [
        row["binding_role"]
        for row in pinned["receipt"]["native_mcp_account_bindings"]
    ] == ["native_mcp_primary", "native_mcp_secondary"]


def test_five_role_generic_scoped_source_cannot_replace_native_bundle(tmp_path):
    _, _, pinned = _five_role_schema_two_fixture(
        tmp_path,
        extra_source_payloads=_five_role_generic_scoped_sources(),
    )

    _five_role_rewrite_native_source(
        pinned,
        "native_mcp_primary",
        lambda payload: payload["scope"].update(account_id="9999999"),
    )
    errors = validate_five_role_governance_publication(pinned)

    assert any("exact account bundles are incomplete" in error for error in errors)
    assert not any("duplicate native MCP account bundle" in error for error in errors)


@pytest.mark.parametrize(
    ("corruption", "expected_error"),
    (
        ("scope", "exact account bundles are incomplete"),
        ("semantic_role", "semantic source set is incomplete"),
        ("stale", "account bundle is stale"),
        ("transactions", "raw transaction boundary is incomplete"),
        ("authorization", "bundle authorization is not off"),
    ),
)
def test_five_role_native_account_evidence_fails_closed(
    tmp_path, corruption, expected_error
):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)

    def mutate(payload):
        if corruption == "scope":
            payload["scope"]["account_id"] = "9999999"
        elif corruption == "semantic_role":
            payload["sources"][1]["tool"] = "avanza_accounts"
        elif corruption == "stale":
            payload["generated_at"] = "2026-10-15T08:00:00+02:00"
        elif corruption == "transactions":
            row = next(
                source
                for source in payload["sources"]
                if source["tool"] == "avanza_transactions"
            )
            row["result"]["result"]["truncation_risk"] = True
            row["result"]["result"]["raw_payload"]["transactions"] = []
        elif corruption == "authorization":
            payload["live_authorization_state"]["authorization_state"] = "ACTIVE"
            payload["live_authorization_state"]["authorized_account_count"] = 1
            payload["live_authorization_state"]["authorized_accounts"] = [
                payload["scope"]["account_id"]
            ]
            payload["live_authorization_state"]["live_trading"] = True
        else:
            raise AssertionError(corruption)

    _five_role_rewrite_native_source(pinned, "native_mcp_primary", mutate)
    errors = validate_five_role_governance_publication(pinned)
    assert any(expected_error in error for error in errors), errors


@pytest.mark.parametrize(
    ("corruption", "expected_error"),
    (
        ("chronology", "raw chronology is incomplete"),
        ("active_orders", "active order/stop evidence is incomplete"),
        ("chart", "native chart evidence is incomplete"),
        ("calendar", "exchange calendar is incomplete"),
        ("adjustment", "adjustment/corporate-action basis is incomplete"),
        ("boundary", "exclusive path boundary is invalid"),
        ("sessions", "session/gap/truncation coverage is incomplete"),
        ("prices", "low/drop/close/current evidence is invalid"),
        ("alarm", "first 8 percent alarm is invalid"),
        ("stage", "stage crossing/service evidence is invalid"),
    ),
)
def test_five_role_schema_two_path_contract_fails_closed(
    tmp_path, corruption, expected_error
):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    row = corrupt["roles"]["path"]["lots"][0]

    if corruption == "chronology":
        row["raw_transaction_chronology"]["truncation_risk"] = True
    elif corruption == "active_orders":
        row["active_order_stop_evidence"]["complete"] = False
    elif corruption == "chart":
        row["native_chart_evidence"]["point_count"] = 0
    elif corruption == "calendar":
        row["exchange_calendar"]["missing_session_dates"] = ["2026-10-06"]
    elif corruption == "adjustment":
        row["adjustment_corporate_action_basis"]["price_adjustment_factor"] = "0"
    elif corruption == "boundary":
        row["path_boundary"]["exclusive"] = False
    elif corruption == "sessions":
        row["session_coverage"]["complete"] = False
    elif corruption == "prices":
        row["price_path"]["values_are_separate_observations"] = False
    elif corruption == "alarm":
        row["first_8pct_review_alarm"]["threshold_drop_percent"] = "7"
    elif corruption == "stage":
        row["recorded_stages"][0]["service_at_crossing"]["status"] = "UNKNOWN"
    else:
        raise AssertionError(corruption)

    errors = validate_five_role_governance_publication(corrupt)
    assert any(expected_error in error for error in errors), errors


def _rehash_five_role_fail_closed_attempts(row):
    evidence = row["fail_closed_evidence"]
    for attempt in evidence["attempts"]:
        preimage = dict(attempt)
        preimage.pop("attempt_record_sha256", None)
        attempt["attempt_record_sha256"] = _canonical_json_sha256(preimage)
    evidence["attempt_set_sha256"] = _canonical_json_sha256(evidence["attempts"])


def test_five_role_fail_closed_path_publishes_structurally_without_completion_credit(
    tmp_path,
):
    _, published, pinned = _five_role_schema_two_fixture(
        tmp_path,
        fail_closed_path=True,
    )

    assert validate_five_role_governance_publication(
        pinned, expected_release_id=published["release_id"]
    ) == []
    assert pinned["receipt"]["structural_status"] == "PASSED"
    assert pinned["receipt"]["completion_blocker_codes"] == [
        "PATH_EVIDENCE_INCOMPLETE"
    ]
    assert pinned["normalized_graph"]["completion_blocker_codes"] == [
        "PATH_EVIDENCE_INCOMPLETE"
    ]
    assert pinned["roles"]["path"]["completion_blocker_codes"] == [
        "PATH_EVIDENCE_INCOMPLETE"
    ]
    credit = pinned["roles"]["path"]["lots"][0]["fail_closed_evidence"][
        "governance_credit"
    ]
    assert set(credit.values()) == {"0"}


def test_five_role_missed_path_publishes_only_with_exact_missed_stage(tmp_path):
    _, published, pinned = _five_role_schema_two_fixture(
        tmp_path,
        fail_closed_path="REPAIR_REQUIRED_MISSED_PATH",
    )

    assert validate_five_role_governance_publication(
        pinned, expected_release_id=published["release_id"]
    ) == []
    assert pinned["receipt"]["completion_blocker_codes"] == [
        "PATH_EVIDENCE_INCOMPLETE",
        "REPAIR_REQUIRED_MISSED_PATH",
    ]

    corrupt = copy.deepcopy(pinned)
    corrupt["roles"]["path"]["lots"][0]["recorded_stages"][0][
        "service_at_crossing"
    ]["status"] = "VALID_ACTIVE_SAME_SALE_ROW_AT_CROSSING"
    errors = validate_five_role_governance_publication(corrupt)
    assert any("repair-required path has no exact missed stage" in error for error in errors)


@pytest.mark.parametrize(
    ("corruption", "expected_error"),
    (
        ("missing_envelope", "evidence envelope is invalid"),
        ("missing_surface", "attempt coverage differs from unavailable surfaces"),
        ("forged_planning_credit", "grants planning/accounting/executed/economic credit"),
        ("forged_row_accounting_credit", "grants current_accounting_credit_quantity"),
        ("future_attempt", "attempt time is invalid"),
        ("wrong_scope", "attempt scope is invalid"),
        ("unbound_source", "attempt source binding is invalid"),
        ("foreign_account_source", "attempt source binding is invalid"),
        ("noncanonical_order", "attempt order is not canonical"),
        ("unknown_outcome", "attempt outcome is invalid"),
        ("duplicate_attempt_id", "attempt identity is missing or duplicated"),
        ("completion_eligible", "claims completion eligibility"),
        ("tampered_digest", "attempt digest is invalid"),
    ),
)
def test_five_role_fail_closed_path_attempt_contract_rejects_false_structural_pass(
    tmp_path, corruption, expected_error
):
    _, _, pinned = _five_role_schema_two_fixture(
        tmp_path,
        fail_closed_path=True,
    )
    corrupt = copy.deepcopy(pinned)
    row = corrupt["roles"]["path"]["lots"][0]
    evidence = row["fail_closed_evidence"]

    if corruption == "missing_envelope":
        del row["fail_closed_evidence"]
    elif corruption == "missing_surface":
        evidence["attempts"].pop()
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "forged_planning_credit":
        evidence["governance_credit"]["planning_credit_quantity_exact"] = "1"
    elif corruption == "forged_row_accounting_credit":
        row["current_accounting_credit_quantity"] = "1"
    elif corruption == "future_attempt":
        evidence["attempts"][0]["attempted_at"] = "2026-10-15T10:01:00+02:00"
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "wrong_scope":
        evidence["attempts"][0]["account_id"] = "9999999"
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "unbound_source":
        evidence["attempts"][0]["source_binding_roles"] = ["not-bound"]
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "foreign_account_source":
        evidence["attempts"][0]["source_binding_roles"] = [
            "native_mcp_secondary"
        ]
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "noncanonical_order":
        evidence["attempts"].reverse()
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "unknown_outcome":
        evidence["attempts"][0]["outcome"] = "SUCCEEDED"
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "duplicate_attempt_id":
        evidence["attempts"][1]["attempt_id"] = evidence["attempts"][0][
            "attempt_id"
        ]
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "completion_eligible":
        evidence["attempts"][0]["completion_eligible"] = True
        _rehash_five_role_fail_closed_attempts(row)
    elif corruption == "tampered_digest":
        evidence["attempts"][0]["method"] = "tampered"
        evidence["attempt_set_sha256"] = _canonical_json_sha256(
            evidence["attempts"]
        )
    else:
        raise AssertionError(corruption)

    errors = validate_five_role_governance_publication(corrupt)
    assert any(expected_error in error for error in errors), errors


def test_five_role_fail_closed_attempt_ids_are_unique_across_lots(tmp_path):
    _, _, pinned = _five_role_schema_two_fixture(
        tmp_path,
        fail_closed_path=True,
    )
    corrupt = copy.deepcopy(pinned)
    first = corrupt["roles"]["path"]["lots"][0]
    second = corrupt["roles"]["path"]["lots"][1]
    for field in (
        "raw_transaction_chronology",
        "active_order_stop_evidence",
        "native_chart_evidence",
        "exchange_calendar",
        "adjustment_corporate_action_basis",
        "path_boundary",
        "session_coverage",
        "price_path",
    ):
        second.pop(field)
    second["first_8pct_review_alarm"] = {
        "crossed": False,
        "status": "FIRST_CROSSING_UNAVAILABLE",
    }
    second["strict_schema2_status"] = "PATH_EVIDENCE_INCOMPLETE"
    second["path_governance_state"] = "PATH_EVIDENCE_INCOMPLETE"
    second["blocker_codes"] = ["PATH_EVIDENCE_INCOMPLETE"]
    second["fail_closed_evidence"] = copy.deepcopy(first["fail_closed_evidence"])
    for attempt in second["fail_closed_evidence"]["attempts"]:
        attempt["sale_lot_id"] = second["sale_lot_id"]
        attempt["sale_transaction_id"] = second["sale_transaction_id"]
    _rehash_five_role_fail_closed_attempts(second)

    errors = validate_five_role_governance_publication(corrupt)
    assert any("duplicated across lots" in error for error in errors), errors


def test_five_role_fail_closed_attempt_rejects_ambiguous_source_role(tmp_path):
    with pytest.raises(
        ValueError,
        match="attempt source binding is invalid",
    ):
        _five_role_schema_two_fixture(
            tmp_path,
            fail_closed_path=True,
            extra_source_payloads=[
                ("native_mcp_primary", {"artifact": "AMBIGUOUS_SOURCE_ROLE"})
            ],
        )
    assert not (tmp_path / "five-role-publication" / "current").exists()


def test_five_role_publisher_rejects_malformed_fail_closed_evidence_before_swap(
    tmp_path,
):
    def remove_attempt_envelope(path_payload):
        path_payload["lots"][0].pop("fail_closed_evidence")

    with pytest.raises(
        ValueError,
        match="staged publication failed independent semantic validation",
    ):
        _five_role_schema_two_fixture(
            tmp_path,
            fail_closed_path=True,
            path_payload_mutator=remove_attempt_envelope,
        )
    assert not (tmp_path / "five-role-publication" / "current").exists()


def test_five_role_path_blockers_equal_exact_row_level_union(tmp_path):
    _, _, pinned = _five_role_schema_two_fixture(
        tmp_path,
        fail_closed_path=True,
    )
    corrupt = copy.deepcopy(pinned)
    corrupt["roles"]["path"]["completion_blocker_codes"] = []

    errors = validate_five_role_governance_publication(corrupt)
    assert any("exact row-level union" in error for error in errors), errors


def test_five_role_complete_path_cannot_embed_fail_closed_evidence(tmp_path):
    _, _, blocked = _five_role_schema_two_fixture(tmp_path, fail_closed_path=True)
    complete_root = tmp_path / "complete"
    complete_root.mkdir()
    _, _, pinned = _five_role_schema_two_fixture(complete_root)
    corrupt = copy.deepcopy(pinned)
    corrupt["roles"]["path"]["lots"][0]["fail_closed_evidence"] = copy.deepcopy(
        blocked["roles"]["path"]["lots"][0]["fail_closed_evidence"]
    )

    errors = validate_five_role_governance_publication(corrupt)
    assert any("complete path contains fail-closed evidence" in error for error in errors)


def test_five_role_fail_closed_state_cannot_hide_complete_exact_evidence(tmp_path):
    blocked_root = tmp_path / "blocked"
    blocked_root.mkdir()
    _, _, blocked = _five_role_schema_two_fixture(
        blocked_root,
        fail_closed_path=True,
    )
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    row = corrupt["roles"]["path"]["lots"][0]
    row["strict_schema2_status"] = "PATH_EVIDENCE_INCOMPLETE"
    row["path_governance_state"] = "PATH_EVIDENCE_INCOMPLETE"
    row["blocker_codes"] = ["PATH_EVIDENCE_INCOMPLETE"]
    row["fail_closed_evidence"] = copy.deepcopy(
        blocked["roles"]["path"]["lots"][0]["fail_closed_evidence"]
    )

    errors = validate_five_role_governance_publication(corrupt)
    assert any("has no unavailable evidence surface" in error for error in errors)


def test_five_role_fail_closed_path_state_requires_global_blocker(tmp_path):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    row = corrupt["roles"]["path"]["lots"][0]
    row["strict_schema2_status"] = "REPAIR_REQUIRED_MISSED_PATH"
    row["path_governance_state"] = "REPAIR_REQUIRED_MISSED_PATH"
    row["blocker_codes"] = ["REPAIR_REQUIRED_MISSED_PATH"]

    errors = validate_five_role_governance_publication(corrupt)
    assert any(
        "missing from global completion blockers" in error for error in errors
    ), errors


def test_five_role_native_evaluation_freshness_is_enforced(tmp_path):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    corrupt = copy.deepcopy(pinned)
    corrupt["normalized_graph"]["evaluated_at"] = "2026-10-15T12:30:00+02:00"

    errors = validate_five_role_governance_publication(corrupt)
    assert any("stale" in error for error in errors), errors


def test_five_role_native_generation_bundle_bytes_and_identity_are_bound(tmp_path):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path)
    generation_binding = next(
        row
        for row in pinned["normalized_graph"]["source_bindings"]
        if row["role"] == "native_mcp_generation_receipt"
    )
    generation_receipt = json.loads(
        Path(generation_binding["path"]).read_text(encoding="utf-8")
    )
    bundle_path = Path(generation_receipt["bundle_path"])
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle["generation_id"] = "wrong-native-generation"
    bundle_path.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")

    errors = validate_five_role_governance_publication(pinned)
    assert any("generation bundle raw hash mismatch" in error for error in errors), errors
    assert any("generation identity mismatch" in error for error in errors), errors


def test_five_role_cas_accepts_cli_publication_wrapper(tmp_path):
    _, published, pinned = _five_role_schema_two_fixture(tmp_path)

    assert validate_five_role_cas_readback(
        {"publication": copy.deepcopy(published)}, pinned
    ) == []


def test_five_role_cas_unknown_outcome_fails_closed(tmp_path):
    _, published, pinned = _five_role_schema_two_fixture(tmp_path)
    unknown = copy.deepcopy(published)
    unknown["readback_status"] = "UNKNOWN"

    errors = validate_five_role_cas_readback(unknown, pinned)
    assert any("did not finish with committed readback" in error for error in errors)


def _synthetic_seven_replacement_six_fill_case(tmp_path):
    """Exercise source churn with inert identities and bound native chronology."""

    bindings, _ = _five_role_native_fixture_sources(tmp_path)
    graph = {
        "immutable_sale_lots": [],
        "active_recovery_sources": [],
        "active_recovery_allocations": [],
        "independent_target_build_sources": [],
        "buy_sources": [],
        "qualifying_fill_allocations": [],
    }
    replacement_rows = []
    fill_rows = []
    native_stops = {"primary": [], "secondary": []}
    raw_transactions = {"primary": [], "secondary": []}

    def account_for(index):
        return ("primary", "100001") if index <= 3 else ("secondary", "200002")

    for index in range(1, 7):
        tenant, account = account_for(index)
        old_id = f"synthetic-old-recovery-{index}"
        new_id = f"synthetic-new-recovery-{index}"
        lot_id = f"synthetic-eth-lot-{index}"
        lineage_id = f"synthetic-eth-lineage-{index}"
        graph["immutable_sale_lots"].append({
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": "791709",
            "sale_lot_id": lot_id,
            "sale_transaction_id": f"synthetic-eth-sale-{index}",
            "effective_lineage_id": lineage_id,
            "normalized_sold_quantity_exact": "10",
            "qualifying_filled_quantity_exact": "0",
            "active_recovery_quantity_exact": "10",
            "terminal_closure_quantity_exact": "0",
            "remaining_open_quantity_exact": "0",
            "economic_unrestored_quantity_exact": "10",
        })
        graph["active_recovery_sources"].append({
            "source_id": old_id,
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": "791709",
            "effective_lineage_id": lineage_id,
            "source_quantity_exact": "10",
            "allocated_recovery_quantity_exact": "10",
            "economic_restoration_credit_quantity_exact": "0",
            "executed_recovery_credit_quantity_exact": "0",
        })
        graph["active_recovery_allocations"].append({
            "allocation_id": f"synthetic-eth-allocation-{index}",
            "source_id": old_id,
            "sale_lot_id": lot_id,
            "effective_lineage_id": lineage_id,
            "quantity_exact": "10",
        })
        replacement_rows.append({
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": "791709",
            "source_class": "RECOVERY",
            "old_source_id": old_id,
            "replacement_source_id": new_id,
            "side": "BUY",
            "quantity_exact": "10",
            "old_source_absent_current": True,
            "replacement_source_active": True,
            "tuple_except_source_id_and_strategy_reason_unchanged": True,
        })
        native_stops[tenant].append({
            "stop_loss_id": new_id,
            "account_id": account,
            "orderbook_id": "791709",
            "side": "BUY",
            "status": "ACTIVE",
            "volume": 10,
        })

        fill_parent = f"synthetic-fill-parent-{index}"
        durable_id = f"synthetic-durable-fill-{index}"
        fill_lot_id = f"synthetic-fill-lot-{index}"
        fill_lineage_id = f"synthetic-fill-lineage-{index}"
        orderbook_id = str(1000 + index)
        quantity = index + 1
        graph["immutable_sale_lots"].append({
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": orderbook_id,
            "sale_lot_id": fill_lot_id,
            "sale_transaction_id": f"synthetic-fill-sale-{index}",
            "effective_lineage_id": fill_lineage_id,
            "normalized_sold_quantity_exact": str(quantity),
            "qualifying_filled_quantity_exact": "0",
            "active_recovery_quantity_exact": str(quantity),
            "terminal_closure_quantity_exact": "0",
            "remaining_open_quantity_exact": "0",
            "economic_unrestored_quantity_exact": str(quantity),
        })
        graph["active_recovery_sources"].append({
            "source_id": fill_parent,
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": orderbook_id,
            "effective_lineage_id": fill_lineage_id,
            "source_quantity_exact": str(quantity),
            "allocated_recovery_quantity_exact": str(quantity),
            "economic_restoration_credit_quantity_exact": "0",
            "executed_recovery_credit_quantity_exact": "0",
        })
        graph["active_recovery_allocations"].append({
            "allocation_id": f"synthetic-fill-parent-allocation-{index}",
            "source_id": fill_parent,
            "sale_lot_id": fill_lot_id,
            "effective_lineage_id": fill_lineage_id,
            "quantity_exact": str(quantity),
        })
        fill_rows.append({
            "transition_id": f"synthetic-transition-{index}",
            "tenant_session_id": tenant,
            "account_id": account,
            "orderbook_id": orderbook_id,
            "parent_source_id": fill_parent,
            "durable_source_id": durable_id,
            "target_sale_lot_id": fill_lot_id,
            "target_sale_transaction_id": f"synthetic-fill-sale-{index}",
            "side": "BUY",
            "quantity": quantity,
            "sale_quantity": quantity,
            "prior_filled_quantity": 0,
            "new_filled_quantity": quantity,
            "active_recovery_quantity_after": 0,
            "terminal_closure_quantity_after": 0,
            "remaining_quantity_after": 0,
        })
        raw_transactions[tenant].append({
            "id": durable_id,
            "type": "BUY",
            "date": "2026-10-15",
            "tradeDate": "2026-10-15",
            "cancelled": False,
            "intraday": False,
            "account": {"id": account},
            "orderbook": {"id": orderbook_id},
            "volume": {"value": quantity},
        })

    graph["independent_target_build_sources"].append({
        "source_id": "synthetic-old-target-build",
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "791709",
        "source_quantity_exact": "25",
        "allocated_recovery_quantity_exact": "0",
        "economic_restoration_credit_quantity_exact": "0",
        "executed_recovery_credit_quantity_exact": "0",
        "classification": "INDEPENDENT_TARGET_BUILD_ACTIVE_BUY",
    })
    replacement_rows.append({
        "tenant_session_id": "primary",
        "account_id": "100001",
        "orderbook_id": "791709",
        "source_class": "INDEPENDENT_TARGET_BUILD",
        "old_source_id": "synthetic-old-target-build",
        "replacement_source_id": "synthetic-new-target-build",
        "side": "BUY",
        "quantity_exact": "25",
        "old_source_absent_current": True,
        "replacement_source_active": True,
        "tuple_except_source_id_and_strategy_reason_unchanged": True,
    })
    native_stops["primary"].append({
        "stop_loss_id": "synthetic-new-target-build",
        "account_id": "100001",
        "orderbook_id": "791709",
        "side": "BUY",
        "status": "ACTIVE",
        "volume": 25,
    })

    for binding in bindings:
        if binding["role"] not in {"native_mcp_primary", "native_mcp_secondary"}:
            continue
        path = Path(binding["path"])
        payload = json.loads(path.read_text(encoding="utf-8"))
        tenant = payload["scope"]["tenant_session_id"]
        for call in payload["sources"]:
            tool = call["tool"]
            if tool not in {"avanza_live_snapshot", "avanza_ongoing_orders"}:
                continue
            result = call["result"]["result"]
            if tool == "avanza_live_snapshot":
                result["stoplosses"]["stoplosses"] = copy.deepcopy(native_stops[tenant])
            else:
                result["stoplosses"] = copy.deepcopy(native_stops[tenant])
            call["payload_sha256"] = _canonical_json_sha256(call["result"])
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    native_transaction_path = tmp_path / "synthetic-exact-native-transactions.json"
    native_transaction_path.write_text(
        json.dumps({
            tenant: {"result": {"raw_payload": {"transactions": rows}}}
            for tenant, rows in raw_transactions.items()
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    replacement_path = tmp_path / "synthetic-replacements.json"
    replacement_path.write_text(json.dumps({
        "artifact": "SYNTHETIC_REPLACEMENT_RECEIPT_PRIVATE",
        "schema_version": 1,
        "source_replacements": replacement_rows,
    }, indent=2) + "\n", encoding="utf-8")
    successor_path = tmp_path / "synthetic-durable-fills.json"
    successor_path.write_text(json.dumps({
        "artifact": "SYNTHETIC_DURABLE_FILL_RECEIPT_PRIVATE",
        "schema_version": 1,
        "evidence": {
            "path": str(native_transaction_path),
            "raw_sha256": hashlib.sha256(native_transaction_path.read_bytes()).hexdigest(),
        },
        "transitions": fill_rows,
    }, indent=2) + "\n", encoding="utf-8")
    bindings.extend([
        {"role": "synthetic_replacement_receipt", "path": str(replacement_path)},
        {"role": "synthetic_durable_fill_successor", "path": str(successor_path)},
    ])
    return {
        "graph": graph,
        "bindings": bindings,
        "native_stops": native_stops,
        "native_transaction_path": native_transaction_path,
        "replacement_path": replacement_path,
        "successor_path": successor_path,
    }


def _apply_synthetic_source_transition_case(case):
    return _five_role_apply_native_source_transitions(
        case["graph"],
        _pin_five_role_source_bindings(case["bindings"]),
        datetime.fromisoformat("2026-10-15T10:00:00+02:00"),
    )


def test_seven_source_replacements_and_six_durable_fills_reconcile_exactly(tmp_path):
    case = _synthetic_seven_replacement_six_fill_case(tmp_path)
    case["graph"]["summary"] = {
        "buy_source_count": 0,
        "qualifying_fill_allocation_count": 0,
        "active_recovery_source_count": 13,
        "current_unfilled_active_source_quantity_exact": "999",
        "open_sale_quantity_exact": "123.5",
        "economically_unrestored_quantity_exact": "1122.5",
    }

    evidence = _apply_synthetic_source_transition_case(case)
    _five_role_refresh_current_summary(case["graph"])
    assert {
        field: case["graph"]["summary"][field]
        for field in (
            "buy_source_count",
            "qualifying_fill_allocation_count",
            "active_recovery_source_count",
            "current_unfilled_active_source_quantity_exact",
            "open_sale_quantity_exact",
            "economically_unrestored_quantity_exact",
        )
    } == {
        "buy_source_count": 6,
        "qualifying_fill_allocation_count": 6,
        "active_recovery_source_count": 6,
        "current_unfilled_active_source_quantity_exact": "60",
        "open_sale_quantity_exact": "0",
        "economically_unrestored_quantity_exact": "60",
    }

    assert len(evidence["replacement_events"]) == 7
    assert len(evidence["durable_fill_events"]) == 6
    assert len(evidence["native_active_buy_sources"]) == 7
    assert len(case["graph"]["active_recovery_sources"]) == 6
    assert len(case["graph"]["independent_target_build_sources"]) == 1
    assert len(case["graph"]["buy_sources"]) == 6
    assert len(case["graph"]["qualifying_fill_allocations"]) == 6
    assert len(case["graph"]["active_source_lifecycle_history"]) == 13
    assert all(
        row["source_id"].startswith("synthetic-new-")
        for row in case["graph"]["active_recovery_sources"]
        + case["graph"]["independent_target_build_sources"]
    )
    for lot in case["graph"]["immutable_sale_lots"]:
        sold = int(lot["normalized_sold_quantity_exact"])
        filled = int(lot["qualifying_filled_quantity_exact"])
        active = int(lot["active_recovery_quantity_exact"])
        remaining = int(lot["remaining_open_quantity_exact"])
        assert sold == filled + active + remaining
        assert int(lot["economic_unrestored_quantity_exact"]) == sold - filled
    assert all(
        row["economic_restoration_credit_quantity_exact"] == "0"
        for row in case["graph"]["active_recovery_sources"]
    )
    assert case["graph"]["independent_target_build_sources"][0][
        "economic_restoration_credit_quantity_exact"
    ] == "0"


def test_five_role_source_mismatch_keeps_previous_cas_pointer(tmp_path):
    publication_root, first, _ = _five_role_schema_two_fixture(tmp_path)
    malformed_receipt = {
        "artifact": "SYNTHETIC_REPLACEMENT_RECEIPT_PRIVATE",
        "schema_version": 1,
        "source_replacements": [{
            "old_source_id": "stale-source",
            "replacement_source_id": "foreign-source",
            "tenant_session_id": "secondary",
            "account_id": "200002",
            "orderbook_id": "791709",
            "source_class": "RECOVERY",
            "quantity_exact": "1",
        }],
    }

    with pytest.raises(ValueError, match="source replacement"):
        _five_role_schema_two_fixture(
            tmp_path,
            extra_source_payloads=[("synthetic_replacement", malformed_receipt)],
            expected_current_release_id=first["release_id"],
        )

    assert (publication_root / "current").resolve() == Path(first["release_dir"])
    assert read_pinned_five_role_governance_release(publication_root)[
        "release_id"
    ] == first["release_id"]


@pytest.mark.parametrize(
    "corruption, expected_error",
    (
        ("foreign_replacement", "source replacement"),
        ("wrong_orderbook", "source replacement"),
        ("old_still_active", "source replacement"),
        ("replacement_missing", "source replacement"),
        ("replayed_replacement", "source replacement"),
        ("wrong_replacement_quantity", "source replacement"),
        ("cancelled_replacement", "source replacement"),
        ("expired_replacement", "source replacement"),
        ("replayed_fill", "durable fill transition"),
        ("foreign_fill_lot", "durable fill transition"),
        ("raw_fill_quantity_mismatch", "durable fill transition"),
        ("missing_native_account", "native active BUY"),
    ),
)
def test_source_transition_rejects_unbound_or_conflicting_evidence(
    tmp_path, corruption, expected_error
):
    case = _synthetic_seven_replacement_six_fill_case(tmp_path)
    if corruption in {
        "foreign_replacement", "wrong_orderbook", "replayed_replacement",
        "wrong_replacement_quantity",
    }:
        path = case["replacement_path"]
        payload = json.loads(path.read_text(encoding="utf-8"))
        row = payload["source_replacements"][0]
        if corruption == "foreign_replacement":
            row["account_id"] = "200002"
        elif corruption == "wrong_orderbook":
            row["orderbook_id"] = "999999"
        elif corruption == "replayed_replacement":
            payload["source_replacements"].append(copy.deepcopy(row))
        else:
            row["quantity_exact"] = "9"
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    elif corruption in {
        "old_still_active", "replacement_missing", "cancelled_replacement",
        "expired_replacement",
    }:
        path = next(
            Path(row["path"]) for row in case["bindings"]
            if row["role"] == "native_mcp_primary"
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        for call in payload["sources"]:
            if call["tool"] not in {"avanza_live_snapshot", "avanza_ongoing_orders"}:
                continue
            surface = call["result"]["result"]["stoplosses"]
            rows = surface["stoplosses"] if isinstance(surface, dict) else surface
            if corruption == "old_still_active":
                rows.append({
                    "stop_loss_id": "synthetic-old-recovery-1",
                    "account_id": "100001",
                    "orderbook_id": "791709",
                    "side": "BUY",
                    "status": "ACTIVE",
                    "volume": 10,
                })
            elif corruption == "replacement_missing":
                rows[:] = [
                    row for row in rows
                    if row["stop_loss_id"] != "synthetic-new-recovery-1"
                ]
            elif corruption in {"cancelled_replacement", "expired_replacement"}:
                next(
                    row for row in rows
                    if row["stop_loss_id"] == "synthetic-new-recovery-1"
                )["status"] = (
                    "CANCELLED" if corruption == "cancelled_replacement" else "EXPIRED"
                )
            call["payload_sha256"] = _canonical_json_sha256(call["result"])
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    elif corruption in {"replayed_fill", "foreign_fill_lot"}:
        path = case["successor_path"]
        payload = json.loads(path.read_text(encoding="utf-8"))
        if corruption == "replayed_fill":
            payload["transitions"].append(copy.deepcopy(payload["transitions"][0]))
        else:
            payload["transitions"][0]["target_sale_lot_id"] = "synthetic-fill-lot-2"
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    elif corruption == "raw_fill_quantity_mismatch":
        evidence_path = case["native_transaction_path"]
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        evidence["primary"]["result"]["raw_payload"]["transactions"][0][
            "volume"
        ]["value"] = 999
        evidence_path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        successor_path = case["successor_path"]
        successor = json.loads(successor_path.read_text(encoding="utf-8"))
        successor["evidence"]["raw_sha256"] = hashlib.sha256(
            evidence_path.read_bytes()
        ).hexdigest()
        successor_path.write_text(
            json.dumps(successor, indent=2) + "\n", encoding="utf-8"
        )
    else:
        case["bindings"] = [
            row for row in case["bindings"]
            if row["role"] != "native_mcp_secondary"
        ]

    with pytest.raises(ValueError, match=expected_error):
        _apply_synthetic_source_transition_case(case)


@pytest.mark.parametrize("paper_mode", [False, True])
def test_readonly_publication_accepts_explicit_paper_modes(tmp_path, paper_mode):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path, paper_mode=paper_mode)
    assert validate_five_role_governance_publication(pinned) == []
    for binding in pinned["normalized_graph"]["native_mcp_account_bindings"]:
        payload = json.loads(Path(binding["path"]).read_text())
        assert payload["safety_state"]["paper_trading_enabled"] is paper_mode
        assert payload["live_authorization_state"]["live_trading"] is False


@pytest.mark.parametrize("surface_name", ["bundle", "initial", "final", "snapshot"])
@pytest.mark.parametrize("bad_mode", [None, "true", "false", 0, 1, "MISSING", False])
def test_readonly_publication_rejects_invalid_or_conflicting_paper_evidence(
    tmp_path, surface_name, bad_mode
):
    from scripts import enrich_r17_economic_classification as builder
    _, _, pinned = _five_role_schema_two_fixture(tmp_path, paper_mode=True)
    graph = pinned["normalized_graph"]
    binding = graph["native_mcp_account_bindings"][0]
    path = Path(binding["path"])
    payload = json.loads(path.read_text())
    if surface_name == "bundle":
        surface = payload["safety_state"]
    else:
        role = {"initial": "INITIAL_CAPABILITY_STATE", "final": "FINAL_AUTHORIZATION_READBACK", "snapshot": "LIVE_PORTFOLIO_SNAPSHOT"}[surface_name]
        row = next(row for row in payload["sources"] if builder._five_role_native_semantic_role(row) == role)
        surface = builder._five_role_native_result_surface(row["result"])
        if surface_name == "snapshot":
            surface = surface["capabilities"]
    if bad_mode == "MISSING":
        surface.pop("paper_trading_enabled")
    else:
        surface["paper_trading_enabled"] = bad_mode
    assert not builder._five_role_bundle_paper_mode_consistent(payload)
    assert not buyback_verifier._native_bundle_paper_mode_consistent(payload)
    path.write_text(json.dumps(payload) + "\n")
    sources = [{"role": row["role"], "path": row["path"]} for row in graph["source_bindings"]]
    with pytest.raises(ValueError, match="authorization is not off"):
        builder._five_role_native_account_bindings(
            builder._pin_five_role_source_bindings(sources),
            datetime.fromisoformat(graph["evaluated_at"]),
        )
    errors = buyback_verifier._validate_five_role_native_account_bundles(graph, pinned["receipt"])
    assert any("bundle authorization is not off" in error for error in errors), errors


@pytest.mark.parametrize("field,value", [
    ("authorization_state", "PARTIAL"), ("authorized_account_count", 1),
    ("authorized_account_count", False), ("authorized_account_count", 0.0),
    ("authorized_accounts", ["other"]), ("live_trading", True),
])
def test_readonly_paper_mode_does_not_waive_live_authorization(tmp_path, field, value):
    from scripts import enrich_r17_economic_classification as builder
    sources, _ = _five_role_native_fixture_sources(tmp_path, paper_mode=True)
    payload = json.loads(Path(sources[1]["path"]).read_text())
    row = next(row for row in payload["sources"] if row["tool"] == "avanza_capabilities")
    surface = builder._five_role_native_result_surface(row["result"])
    surface["live_authorization"][field] = value
    assert not builder._five_role_native_authorization_off(surface, "100001")
    assert not buyback_verifier._native_authorization_off(surface, "100001")


@pytest.mark.parametrize("field", ["live_trading_allowed_for_this_session", "live_trading_allowed_for_account"])
@pytest.mark.parametrize("value", [True, None, "false", 0, "MISSING"])
def test_readonly_legacy_bundle_rejects_ambiguous_live_flags(tmp_path, field, value):
    from scripts import enrich_r17_economic_classification as builder
    _, _, pinned = _five_role_schema_two_fixture(tmp_path, paper_mode=True)
    graph = pinned["normalized_graph"]
    path = Path(graph["native_mcp_account_bindings"][0]["path"])
    payload = json.loads(path.read_text())
    payload.pop("safety_state")
    root = payload["live_authorization_state"]
    root.update({
        "paper_trading_enabled": True,
        "live_trading_allowed_for_this_session": False,
        "live_trading_allowed_for_account": False,
        "can_place_live_orders": False,
        "can_cancel_live_orders": False,
    })
    assert builder._five_role_bundle_authorization_off(payload)
    path.write_text(json.dumps(payload) + "\n")
    valid_errors = buyback_verifier._validate_five_role_native_account_bundles(graph, pinned["receipt"])
    assert not any("bundle authorization is not off" in error for error in valid_errors), valid_errors
    if value == "MISSING":
        root.pop(field)
    else:
        root[field] = value
    assert not builder._five_role_bundle_authorization_off(payload)
    path.write_text(json.dumps(payload) + "\n")
    errors = buyback_verifier._validate_five_role_native_account_bundles(graph, pinned["receipt"])
    assert any("bundle authorization is not off" in error for error in errors), errors


@pytest.mark.parametrize("alias", ["top_level", "root_authorization", "nested_capability"])
def test_readonly_paper_mode_rejects_conflicting_optional_alias(tmp_path, alias):
    from scripts import enrich_r17_economic_classification as builder
    sources, _ = _five_role_native_fixture_sources(tmp_path, paper_mode=True)
    payload = json.loads(Path(sources[1]["path"]).read_text())
    if alias == "top_level":
        target = payload
    elif alias == "root_authorization":
        target = payload["live_authorization_state"]
    else:
        row = next(row for row in payload["sources"] if row["tool"] == "avanza_capabilities")
        target = builder._five_role_native_result_surface(row["result"])["live_authorization"]
    target["paper_trading_enabled"] = False
    assert not builder._five_role_bundle_paper_mode_consistent(payload)
    assert not buyback_verifier._native_bundle_paper_mode_consistent(payload)


def _date_only_sale_manifest():
    row = posted_row()
    row.update({
        "trade_timestamp": "2026-10-02T00:00:00",
        "trade_timestamp_precision": "BROKER_DATE_ONLY",
        "date_only_evidence": {
            "schema_version": 1, "raw_date": "2026-10-02",
            "reporting_timezone": "Europe/Stockholm",
            "timezone_basis": "AUTHENTICATED_BROKER_REPORTING_TIMEZONE",
            "day_start_inclusive": "2026-10-02T00:00:00+02:00",
            "day_end_exclusive": "2026-10-03T00:00:00+02:00",
        },
        "active_recovery_quantity_exact": "0",
        "remaining_open_quantity_exact": "6",
        "source_receipt_ids": ["sale-sell-2"],
    })
    for field in ("active_recovery_source_id", "active_recovery_allocation_id",
                  "native_active_parent_receipt_id", "native_child_order_id"):
        row.pop(field, None)
    payload = manifest(rows=[row])
    receipt = payload["source_receipts"][0]["payload"]
    receipt.pop("sequence")
    receipt.update({"trade_timestamp_precision": "BROKER_DATE_ONLY",
                    "date_only_evidence": copy.deepcopy(row["date_only_evidence"]),
                    "intraday": False, "cancelled": False})
    rehash_receipts(payload)
    return payload


def test_date_only_sale_admits_unresolved_lot_preserving_raw_precision_and_replay():
    payload = _date_only_sale_manifest()
    before = base_state()
    result = merge_posted_sale_delta_manifest(before, payload)
    lot = next(x for x in result["immutable_sale_lots"] if x["sale_transaction_id"] == "sell-2")
    assert lot["sale_timestamp"] == "2026-10-02T00:00:00"
    assert lot["sale_timestamp_precision"] == "BROKER_DATE_ONLY"
    assert lot["date_only_evidence"] == payload["posted_sale_rows"][0]["date_only_evidence"]
    assert lot["remaining_open_quantity_exact"] == lot["economic_unrestored_quantity_exact"] == "6"
    assert buyback_verifier._validate_date_only_sale_lot(lot) == []
    assert result["immutable_sale_lots"][:len(before["immutable_sale_lots"]) ] == before["immutable_sale_lots"]
    assert result["qualifying_fill_allocations"] == before["qualifying_fill_allocations"]
    replay = merge_posted_sale_delta_manifest(result, payload)
    assert replay["immutable_sale_lots"] == result["immutable_sale_lots"]


@pytest.mark.parametrize("corruption,match", [
    ("raw_date", "raw broker date"), ("timezone", "evidence schema"),
    ("bounds", "day bounds"), ("sequence", "execution sequence"),
    ("receipt_sequence", "execution sequence"), ("receipt_precision", "field mismatch"),
    ("receipt_intraday", "field mismatch"), ("receipt_cancelled", "field mismatch"),
    ("active", "fully unresolved"), ("filled", "fully unresolved"),
    ("terminal", "fully unresolved"), ("precision_removed", "lose precision"),
    ("normalization_midday", "normalization"), ("normalization_short", "normalization"),
])
def test_date_only_sale_rejects_unproved_time_or_credit(corruption, match):
    payload = _date_only_sale_manifest(); row = payload["posted_sale_rows"][0]
    receipt = payload["source_receipts"][0]["payload"]
    resolution = normalization_resolution(payload)
    if corruption == "raw_date": row["trade_timestamp"] = "2026-10-01T00:00:00"
    elif corruption == "timezone": row["date_only_evidence"].pop("timezone_basis")
    elif corruption == "bounds": row["date_only_evidence"]["day_end_exclusive"] = "2026-10-02T12:00:00+02:00"
    elif corruption == "sequence": row["sale_sequence"] = 1
    elif corruption == "receipt_sequence": receipt["sequence"] = 1
    elif corruption == "receipt_precision": receipt.pop("trade_timestamp_precision")
    elif corruption == "receipt_intraday": receipt["intraday"] = True
    elif corruption == "receipt_cancelled": receipt["cancelled"] = True
    elif corruption in ("active", "filled", "terminal"):
        field = {"active":"active_recovery_quantity_exact", "filled":"qualifying_filled_quantity_exact", "terminal":"terminal_closure_quantity_exact"}[corruption]
        row[field] = "1"; row["remaining_open_quantity_exact"] = "5"
    elif corruption == "precision_removed": row.pop("trade_timestamp_precision")
    elif corruption == "normalization_midday": resolution["normalization_proofs"][0]["effective_at"] = "2026-10-02T12:00:00+02:00"
    elif corruption == "normalization_short": resolution["normalization_proofs"][0]["effective_to"] = "2026-10-02T12:00:00+02:00"
    rehash_receipts(payload)
    with pytest.raises(ValueError, match=match):
        merge_posted_sale_delta_manifest(base_state(), payload, corporate_action_resolution=resolution)


def test_date_only_bounds_preserve_dst_uncertainty_without_execution_instant():
    from scripts.enrich_r17_economic_classification import _posted_sale_date_only_bounds
    evidence = {"schema_version":1,"raw_date":"2026-10-25","reporting_timezone":"Europe/Stockholm",
                "timezone_basis":"AUTHENTICATED_BROKER_REPORTING_TIMEZONE",
                "day_start_inclusive":"2026-10-25T00:00:00+02:00","day_end_exclusive":"2026-10-26T00:00:00+01:00"}
    lower, upper = _posted_sale_date_only_bounds("2026-10-25T00:00:00", evidence)
    assert upper.timestamp() - lower.timestamp() == 25 * 3600
    evidence["day_end_exclusive"] = "2026-10-26T00:00:00+02:00"
    with pytest.raises(ValueError, match="bounds"):
        _posted_sale_date_only_bounds("2026-10-25T00:00:00", evidence)


@pytest.mark.parametrize("field", ["qualifying_filled_quantity_exact", "active_recovery_quantity_exact",
                                  "terminal_closure_quantity_exact", "explicit_current_target_reduction_quantity_exact"])
def test_independent_date_only_lot_rejects_later_credit_inflation(field):
    result = merge_posted_sale_delta_manifest(base_state(), _date_only_sale_manifest())
    lot = next(x for x in result["immutable_sale_lots"] if x["sale_transaction_id"] == "sell-2")
    lot[field] = "1"
    assert any("fully unresolved" in x for x in buyback_verifier._validate_date_only_sale_lot(lot))


def test_independent_date_only_lot_rejects_precision_downgrade():
    result = merge_posted_sale_delta_manifest(base_state(), _date_only_sale_manifest())
    lot = next(x for x in result["immutable_sale_lots"] if x["sale_transaction_id"] == "sell-2")
    lot.pop("sale_timestamp_precision")
    assert any("precision" in x for x in buyback_verifier._validate_date_only_sale_lot(lot))


def _date_only_path_fixture(tmp_path):
    _, _, pinned = _five_role_schema_two_fixture(tmp_path, fail_closed_path=True)
    canonical = pinned["normalized_graph"]["normalized_graph_preimage"]["immutable_sale_lots"][0]
    path_row = pinned["roles"]["path"]["lots"][0]
    evidence = {"schema_version":1,"raw_date":"2026-10-01","reporting_timezone":"Europe/Stockholm",
                "timezone_basis":"AUTHENTICATED_BROKER_REPORTING_TIMEZONE",
                "day_start_inclusive":"2026-10-01T00:00:00+02:00","day_end_exclusive":"2026-10-02T00:00:00+02:00"}
    for row in (canonical, path_row):
        row["sale_timestamp"] = "2026-10-01T00:00:00"
        row["sale_timestamp_precision"] = "BROKER_DATE_ONLY"
        row["date_only_evidence"] = copy.deepcopy(evidence)
    path_row["exclusive_post_sale_start"] = None
    return pinned, canonical, path_row


def test_date_only_downstream_path_accepts_only_honest_incomplete_boundary(tmp_path):
    from scripts import enrich_r17_economic_classification as builder
    pinned, canonical, path_row = _date_only_path_fixture(tmp_path)
    graph = pinned["normalized_graph"]
    summary, blockers = builder._five_role_validate_path_payload(graph["normalized_graph_preimage"], pinned["roles"]["path"])
    assert "PATH_EVIDENCE_INCOMPLETE" in blockers
    assert buyback_verifier._validate_schema_two_path_lineage(graph, pinned["roles"]["path"]) == []
    path_row["fail_closed_evidence"]["attempts"] = [a for a in path_row["fail_closed_evidence"]["attempts"] if "PATH_BOUNDARY" not in a["evidence_surfaces"]]
    _rehash_five_role_fail_closed_attempts(path_row)
    errors = buyback_verifier._validate_schema_two_path_lineage(graph, pinned["roles"]["path"])
    assert any("surface" in error for error in errors), errors


@pytest.mark.parametrize("corruption", ["complete", "precision", "timezone", "timestamp", "exact_boundary"])
def test_date_only_downstream_path_rejects_execution_precision_claims(tmp_path, corruption):
    from scripts import enrich_r17_economic_classification as builder
    pinned, canonical, row = _date_only_path_fixture(tmp_path)
    if corruption == "complete":
        row["strict_schema2_status"] = row["path_governance_state"] = "COMPLETE"
        row["blocker_codes"] = []
    elif corruption == "precision": row.pop("sale_timestamp_precision")
    elif corruption == "timezone": row["date_only_evidence"]["reporting_timezone"] = "UTC"
    elif corruption == "timestamp": row["sale_timestamp"] = "2026-10-01T15:35:00+02:00"
    elif corruption == "exact_boundary": row["exclusive_post_sale_start"] = canonical["sale_timestamp"]
    with pytest.raises(ValueError, match="date-only|sale_timestamp"):
        builder._five_role_validate_path_payload(pinned["normalized_graph"]["normalized_graph_preimage"], pinned["roles"]["path"])
    errors = buyback_verifier._validate_schema_two_path_lineage(pinned["normalized_graph"], pinned["roles"]["path"])
    assert errors
    full_errors = validate_five_role_governance_publication(pinned)
    assert any("date-only" in error for error in full_errors), full_errors


def test_date_only_new_sale_cannot_receive_same_manifest_fill():
    payload = _date_only_sale_manifest(); row = payload["posted_sale_rows"][0]
    fill = transition()
    fill["sale_lot_id"] = row["canonical_lot_id"]
    payload["active_to_fill_transitions"] = [fill]
    # Use existing fully authenticated fixture receipts, but keep the date-only sale.
    receipt_payload = manifest(rows=[], transitions=[fill])
    payload["source_receipts"].extend(receipt_payload["source_receipts"])
    rehash_receipts(payload)
    with pytest.raises(ValueError, match="date-only sale cannot receive"):
        merge_posted_sale_delta_manifest(base_state(), payload)



def _absent_retirement_fixture(tmp_path):
    from scripts import enrich_r17_economic_classification as builder
    base = tmp_path / "base"; base.mkdir()
    _, _, pinned = _five_role_schema_two_fixture(base)
    preimage = copy.deepcopy(pinned["normalized_graph"]["normalized_graph_preimage"])
    fresh = tmp_path / "fresh"; fresh.mkdir()
    bindings, _ = _five_role_native_fixture_sources(fresh, absent_source_ids=["active-recovery-1"])
    bindings = builder._pin_five_role_source_bindings(bindings)
    native = next(x for x in bindings if x["role"] == "native_mcp_primary")
    source = next(x for x in preimage["active_recovery_sources"] if x["source_id"] == "active-recovery-1")
    allocations = [x for x in preimage["active_recovery_allocations"] if x["source_id"] == "active-recovery-1"]
    lot_ids = {x["sale_lot_id"] for x in allocations}
    row = {"event_id":"absent-source-1", "source_id":"active-recovery-1",
           "tenant_session_id":"primary", "account_id":"100001", "orderbook_id":"111",
           "quantity_exact":"5", "cause":"UNKNOWN", "original_source":copy.deepcopy(source),
           "original_allocations":copy.deepcopy(allocations),
           "lot_preimages":[copy.deepcopy(x) for x in preimage["immutable_sale_lots"] if x["sale_lot_id"] in lot_ids],
           "native_bundle_binding":{"path":native["path"],"raw_sha256":native["raw_sha256"]}}
    manifest = {"artifact":builder.ABSENT_BUY_RETIREMENT_ARTIFACT,"schema_version":1,"retirements":[row]}
    path = fresh / "retirements.json"
    path.write_text(json.dumps(manifest)+"\n")
    bindings.append({"role":"absent_source_retirement", "path":str(path)})
    return preimage, builder._pin_five_role_source_bindings(bindings), manifest, path


def _apply_test_retirement(preimage, bindings):
    from scripts import enrich_r17_economic_classification as builder
    builder._five_role_apply_native_source_transitions(preimage, bindings, datetime.fromisoformat("2026-10-15T10:00:00+02:00"))
    builder._five_role_refresh_current_summary(preimage)
    return {"normalized_graph_preimage":preimage,"source_bindings":bindings,
            "native_mcp_account_bindings":builder._five_role_native_account_bindings(bindings,datetime.fromisoformat("2026-10-15T10:00:00+02:00")),
            "current_parity":builder._five_role_current_parity(preimage)}


def test_absent_source_retirement_releases_full_multilot_reservation_once(tmp_path):
    preimage, bindings, manifest, _ = _absent_retirement_fixture(tmp_path)
    before=copy.deepcopy(preimage)
    graph=_apply_test_retirement(preimage,bindings)
    assert buyback_verifier._validate_absent_source_retirements(graph)==[]
    for old,new in zip(before["immutable_sale_lots"],preimage["immutable_sale_lots"]):
        released = "3" if old["sale_lot_id"]=="lot-1" else "2"
        assert Decimal(new["remaining_open_quantity_exact"])==Decimal(old["remaining_open_quantity_exact"])+Decimal(released)
        assert new["active_recovery_quantity_exact"]=="0"
        assert new["qualifying_filled_quantity_exact"]==old["qualifying_filled_quantity_exact"]
        assert new["economic_unrestored_quantity_exact"]==old["economic_unrestored_quantity_exact"]
    event=preimage["source_transition_evidence"]["absent_retirement_events"][0]
    assert event["retirement"]==manifest["retirements"][0]
    assert event["execution_state"]=="UNKNOWN"
    assert event["economic_restoration_credit_quantity_exact"]=="0"
    replay=copy.deepcopy(preimage)
    replay_graph=_apply_test_retirement(replay,bindings)
    assert replay==preimage
    assert buyback_verifier._validate_absent_source_retirements(replay_graph)==[]


@pytest.mark.parametrize("corruption", ["partial", "duplicate", "quantity", "wrong_account", "cause", "still_present", "unknown_status", "malformed_truncation", "empty_alternative", "source_preimage", "lot_drift"])
def test_absent_source_retirement_rejects_unsupported_absence_or_allocation(tmp_path, corruption):
    from scripts import enrich_r17_economic_classification as builder
    preimage, bindings, manifest, path = _absent_retirement_fixture(tmp_path)
    row=manifest["retirements"][0]
    if corruption=="partial": row["original_allocations"].pop()
    elif corruption=="duplicate": manifest["retirements"].append(copy.deepcopy(row))
    elif corruption=="quantity": row["quantity_exact"]="4"
    elif corruption=="wrong_account": row["account_id"]="other"
    elif corruption=="cause": row["cause"]="FILLED"
    elif corruption=="source_preimage": row["original_source"]["source_quantity_exact"]="4"
    elif corruption=="lot_drift": row["lot_preimages"][0]["remaining_open_quantity_exact"]="99"
    elif corruption=="empty_alternative":
        fake=path.parent/"empty-account.json";fake.write_text(json.dumps({"scope":{"tenant_session_id":"primary","account_id":"100001"}}))
        row["native_bundle_binding"]={"path":str(fake),"raw_sha256":hashlib.sha256(fake.read_bytes()).hexdigest()}
        bindings.append({"role":"not_native_empty","path":str(fake)})
    else:
        native=Path(row["native_bundle_binding"]["path"]);payload=json.loads(native.read_text())
        call=next(x for x in payload["sources"] if x["tool"]=="avanza_ongoing_orders")
        surface=builder._five_role_native_result_surface(call["result"])
        if corruption=="malformed_truncation": surface["truncated"]="false"
        else: surface["stoplosses"].append({"stop_loss_id":"active-recovery-1","side":"BUY","status":"PARTIALLY_FILLED" if corruption=="still_present" else "UNKNOWN","account_id":"100001","orderbook_id":"111","volume":5})
        native.write_text(json.dumps(payload))
        row["native_bundle_binding"]["raw_sha256"]=hashlib.sha256(native.read_bytes()).hexdigest()
    path.write_text(json.dumps(manifest))
    bindings=builder._pin_five_role_source_bindings([{"role":x["role"],"path":x["path"]} for x in bindings])
    before=copy.deepcopy(preimage)
    with pytest.raises(ValueError,match="absent-source"):
        builder._five_role_apply_absent_source_retirements(preimage,bindings,datetime.fromisoformat("2026-10-15T10:00:00+02:00"),set())
    assert preimage==before


def test_absent_source_retirement_rejects_fill_or_replacement_conflict(tmp_path):
    from scripts import enrich_r17_economic_classification as builder
    preimage,bindings,_,_=_absent_retirement_fixture(tmp_path)
    with pytest.raises(ValueError,match="conflict"):
        builder._five_role_apply_absent_source_retirements(preimage,bindings,datetime.fromisoformat("2026-10-15T10:00:00+02:00"),{"active-recovery-1"})


@pytest.mark.parametrize("corruption", ["credit", "history", "lot_postimage", "current_reservation", "receipt", "duplicate_event"])
def test_independent_absent_retirement_validator_rejects_forged_projection(tmp_path, corruption):
    preimage,bindings,_,_=_absent_retirement_fixture(tmp_path)
    graph=_apply_test_retirement(preimage,bindings)
    event=preimage["source_transition_evidence"]["absent_retirement_events"][0]
    if corruption=="credit": event["economic_restoration_credit_quantity_exact"]="5"
    elif corruption=="history": preimage["active_source_lifecycle_history"]=[]
    elif corruption=="lot_postimage": event["lot_postimages"][0]["qualifying_filled_quantity_exact"]="5"
    elif corruption=="current_reservation": preimage["active_recovery_sources"].append(copy.deepcopy(event["retirement"]["original_source"]))
    elif corruption=="receipt": event["retirement"]["cause"]="CANCELLED"
    elif corruption=="duplicate_event": preimage["source_transition_evidence"]["absent_retirement_events"].append(copy.deepcopy(event))
    assert buyback_verifier._validate_absent_source_retirements(graph)


@pytest.mark.parametrize("surface,row,blocked", [
    ("transactions", {"type":"BUY","intraday":True,"cancelled":False,"volume":42}, True),
    ("transactions", {"type":"BUY","intraday":True,"cancelled":False,"volume":9}, True),
    ("transactions", {"type":"TRADE","intraday":True,"cancelled":False}, True),
    ("transactions", {"side":"SELL","type":"BUY","cancelled":False}, True),
    ("orders", {"side":"BUY","status":"PARTIALLY_FILLED"}, True),
    ("orders", {"side":"BUY","status":"FILLED","cancelled":True}, True),
    ("orders", {"side":"BUY","status":"CANCELLED","cancelled":True,"filledVolume":1}, True),
    ("items", {"type":"BUY","cancelled":False}, True),
    ("transactions", {"type":"BUY","orderbook_id":"other","orderbook":{"id":"111"}}, True),
    ("transactions", {"type":"BUY","orderbook_id":"other"}, False),
    ("transactions", {"type":"SELL"}, False),
    ("transactions", {"type":"BUY","cancelled":True}, False),
    ("orders", {"side":"BUY","status":"ACTIVE","volume":42}, False),
    ("review_items", {"holding_volume":42}, False),
])
def test_absent_retirement_execution_ambiguity_classifiers(surface, row, blocked):
    from scripts import enrich_r17_economic_classification as builder
    record = {"id":"different-source-id","account_id":"100001","orderbook_id":"111",**row}
    payload = {surface:[record]}
    assert builder._five_role_has_ambiguous_buy_execution(payload,"111",recent_fill_surface=True) is blocked
    assert buyback_verifier._has_ambiguous_buy_execution(payload,"111",recent_fill_surface=True) is blocked


def test_absent_source_retirement_rejects_different_id_provisional_buy_in_both_paths(tmp_path):
    from scripts import enrich_r17_economic_classification as builder
    preimage, bindings, manifest, path = _absent_retirement_fixture(tmp_path)
    graph = _apply_test_retirement(copy.deepcopy(preimage), bindings)
    native = Path(manifest["retirements"][0]["native_bundle_binding"]["path"])
    payload = json.loads(native.read_text())
    call = next(x for x in payload["sources"] if x["tool"]=="avanza_transactions")
    surface = builder._five_role_native_result_surface(call["result"])
    surface.setdefault("transactions",[]).append({"id":"intra-day-09:00:00.000-123456789",
        "account_id":"100001","orderbook_id":"111","type":"BUY","intraday":True,
        "cancelled":False,"volume":42})
    surface["returned_count"] = len(surface["transactions"])
    surface["raw_payload"]["transactions"].append(copy.deepcopy(surface["transactions"][-1]))
    surface["fetched_count"] = len(surface["raw_payload"]["transactions"])
    native.write_text(json.dumps(payload))
    # Independent validator must detect execution ambiguity, even alongside hash diagnostics.
    assert any("BUY execution is ambiguous" in error for error in buyback_verifier._validate_absent_source_retirements(graph))
    manifest["retirements"][0]["native_bundle_binding"]["raw_sha256"] = hashlib.sha256(native.read_bytes()).hexdigest()
    path.write_text(json.dumps(manifest))
    bindings = builder._pin_five_role_source_bindings([{"role":x["role"],"path":x["path"]} for x in bindings])
    before = copy.deepcopy(preimage)
    with pytest.raises(ValueError,match="BUY execution is ambiguous"):
        builder._five_role_apply_absent_source_retirements(preimage,bindings,datetime.fromisoformat("2026-10-15T10:00:00+02:00"),set())
    assert preimage == before
