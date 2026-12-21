"""Synthetic account scenarios; inline dates, quantities and prices are test data.

Public ticker/orderbook values used by legacy contracts are not account holdings.
Explicit private-artifact integration cases retain their ignored-file dependencies.
"""

import hashlib
import json
import stat
from datetime import datetime, timezone
from copy import deepcopy

import pytest

from avanza_mcp.position_strategy_registry import (
    PositionStrategyRegistry,
    build_event_protection_screen,
    build_position_strategy_live_states,
    position_strategy_live_fingerprint,
)


def live_state(
    *,
    holding: float = 10,
    active_buy_volume: float = 3,
    active_sell_volume: float = 2,
    active_buy_count: int = 1,
    active_sell_count: int = 1,
    open_buy_volume: float = 0,
    open_sell_volume: float = 0,
    open_buy_count: int = 0,
    open_sell_count: int = 0,
) -> dict:
    return {
        "account_id": "acc-1",
        "orderbook_id": "ob-1",
        "stock": "Test Corp",
        "holding": holding,
        "active_buy_volume": active_buy_volume,
        "active_sell_volume": active_sell_volume,
        "active_buy_count": active_buy_count,
        "active_sell_count": active_sell_count,
        "open_buy_volume": open_buy_volume,
        "open_sell_volume": open_sell_volume,
        "open_buy_count": open_buy_count,
        "open_sell_count": open_sell_count,
    }


def no_stop_exception_evidence(
    protection_choice: str = "DELIBERATELY_UNPROTECTED_CORE",
) -> dict:
    return {
        "decision_at": "2026-01-02T00:00:00+00:00",
        "evidence_as_of": "2026-01-01T00:00:00+00:00",
        "next_review_at": "2099-01-01T00:00:00+00:00",
        "valid_until": "2099-12-31T00:00:00+00:00",
        "gap_risk_statement": (
            "The reviewed core remains exposed to downside without a broker SELL row."
        ),
        "evidence_source_ids": ["unit-test-position-review"],
        "protection_choice": protection_choice,
    }


def non_stop_eligible_evidence() -> dict:
    return {
        "evidence_as_of": "2026-01-01T00:00:00+00:00",
        "valid_until": "2099-12-31T00:00:00+00:00",
        "capability_statement": (
            "The dated broker capability review confirms that this instrument "
            "cannot receive a stop-loss row."
        ),
        "evidence_source_ids": ["unit-test-broker-capability-review"],
    }


def candidate(state: dict | None = None) -> dict:
    reviewed_state = state or live_state()
    has_active_sell = (
        reviewed_state.get("active_sell_volume", 0) > 0
        and reviewed_state.get("active_sell_count", 0) > 0
    )
    reviewed = {
        "live_state": reviewed_state,
        "instrument": "Test Corp",
        "ticker": "TEST",
        "venue": "NYSE",
        "strategy_class": "CORE_COMPOUNDER",
        "horizon": "12-36m",
        "thesis": "Reviewed durable thesis.",
        "gate": "No tight core SELL.",
        "audit_status": "VALID_CURRENT_PLAN",
        "recommendation": "Keep the reviewed holding and plan.",
        "priority": "A",
        "bucket": "CORE_RESTORATION",
        "stance": "KEEP",
        "next_gate": "Review after the next material event.",
        "protection_classification": (
            "CALIBRATED_STOP_PROFIT_LADDER"
            if has_active_sell
            else "CORE_HOLD_EXCEPTION"
        ),
        "protection_reason": (
            "The reviewed tactical SELL row is active and metadata-controlled."
            if has_active_sell
            else "The intact reviewed core deliberately has no mechanical SELL stop."
        ),
        "proposed_correction": None,
        "source_snapshot_at": "2026-07-31T01:28:25+02:00",
    }
    if has_active_sell:
        reviewed["protection_target_antal"] = reviewed_state[
            "active_sell_volume"
        ]
        reviewed["retained_core_antal"] = (
            reviewed_state["holding"] - reviewed_state["active_sell_volume"]
        )
    else:
        reviewed["no_stop_exception_evidence"] = no_stop_exception_evidence()
    return reviewed


def sale_transition_candidate(
    registry: PositionStrategyRegistry,
    prior: dict,
    current: dict,
    *,
    source_id: str = "durable-sale-1",
    source_antal: float | None = None,
    tenant: str = "primary",
) -> dict:
    sold = prior["holding"] - current["holding"] if source_antal is None else source_antal
    reviewed = candidate(current)
    reviewed.update(
        {
            "audit_status": "POST_FILL_REPAIR_REQUIRED",
            "gate": "Resolve the posted sale lot, retained floor and protection choice.",
            "recommendation": "No new SELL while the campaign review is incomplete.",
            "stance": "Recorded post-fill holding; protection review remains open.",
            "next_gate": "Next regular-session review with exact lot and issuer evidence.",
            "protection_classification": "REPAIR_REQUIRED",
            "protection_reason": "The prior tactical SELL is gone after a sale; the retained core needs an exact current decision.",
            "campaign_transition": {
                "transition_id": f"transition-{source_id}",
                "source_transaction_id": source_id,
                "source_transaction_at": "2026-10-16",
                "source_antal": sold,
                "pre_fingerprint": position_strategy_live_fingerprint(prior),
                "post_fingerprint": position_strategy_live_fingerprint(current),
                "stop_terminal_cause": "UNKNOWN",
                "evidence_source_ids": [f"native:{source_id}"],
            },
            "verified_sell_source": {
                "transaction_id": source_id,
                "tenant_session_id": tenant,
                "account_id": current["account_id"],
                "orderbook_id": current["orderbook_id"],
                "executed_at": "2026-10-16",
                "antal": sold,
                "durable": True,
                "chronology_complete": True,
                "intervening_source_ids": [source_id],
                "chronology_anchor": registry.lookup(
                    current["account_id"], current["orderbook_id"]
                )["updated_at"],
            },
        }
    )
    reviewed.pop("no_stop_exception_evidence", None)
    return reviewed


def test_v1_campaign_free_decisions_remain_read_only_and_active_sell_is_not_tracked(
    tmp_path,
):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    sell_state = live_state()
    hold_state = live_state(
        holding=8,
        active_buy_volume=0,
        active_buy_count=0,
        active_sell_volume=0,
        active_sell_count=0,
    )
    hold_state["orderbook_id"] = "ob-2"
    registry.register_many_existing(
        [candidate(sell_state), candidate(hold_state)],
        tenant_session_id="primary",
        source="unit_test",
    )
    for entry in registry._data["accounts"]["acc-1"]["positions"].values():
        for field in ("campaign", "campaign_status", "campaign_history"):
            entry.pop(field, None)
    registry._save_locked()
    before = path.read_bytes()

    audit = registry.reconcile_account(
        "acc-1",
        [
            {"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 10},
            {"account_id": "acc-1", "orderbook_id": "ob-2", "volume": 8},
        ],
        [
            {"account_id": "acc-1", "orderbook_id": "ob-1", "status": "ACTIVE", "side": "BUY", "volume": 3},
            {"account_id": "acc-1", "orderbook_id": "ob-1", "status": "ACTIVE", "side": "SELL", "volume": 2},
        ],
        [],
    )

    assert audit["strict_fingerprint_complete"] is True
    assert audit["protection_classification_complete"] is True
    assert audit["campaign_baseline_unset_count"] == 1
    assert audit["campaign_baseline_unset_orderbook_ids"] == ["ob-1"]
    assert audit["campaign_not_tracked_active_sell_count"] == 1
    assert audit["campaign_not_tracked_active_sell_orderbook_ids"] == ["ob-1"]
    assert audit["campaign_review_complete"] is False
    assert audit["governance_complete"] is False
    assert audit["complete"] is False
    rows = {row["orderbook_id"]: row for row in audit["positions"]}
    assert rows["ob-1"]["position_strategy"]["campaign_status"] == "NOT_TRACKED"
    assert rows["ob-2"]["position_strategy"]["campaign_status"] == "NOT_TRACKED"
    assert rows["ob-2"]["position_protection_status"] == "VALID"
    sell_only = registry.reconcile_account(
        "acc-1",
        [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 10}],
        [
            {"account_id": "acc-1", "orderbook_id": "ob-1", "status": "ACTIVE", "side": "BUY", "volume": 3},
            {"account_id": "acc-1", "orderbook_id": "ob-1", "status": "ACTIVE", "side": "SELL", "volume": 2},
        ],
        [],
        orderbook_ids=["ob-1"],
    )
    assert sell_only["protection_complete"] is True
    assert sell_only["campaign_review_complete"] is False
    assert sell_only["complete"] is False
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("account_id", "orderbook_id", "prior_holding", "sold", "core"),
    [
        ("100001", "9007", 20, 5, 15),
        ("200002", "9008", 17, 4, 13),
    ],
)
def test_post_fill_sale_transition_keeps_pre_sale_fingerprint_and_blocks_unproven_campaign(
    tmp_path, account_id, orderbook_id, prior_holding, sold, core,
):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    prior = live_state(
        holding=prior_holding,
        active_buy_volume=0,
        active_sell_volume=sold,
        active_buy_count=0,
        active_sell_count=1,
    )
    prior.update(account_id=account_id, orderbook_id=orderbook_id)
    tenant = "primary" if account_id == "100001" else "secondary"
    registry.register_many_existing(
        [candidate(prior)], tenant_session_id=tenant, source="unit_test"
    )
    before = registry.path.read_bytes()
    current = {**prior, "holding": core, "active_sell_volume": 0, "active_sell_count": 0}
    unsafe_rebaseline = candidate(current)
    unsafe_rebaseline.update(protection_classification="REPAIR_REQUIRED")
    unsafe_rebaseline.pop("no_stop_exception_evidence", None)
    with pytest.raises(ValueError, match="requires an explicit verified campaign_transition"):
        registry.preview_many_existing(
            [unsafe_rebaseline], tenant_session_id=tenant, source="unit_test"
        )
    update = sale_transition_candidate(
        registry, prior, current, source_id=f"posted-{account_id}-{orderbook_id}", tenant=tenant
    )
    preview = registry.preview_many_existing(
        [update], tenant_session_id=tenant, source="unit_test"
    )
    assert registry.path.read_bytes() == before
    assert preview[0]["campaign_status"] == "BASELINE_UNSET"
    assert preview[0]["campaign_history"][0]["prior_plan"]["retained_core_antal"] == core
    registry.register_many_existing(
        [update], tenant_session_id=tenant, source="unit_test"
    )
    restarted = PositionStrategyRegistry(registry.path)
    stored = restarted.lookup(account_id, orderbook_id)
    assert stored["holding"] == core
    assert stored["active_sell_volume"] == 0
    assert stored["protection_classification"] == "REPAIR_REQUIRED"
    assert stored["campaign"] is None
    assert stored["campaign_status"] == "BASELINE_UNSET"
    assert len(stored["campaign_history"]) == 1
    transition = stored["campaign_history"][0]
    assert transition["source_antal"] == sold
    assert transition["pre_fingerprint"]["holding"] == prior_holding
    assert transition["post_fingerprint"]["holding"] == core
    assert transition["prior_plan"]["active_sell_volume"] == sold
    assert transition["prior_plan"]["protection_target_antal"] == sold
    assert transition["prior_plan"]["retained_core_antal"] == core
    audited = restarted.reconcile_account(
        account_id,
        [{"account_id": account_id, "orderbook_id": orderbook_id, "stock": "Test Corp", "volume": core}],
        [], [],
    )
    assert audited["campaign_baseline_unset_count"] == 1
    assert audited["campaign_review_complete"] is False
    assert audited["protection_repair_required_count"] == 1
    assert audited["governance_complete"] is False
    assert audited["complete"] is False
    assert audited["positions"][0]["position_strategy_status"] == "RECORDED"
    reviewed_core = candidate(current)
    restarted.register_many_existing(
        [reviewed_core], tenant_session_id=tenant, source="unit_test"
    )
    still_open = restarted.reconcile_account(
        account_id,
        [{"account_id": account_id, "orderbook_id": orderbook_id, "stock": "Test Corp", "volume": core}],
        [], [],
    )
    assert still_open["positions"][0]["position_protection_status"] == "VALID"
    assert still_open["campaign_baseline_unset_count"] == 1
    assert still_open["governance_complete"] is False
    assert restarted.lookup(account_id, orderbook_id)["campaign_history"] == stored["campaign_history"]


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (lambda row: row["campaign_transition"].update(source_transaction_id="intra-day-17:16"), "durable transaction ID"),
        (lambda row: row["verified_sell_source"].update(durable=False), "verified SELL source durable mismatch"),
        (lambda row: row["verified_sell_source"].update(account_id="foreign"), "verified SELL source account_id mismatch"),
        (lambda row: row["verified_sell_source"].update(chronology_complete=False), "requires complete native transaction chronology"),
        (lambda row: row["verified_sell_source"].update(intervening_source_ids=["another-sale", "durable-sale-1"]), "sole intervening source"),
        (lambda row: row["verified_sell_source"].update(chronology_anchor="stale-plan"), "chronology anchor does not match"),
        (lambda row: row["campaign_transition"].update(source_antal=2), "verified SELL source antal mismatch"),
        (lambda row: row["campaign_transition"]["pre_fingerprint"].update(holding=99), "pre_fingerprint no longer matches"),
        (lambda row: row["campaign_transition"]["post_fingerprint"].update(holding=99), "post_fingerprint no longer matches"),
        (lambda row: row["campaign_transition"].update(stop_terminal_cause="FILLED"), "must remain UNKNOWN"),
        (lambda row: row.update(protection_classification="CORE_HOLD_EXCEPTION"), "must remain REPAIR_REQUIRED"),
    ],
)
def test_post_fill_transition_rejects_unverified_or_changed_source_without_write(
    tmp_path, mutation, error,
):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    prior = live_state(holding=24, active_buy_volume=0, active_sell_volume=6, active_buy_count=0, active_sell_count=1)
    current = {**prior, "holding": 18, "active_sell_volume": 0, "active_sell_count": 0}
    registry.register_many_existing([candidate(prior)], tenant_session_id="primary", source="unit_test")
    before = registry.path.read_bytes()
    update = sale_transition_candidate(registry, prior, current)
    mutation(update)
    with pytest.raises(ValueError, match=error):
        registry.preview_many_existing([update], tenant_session_id="primary", source="unit_test")
    assert registry.path.read_bytes() == before


def test_post_fill_transition_rejects_existing_plan_from_another_tenant(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    prior = live_state(holding=24, active_buy_volume=0, active_sell_volume=6, active_buy_count=0, active_sell_count=1)
    current = {**prior, "holding": 18, "active_sell_volume": 0, "active_sell_count": 0}
    registry.register_many_existing([candidate(prior)], tenant_session_id="primary", source="unit_test")
    before = registry.path.read_bytes()
    update = sale_transition_candidate(registry, prior, current, tenant="secondary")
    with pytest.raises(ValueError, match="existing plan tenant_session_id mismatch"):
        registry.preview_many_existing([update], tenant_session_id="secondary", source="unit_test")
    assert registry.path.read_bytes() == before


def test_post_fill_transition_preserves_approved_campaign_and_rejects_duplicate_source(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    prior = live_state(holding=24, active_buy_volume=0, active_sell_volume=6, active_buy_count=0, active_sell_count=1)
    current = {**prior, "holding": 18, "active_sell_volume": 0, "active_sell_count": 0}
    registry.register_many_existing([candidate(prior)], tenant_session_id="primary", source="unit_test")
    approved = {
        "campaign_id": "approved-campaign-1",
        "approved_baseline_antal": 24,
        "frozen_core_floor_antal": 18,
        "cumulative_sale_allowance_antal": 6,
        "sale_consumed_before_history_antal": 0,
        "approval_source_id": "approved-baseline-1",
        "approved_target_antal": 24,
    }
    registry._data["accounts"]["acc-1"]["positions"]["ob-1"]["campaign"] = approved
    registry._save_locked()
    update = sale_transition_candidate(registry, prior, current)
    entry = registry.register_many_existing([update], tenant_session_id="primary", source="unit_test")[0]
    assert entry["campaign"] == approved
    assert entry["campaign_status"] == "CURRENT"
    assert entry["campaign_history"][0]["prior_plan"]["campaign"] == approved
    before = registry.path.read_bytes()
    untracked_fill = candidate({**current, "holding": 19})
    untracked_fill.update(protection_classification="REPAIR_REQUIRED")
    untracked_fill.pop("no_stop_exception_evidence", None)
    with pytest.raises(ValueError, match="requires an explicit verified transition"):
        registry.preview_many_existing([untracked_fill], tenant_session_id="primary", source="unit_test")
    with pytest.raises(ValueError, match="already allocated"):
        registry.register_many_existing([update], tenant_session_id="primary", source="unit_test")
    assert registry.path.read_bytes() == before
    changed = candidate(current)
    changed.update(protection_classification="REPAIR_REQUIRED", campaign={**approved, "frozen_core_floor_antal": 10})
    changed.pop("no_stop_exception_evidence", None)
    with pytest.raises(ValueError, match="immutable campaign constants"):
        registry.preview_many_existing([changed], tenant_session_id="primary", source="unit_test")
    assert registry.path.read_bytes() == before
    pruned = registry.reconcile_account("acc-1", [], [], [], prune_stale=True)
    assert pruned["pruned_count"] == 0
    assert pruned["stale_plan_orderbook_ids"] == ["ob-1"]
    assert registry.lookup("acc-1", "ob-1") is not None


@pytest.mark.parametrize(
    ("baseline", "floor", "allowance", "error"),
    [
        (24, 19, 5, "cumulative sale allowance"),
        (25, 19, 6, "frozen core floor"),
    ],
)
def test_post_fill_transition_cannot_lower_approved_floor_or_reset_allowance(
    tmp_path, baseline, floor, allowance, error,
):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    prior = live_state(holding=24, active_buy_volume=0, active_sell_volume=6, active_buy_count=0, active_sell_count=1)
    current = {**prior, "holding": 18, "active_sell_volume": 0, "active_sell_count": 0}
    registry.register_many_existing([candidate(prior)], tenant_session_id="primary", source="unit_test")
    registry._data["accounts"]["acc-1"]["positions"]["ob-1"]["campaign"] = {
        "campaign_id": "approved-campaign-1",
        "approved_baseline_antal": baseline,
        "frozen_core_floor_antal": floor,
        "cumulative_sale_allowance_antal": allowance,
        "sale_consumed_before_history_antal": 0,
        "approval_source_id": "approved-baseline-1",
    }
    registry._save_locked()
    before = registry.path.read_bytes()
    with pytest.raises(ValueError, match=error):
        registry.preview_many_existing(
            [sale_transition_candidate(registry, prior, current)],
            tenant_session_id="primary", source="unit_test",
        )
    assert registry.path.read_bytes() == before


def test_event_protection_screen_flags_profitable_event_shock_without_authority():
    positions = [
        {
            "stock": "Synthetic Network Co",
            "orderbook_id": "9002",
            "volume": 20,
            "Day %": "-12%",
            "Profit %": "+8%",
        }
    ]
    strategy_positions = [
        {
            "account_id": "100001",
            "orderbook_id": "9002",
            "active_sell_volume": 0,
            "active_sell_count": 0,
            "position_strategy": {
                "audit_status": "EVENT_SHOCK_REVIEW_REQUIRED",
                "bucket": "EVENT_SHOCK_PROTECTION_REVIEW",
                "gate": "Review guidance and reclaim before hold or tactical slice.",
                "recommendation": "No automatic SELL.",
                "stance": "Review",
                "next_gate": "Post-event guidance and regular-session reclaim.",
            },
        }
    ]

    result = build_event_protection_screen(positions, strategy_positions)

    assert result["authority"] == "READ_ONLY_TRIAGE"
    assert result["broker_mutation"] is False
    assert result["trade_authority"] is False
    assert result["material_move_count"] == 1
    assert result["profitable_without_sell_count"] == 1
    assert result["rows"][0]["decision_required"] is True


def test_event_protection_screen_keeps_normal_core_out_of_triage():
    positions = [
        {
            "stock": "Core Corp",
            "orderbook_id": "1",
            "volume": 10,
            "Day %": "-1.2%",
            "Profit %": "+10%",
        }
    ]
    strategy_positions = [
        {
            "account_id": "100001",
            "orderbook_id": "1",
            "active_sell_volume": 0,
            "active_sell_count": 0,
            "position_strategy": {
                "audit_status": "VALID_CURRENT_PLAN",
                "bucket": "CORE_HOLD",
                "gate": "Review monthly fundamentals.",
                "recommendation": "Hold core.",
                "stance": "KEEP",
                "next_gate": "Monthly review.",
            },
        }
    ]

    result = build_event_protection_screen(positions, strategy_positions)

    assert result["rows"] == []


def test_event_protection_screen_surfaces_event_gated_core_material_move():
    positions = [
        {
            "stock": "Synthetic Storage Co",
            "orderbook_id": "9009",
            "volume": 8,
            "Day %": "-6%",
            "Profit %": "+9%",
        }
    ]
    strategy_positions = [
        {
            "account_id": "100001",
            "orderbook_id": "9009",
            "active_sell_volume": 0,
            "active_sell_count": 0,
            "position_strategy": {
                "audit_status": "VALID_CURRENT_PLAN",
                "bucket": "EVENT_GATED_CORE",
                "gate": "Review after the report and following regular-session price discovery.",
                "recommendation": "Hold the event-gated core; no automatic SELL.",
                "stance": "HOLD",
                "next_gate": "Post-report review.",
            },
        }
    ]

    result = build_event_protection_screen(positions, strategy_positions)

    assert result["material_move_count"] == 1
    assert result["profitable_without_sell_count"] == 1
    assert result["rows"][0]["event_sensitive"] is True
    assert result["rows"][0]["decision_required"] is True
    assert result["trade_authority"] is False


def test_position_registry_persists_and_detects_holding_and_order_drift(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    registry.register_many_existing(
        [candidate()],
        tenant_session_id="primary",
        source="unit_test",
    )

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    reloaded = PositionStrategyRegistry(path)
    recorded = reloaded.enrich(live_state())
    assert recorded["position_strategy_status"] == "RECORDED"
    assert recorded["position_strategy"]["strategy_class"] == "CORE_COMPOUNDER"

    drifted = reloaded.enrich(
        live_state(holding=11, active_buy_volume=2, active_buy_count=2)
    )
    assert drifted["position_strategy_status"] == "STALE_MISMATCH"
    assert drifted["position_strategy_mismatches"] == [
        "holding",
        "active_buy_volume",
        "active_buy_count",
    ]


def test_position_registry_requires_explicit_protection_metadata(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    reviewed = candidate()
    del reviewed["protection_classification"]

    with pytest.raises(ValueError, match="protection_classification is required"):
        registry.register_many_existing(
            [reviewed],
            tenant_session_id="primary",
            source="unit_test",
        )


@pytest.mark.parametrize(
    ("classification", "state", "message"),
    [
        (
            "CALIBRATED_STOP_PROFIT_LADDER",
            live_state(active_sell_volume=0, active_sell_count=0),
            "requires active SELL volume and count",
        ),
        (
            "CORE_HOLD_EXCEPTION",
            live_state(),
            "cannot coexist with an active SELL stop",
        ),
        (
            "MARKER_EXCEPTION",
            live_state(
                holding=2,
                active_sell_volume=0,
                active_sell_count=0,
            ),
            "requires live holding at or below one",
        ),
    ],
)
def test_position_registry_rejects_protection_contradictions(
    tmp_path,
    classification,
    state,
    message,
):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    reviewed = candidate(state)
    reviewed["protection_classification"] = classification
    if classification == "CALIBRATED_STOP_PROFIT_LADDER":
        reviewed.pop("no_stop_exception_evidence", None)
        reviewed["protection_target_antal"] = 2
        reviewed["retained_core_antal"] = 8
    elif classification in {"CORE_HOLD_EXCEPTION", "MARKER_EXCEPTION"}:
        reviewed.pop("protection_target_antal", None)
        reviewed.pop("retained_core_antal", None)
        if classification == "MARKER_EXCEPTION":
            reviewed.pop("no_stop_exception_evidence", None)

    with pytest.raises(ValueError, match=message):
        registry.register_many_existing(
            [reviewed],
            tenant_session_id="primary",
            source="unit_test",
        )


def test_repair_required_is_recorded_but_blocks_governance_completion(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    state = live_state(
        active_buy_volume=0,
        active_buy_count=0,
        active_sell_volume=0,
        active_sell_count=0,
    )
    reviewed = candidate(state)
    reviewed["protection_classification"] = "REPAIR_REQUIRED"
    reviewed["protection_reason"] = "The live relative BUY child lacks a fixed cap."
    reviewed.pop("no_stop_exception_evidence", None)
    registry.register_many_existing(
        [reviewed],
        tenant_session_id="primary",
        source="unit_test",
    )

    audit = registry.reconcile_account(
        "acc-1",
        [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 10}],
        [],
        [],
    )

    assert audit["strict_fingerprint_complete"] is True
    assert audit["protection_complete"] is False
    assert audit["governance_complete"] is False
    assert audit["complete"] is False
    assert audit["protection_repair_required_count"] == 1
    assert audit["protection_repair_required_orderbook_ids"] == ["ob-1"]


def test_material_no_stop_exception_is_valid_but_broker_unprotected(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    state = live_state(
        active_buy_volume=0,
        active_sell_volume=0,
        active_buy_count=0,
        active_sell_count=0,
    )
    registry.register_many_existing(
        [candidate(state)],
        tenant_session_id="primary",
        source="unit_test",
    )

    audit = registry.reconcile_account(
        "acc-1",
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "volume": 10,
            }
        ],
        [],
        [],
    )

    assert audit["protection_classification_complete"] is True
    assert audit["positions"][0]["position_protection_status"] == "VALID"
    assert audit["broker_sell_protected"] is False
    assert audit["broker_protection_review_required"] is True
    assert audit["protection_review_required"] is True
    assert audit["protection_complete"] is False
    assert audit["complete"] is False
    assert audit["governance_complete"] is False
    assert audit["zero_sell_material_position_count"] == 1
    assert audit["zero_sell_material_positions"] == [
        {
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "stock": "Test Corp",
            "held_antal": 10.0,
            "active_sell_row_count": 0,
            "active_sell_antal": 0.0,
            "protection_classification": "CORE_HOLD_EXCEPTION",
            "position_protection_status": "VALID",
            "no_stop_exception_evidence_status": "CURRENT",
            "no_stop_exception_evidence_complete": True,
            "no_stop_exception_evidence_issues": [],
            "no_stop_exception_decision_current": True,
            "no_stop_exception_protection_choice": (
                "DELIBERATELY_UNPROTECTED_CORE"
            ),
            "no_stop_exception_protection_action_required": False,
            "no_stop_exception_evidence": no_stop_exception_evidence(),
        }
    ]
    assert audit["no_stop_exception_evidence_incomplete_count"] == 0
    metrics = audit["broker_sell_protection"]
    assert metrics["assessment_status"] == "ASSESSED"
    assert metrics["coverage_status"] == "BROKER_SELL_PROTECTION_ABSENT"
    assert metrics["review_status"] == "PROTECTION_REVIEW_REQUIRED"
    assert metrics["eligible_position_count"] == 1
    assert metrics["covered_position_count"] == 0
    assert metrics["material_stop_eligible_position_count"] == 1
    assert metrics["positions_with_active_sell_count"] == 0
    assert metrics["active_sell_row_count"] == 0
    assert metrics["position_coverage_percent"] == 0.0
    assert metrics["zero_sell_material_positions"] == [
        {"orderbook_id": "ob-1", "holding_antal": 10.0}
    ]
    assert metrics["per_instrument"] == [
        {
            "orderbook_id": "ob-1",
            "holding_antal": 10.0,
            "active_sell_row_count": 0,
            "active_sell_antal": 0.0,
            "protected_antal": 0.0,
            "protection_target_antal": None,
            "retained_core_antal": None,
            "strategy_target_coverage_status": "NOT_APPLICABLE",
            "no_stop_exception_evidence_status": "CURRENT",
            "no_stop_exception_decision_current": True,
            "no_stop_exception_protection_choice": (
                "DELIBERATELY_UNPROTECTED_CORE"
            ),
            "no_stop_exception_protection_action_required": False,
            "no_stop_exception_evidence": no_stop_exception_evidence(),
            "active_sell_rows": [],
        }
    ]
    assert metrics["cross_instrument_antal_aggregated"] is False


def test_partial_two_sell_rows_preserve_exact_antal_without_cross_sum(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    state = live_state(active_sell_volume=5, active_sell_count=2)
    registry.register_many_existing(
        [candidate(state)],
        tenant_session_id="primary",
        source="unit_test",
    )

    audit = registry.reconcile_account(
        "acc-1",
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "volume": 10,
            }
        ],
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "status": "ACTIVE",
                "side": "BUY",
                "volume": 3,
            },
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "status": "ACTIVE",
                "side": "SELL",
                "stop_loss_id": "sl-two",
                "volume": 2,
            },
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "status": "ACTIVE",
                "side": "SELL",
                "stop_loss_id": "sl-three",
                "volume": 3,
            },
        ],
        [],
    )

    assert audit["protection_classification_complete"] is True
    assert audit["broker_sell_protected"] is True
    assert audit["broker_sell_presence_complete"] is True
    assert audit["broker_sell_protection_complete"] is False
    assert audit["protection_complete"] is True
    assert audit["complete"] is False
    assert audit["campaign_not_tracked_active_sell_count"] == 1
    assert audit["campaign_review_complete"] is False
    assert audit["zero_sell_material_positions"] == []
    metrics = audit["broker_sell_protection"]
    assert metrics["assessment_status"] == "ASSESSED"
    assert metrics["coverage_status"] == "BROKER_SELL_PROTECTION_PARTIAL"
    assert metrics["review_status"] == "CURRENT"
    assert metrics["eligible_position_count"] == 1
    assert metrics["covered_position_count"] == 1
    assert metrics["positions_with_active_sell_count"] == 1
    assert metrics["fully_protected_position_count"] == 0
    assert metrics["active_sell_position_count"] == 1
    assert metrics["active_sell_row_count"] == 2
    assert "active_sell_antal" not in metrics
    assert metrics["active_sell_positions"] == [
        {
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "stock": "Test Corp",
            "held_antal": 10.0,
                "active_sell_row_count": 2,
                "active_sell_antal": 5.0,
                "protection_target_antal": 5.0,
                "retained_core_antal": 5.0,
                    "campaign_status": "NOT_TRACKED",
                "strategy_target_coverage_status": "MATCHED",
                "active_sell_rows": [
                {"stop_loss_id": "sl-three", "antal": 3.0},
                {"stop_loss_id": "sl-two", "antal": 2.0},
            ],
        }
    ]
    assert metrics["position_coverage_percent"] == 100.0
    assert metrics["zero_sell_material_positions"] == []
    assert metrics["per_instrument"] == [
        {
            "orderbook_id": "ob-1",
            "holding_antal": 10.0,
            "active_sell_row_count": 2,
            "active_sell_antal": 5.0,
            "protected_antal": 5.0,
            "protection_target_antal": 5.0,
            "retained_core_antal": 5.0,
            "strategy_target_coverage_status": "MATCHED",
            "no_stop_exception_evidence_status": "NOT_APPLICABLE",
            "no_stop_exception_decision_current": False,
            "no_stop_exception_protection_choice": None,
            "no_stop_exception_protection_action_required": None,
            "no_stop_exception_evidence": None,
            "active_sell_rows": [
                {"stop_loss_id": "sl-three", "antal": 3.0},
                {"stop_loss_id": "sl-two", "antal": 2.0},
            ],
        }
    ]
    assert metrics["material_positions"] == [
        {
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "stock": "Test Corp",
            "status": "PARTIAL",
            "held_antal": 10.0,
            "active_sell_row_count": 2,
            "active_sell_antal": 5.0,
            "protected_antal": 5.0,
            "unprotected_antal": 5.0,
            "protection_target_antal": 5.0,
            "retained_core_antal": 5.0,
            "strategy_target_coverage_status": "MATCHED",
            "active_sell_rows": [
                {"stop_loss_id": "sl-three", "antal": 3.0},
                {"stop_loss_id": "sl-two", "antal": 2.0},
            ],
        }
    ]
    assert "active_sell_rows" not in audit["positions"][0][
        "recorded_live_state"
    ]


def test_canonical_broker_statuses_cover_full_and_not_applicable(tmp_path):
    full_registry = PositionStrategyRegistry(tmp_path / "full.json")
    full_state = live_state(
        active_buy_volume=0,
        active_sell_volume=10,
        active_buy_count=0,
        active_sell_count=1,
    )
    full_registry.register_many_existing(
        [candidate(full_state)],
        tenant_session_id="primary",
        source="unit_test",
    )
    full_audit = full_registry.reconcile_account(
        "acc-1",
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "volume": 10,
            }
        ],
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "status": "ACTIVE",
                "side": "SELL",
                "volume": 10,
            }
        ],
        [],
    )

    assert full_audit["broker_sell_protection_complete"] is True
    assert full_audit["broker_sell_protection"]["coverage_status"] == (
        "BROKER_SELL_PROTECTION_PRESENT"
    )

    marker_registry = PositionStrategyRegistry(tmp_path / "marker.json")
    marker_state = live_state(
        holding=1,
        active_buy_volume=0,
        active_sell_volume=0,
        active_buy_count=0,
        active_sell_count=0,
    )
    marker = candidate(marker_state)
    marker["protection_classification"] = "MARKER_EXCEPTION"
    marker["protection_reason"] = "One-unit marker is outside material scope."
    marker.pop("no_stop_exception_evidence", None)
    marker_registry.register_many_existing(
        [marker],
        tenant_session_id="primary",
        source="unit_test",
    )
    marker_audit = marker_registry.reconcile_account(
        "acc-1",
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "volume": 1,
            }
        ],
        [],
        [],
    )

    marker_metrics = marker_audit["broker_sell_protection"]
    assert marker_metrics["coverage_status"] == "NOT_APPLICABLE"
    assert marker_metrics["review_status"] == "CURRENT"
    assert marker_metrics["eligible_position_count"] == 0
    assert marker_metrics["per_instrument"] == []


def test_h1_and_non_stop_rows_are_excluded_but_named_hgt1_is_not(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")

    marker_state = {
        **live_state(
            holding=1,
            active_buy_volume=0,
            active_sell_volume=0,
            active_buy_count=0,
            active_sell_count=0,
        ),
        "orderbook_id": "ob-marker",
        "stock": "Marker Corp",
    }
    marker = candidate(marker_state)
    marker["protection_classification"] = "MARKER_EXCEPTION"
    marker["protection_reason"] = "One-unit marker is outside material scope."
    marker.pop("no_stop_exception_evidence", None)

    fund_state = {
        **marker_state,
        "orderbook_id": "ob-fund",
        "stock": "Fund Corp",
        "holding": 100,
    }
    fund = candidate(fund_state)
    fund["protection_classification"] = "NON_STOP_ELIGIBLE"
    fund["protection_reason"] = "Broker does not support stock stops here."
    fund.pop("no_stop_exception_evidence", None)
    fund["non_stop_eligible_evidence"] = non_stop_eligible_evidence()

    named_state = {
        **marker_state,
        "orderbook_id": "ob-named",
        "stock": "Named Corp",
        "holding": 36,
    }
    named = candidate(named_state)
    named["protection_classification"] = "NAMED_EXCEPTION"
    named["protection_reason"] = "Named review does not create broker protection."

    registry.register_many_existing(
        [marker, fund, named],
        tenant_session_id="primary",
        source="unit_test",
    )
    audit = registry.reconcile_account(
        "acc-1",
        [
            {
                "account_id": "acc-1",
                "orderbook_id": state["orderbook_id"],
                "stock": state["stock"],
                "volume": state["holding"],
            }
            for state in (marker_state, fund_state, named_state)
        ],
        [],
        [],
    )

    by_id = {row["orderbook_id"]: row for row in audit["positions"]}
    assert by_id["ob-marker"]["broker_sell_protection"]["status"] == "EXCLUDED"
    assert by_id["ob-fund"]["broker_sell_protection"]["status"] == "EXCLUDED"
    assert by_id["ob-named"]["position_protection_status"] == "VALID"
    assert by_id["ob-named"]["broker_sell_protection"]["status"] == "MISSING"
    assert audit["broker_sell_protection"][
        "material_stop_eligible_position_count"
    ] == 1
    assert audit["zero_sell_material_position_count"] == 1
    assert audit["zero_sell_material_positions"][0]["orderbook_id"] == "ob-named"
    assert audit["broker_sell_protected"] is False


def test_no_stop_free_text_cannot_satisfy_typed_evidence_without_schema(
    tmp_path,
):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    state = live_state(
        holding=4,
        active_buy_volume=0,
        active_sell_volume=0,
        active_buy_count=0,
        active_sell_count=0,
    )
    reviewed = candidate(state)
    registry.register_many_existing(
        [reviewed],
        tenant_session_id="primary",
        source="unit_test",
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["accounts"]["acc-1"]["positions"]["ob-1"].pop(
        "no_stop_exception_evidence"
    )
    path.write_text(json.dumps(payload), encoding="utf-8")
    registry = PositionStrategyRegistry(path)

    audit = registry.reconcile_account(
        "acc-1",
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "volume": 4,
            }
        ],
        [],
        [],
    )

    assert audit["positions"][0]["position_protection_status"] == "MISSING"
    assert audit["protection_classification_complete"] is False
    assert audit["no_stop_exception_evidence_incomplete_count"] == 1
    assert audit["no_stop_exception_evidence_incomplete_orderbook_ids"] == [
        "ob-1"
    ]
    assert audit["zero_sell_material_positions"][0][
        "no_stop_exception_evidence_status"
    ] == "MISSING"
    assert audit["zero_sell_material_positions"][0][
        "no_stop_exception_evidence_issues"
    ] == [
        "decision_at",
        "evidence_as_of",
        "next_review_at",
        "valid_until",
        "gap_risk_statement",
        "evidence_source_ids",
        "protection_choice",
    ]


def test_intentional_holding_drift_is_acknowledged_but_remains_incomplete(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    reviewed = candidate(
        live_state(
            holding=10,
            active_buy_volume=0,
            active_sell_volume=0,
            active_buy_count=0,
            active_sell_count=0,
        )
    )
    reviewed["audit_exception"] = {
        "kind": "USER_CONTROLLED_ALLOCATION",
        "reason": "User controls this allocation outside stock stop logic.",
        "owner": "user",
        "review_due": "MONTHLY_OR_ON_USER_INSTRUCTION",
        "allowed_mismatches": ["holding"],
    }
    registry.register_many_existing(
        [reviewed],
        tenant_session_id="primary",
        source="unit_test",
    )

    enriched = registry.enrich(
        live_state(
            holding=11,
            active_buy_volume=0,
            active_sell_volume=0,
            active_buy_count=0,
            active_sell_count=0,
        )
    )
    assert enriched["position_strategy_status"] == "STALE_MISMATCH"
    assert enriched["position_strategy_exception_status"] == "ACKNOWLEDGED_INTENTIONAL_DRIFT"

    audit = registry.reconcile_account(
        "acc-1",
        [{"account_id": "acc-1", "orderbook_id": "ob-1", "stock": "Test Corp", "volume": 11}],
        [],
        [],
    )
    assert audit["complete"] is False
    assert audit["holding_drift_count"] == 1
    assert audit["acknowledged_mismatch_count"] == 1
    assert audit["unresolved_mismatch_count"] == 0
    assert audit["acknowledged_mismatch_orderbook_ids"] == ["ob-1"]
    assert audit["protection_classification_complete"] is True
    assert audit["protection_classification_governance_complete"] is True
    assert audit["protection_complete"] is False
    assert audit["broker_sell_protected"] is False
    assert audit["governance_complete"] is False


def test_exception_preserving_semantic_update_keeps_reviewed_fingerprint(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    reviewed_state = live_state(
        holding=9,
        active_buy_volume=7,
        active_sell_volume=0,
        active_buy_count=1,
        active_sell_count=0,
    )
    audit_exception = {
        "kind": "POST_MANUAL_EXIT_DRIFT",
        "reason": "User manually sold eight shares.",
        "owner": "user",
        "review_due": "SESSION_3_AND_SESSION_5_LIFECYCLE_REVIEW",
        "allowed_mismatches": ["holding"],
        "rebaseline_authorized": False,
    }
    reviewed = candidate(reviewed_state)
    reviewed["audit_exception"] = audit_exception
    registry.register_many_existing(
        [reviewed],
        tenant_session_id="secondary",
        source="unit_test",
    )

    live_after_exit = live_state(
        holding=1,
        active_buy_volume=7,
        active_sell_volume=0,
        active_buy_count=1,
        active_sell_count=0,
    )
    update = candidate(live_after_exit)
    update.update(
        {
            "audit_status": "POST_MANUAL_EXIT_EXTENDED_RESIDUAL_ONLY",
            "bucket": "POST_EVENT_LOCKED_DEEP_RESIDUAL",
            "stance": "Retain the one-share marker and locked deep residual.",
            "next_gate": "Review only after a regular-session reversal.",
            "protection_classification": "MARKER_EXCEPTION",
            "protection_reason": (
                "The live post-exit exposure is one marker share without a SELL stop."
            ),
            "audit_exception": audit_exception,
            "preserve_audit_exception_fingerprint": True,
        }
    )
    update.pop("no_stop_exception_evidence", None)

    before_preview = path.read_bytes()
    preview = registry.preview_many_existing(
        [update],
        tenant_session_id="secondary",
        source="unit_test",
    )
    assert path.read_bytes() == before_preview
    assert preview[0]["holding"] == 9
    assert preview[0]["audit_status"] == "POST_MANUAL_EXIT_EXTENDED_RESIDUAL_ONLY"
    assert preview[0]["audit_exception"] == audit_exception

    registry.register_many_existing(
        [update],
        tenant_session_id="secondary",
        source="unit_test",
    )
    enriched = registry.enrich(live_after_exit)
    assert enriched["position_strategy_status"] == "STALE_MISMATCH"
    assert enriched["position_strategy_mismatches"] == ["holding"]
    assert (
        enriched["position_strategy_exception_status"]
        == "ACKNOWLEDGED_INTENTIONAL_DRIFT"
    )
    assert enriched["recorded_live_state"]["holding"] == 9
    assert (
        enriched["position_strategy"]["audit_status"]
        == "POST_MANUAL_EXIT_EXTENDED_RESIDUAL_ONLY"
    )
    assert (
        enriched["position_strategy"]["protection_classification"]
        == "MARKER_EXCEPTION"
    )
    assert enriched["position_protection_status"] == "VALID"
    assert enriched["position_strategy"]["audit_exception"] == audit_exception

    reloaded = PositionStrategyRegistry(path)
    persisted = reloaded.enrich(live_after_exit)
    assert persisted["recorded_live_state"]["holding"] == 9
    assert (
        persisted["position_strategy"]["audit_status"]
        == "POST_MANUAL_EXIT_EXTENDED_RESIDUAL_ONLY"
    )


def test_exception_preserving_update_refuses_missing_or_changed_exception(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    registry.register_many_existing(
        [candidate(live_state(holding=9))],
        tenant_session_id="secondary",
        source="unit_test",
    )
    update = candidate(live_state(holding=1))
    update["preserve_audit_exception_fingerprint"] = True
    with pytest.raises(ValueError, match="holding-only audit_exception"):
        registry.preview_many_existing(
            [update],
            tenant_session_id="secondary",
            source="unit_test",
        )

    path = tmp_path / "reviewed-position-strategies.json"
    reviewed_registry = PositionStrategyRegistry(path)
    reviewed = candidate(live_state(holding=9))
    reviewed["audit_exception"] = {
        "kind": "POST_MANUAL_EXIT_DRIFT",
        "reason": "Original reviewed reason.",
        "owner": "user",
        "review_due": "NEXT_LIFECYCLE_REVIEW",
        "allowed_mismatches": ["holding"],
    }
    reviewed_registry.register_many_existing(
        [reviewed],
        tenant_session_id="secondary",
        source="unit_test",
    )
    changed = candidate(live_state(holding=1))
    changed["audit_exception"] = {
        **reviewed["audit_exception"],
        "reason": "Changed reason is not allowed.",
    }
    changed["preserve_audit_exception_fingerprint"] = True
    with pytest.raises(ValueError, match="cannot change"):
        reviewed_registry.preview_many_existing(
            [changed],
            tenant_session_id="secondary",
            source="unit_test",
        )


def test_exception_preserving_update_refuses_non_holding_drift(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    reviewed = candidate(
        live_state(
            holding=9,
            active_buy_volume=7,
            active_buy_count=1,
        )
    )
    reviewed["audit_exception"] = {
        "kind": "POST_MANUAL_EXIT_DRIFT",
        "reason": "User controls the holding change.",
        "owner": "user",
        "review_due": "NEXT_LIFECYCLE_REVIEW",
        "allowed_mismatches": ["holding"],
    }
    registry.register_many_existing(
        [reviewed],
        tenant_session_id="secondary",
        source="unit_test",
    )

    update = candidate(
        live_state(
            holding=1,
            active_buy_volume=8,
            active_buy_count=1,
        )
    )
    update["preserve_audit_exception_fingerprint"] = True
    with pytest.raises(ValueError, match="holding-only live drift"):
        registry.preview_many_existing(
            [update],
            tenant_session_id="secondary",
            source="unit_test",
        )

    unchanged = candidate(
        live_state(
            holding=9,
            active_buy_volume=7,
            active_buy_count=1,
        )
    )
    unchanged["preserve_audit_exception_fingerprint"] = True
    with pytest.raises(ValueError, match="found: none"):
        registry.preview_many_existing(
            [unchanged],
            tenant_session_id="secondary",
            source="unit_test",
        )


def test_holding_exception_never_acknowledges_order_drift(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    reviewed = candidate(
        live_state(
            active_buy_volume=0,
            active_sell_volume=0,
            active_buy_count=0,
            active_sell_count=0,
        )
    )
    reviewed["audit_exception"] = {
        "kind": "POST_MANUAL_EXIT_DRIFT",
        "reason": "The user-controlled exit may leave holding-only drift.",
        "owner": "user",
        "review_due": "NEXT_LIFECYCLE_REVIEW",
        "allowed_mismatches": ["holding"],
        "rebaseline_authorized": True,
    }
    registry.register_many_existing(
        [reviewed],
        tenant_session_id="secondary",
        source="unit_test",
    )

    enriched = registry.enrich(
        live_state(
            holding=11,
            active_buy_volume=1,
            active_buy_count=1,
            active_sell_volume=0,
            active_sell_count=0,
        )
    )
    assert enriched["position_strategy_exception_status"] is None
    assert enriched["position_strategy"]["audit_exception"]["rebaseline_authorized"] is False

    audit = registry.reconcile_account(
        "acc-1",
        [{"account_id": "acc-1", "orderbook_id": "ob-1", "stock": "Test Corp", "volume": 11}],
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "status": "ACTIVE",
                "side": "BUY",
                "volume": 1,
            }
        ],
        [],
    )
    assert audit["complete"] is False
    assert audit["acknowledged_mismatch_count"] == 0
    assert audit["unresolved_mismatch_count"] == 1
    assert audit["unresolved_mismatch_orderbook_ids"] == ["ob-1"]


def test_live_state_union_catches_orders_without_a_position():
    states = build_position_strategy_live_states(
        "acc-1",
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-held",
                "stock": "Held",
                "volume": 5,
            }
        ],
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-recovery",
                "stock": "Recovery",
                "status": "ACTIVE",
                "side": "BUY",
                "volume": 2,
            }
        ],
        [
            {
                "account_id": "acc-1",
                "order_book_id": "ob-open",
                "stock": "Open",
                "status": "OPEN",
                "side": "SELL",
                "Volume": 3,
            }
        ],
    )

    by_id = {row["orderbook_id"]: row for row in states}
    assert by_id["ob-held"]["holding"] == 5
    assert by_id["ob-recovery"]["holding"] == 0
    assert by_id["ob-recovery"]["active_buy_volume"] == 2
    assert by_id["ob-open"]["open_sell_volume"] == 3


def test_position_registry_batch_is_atomic(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    bad = candidate({**live_state(), "orderbook_id": "ob-2"})
    bad["priority"] = "Z"
    with pytest.raises(ValueError, match="priority"):
        registry.register_many_existing(
            [candidate(), bad],
            tenant_session_id="primary",
            source="unit_test",
        )

    assert registry.health()["entry_count"] == 0
    assert not path.exists()


def test_reconcile_is_fail_closed_and_prunes_only_explicit_stale_plan(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    stale = candidate({**live_state(), "orderbook_id": "ob-stale"})
    registry.register_many_existing(
        [candidate(), stale],
        tenant_session_id="primary",
        source="unit_test",
    )
    positions = [
        {
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "stock": "Test Corp",
            "volume": 10,
        }
    ]
    stoplosses = [
        {
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "stock": "Test Corp",
            "status": "ACTIVE",
            "side": "BUY",
            "volume": 3,
        },
        {
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "stock": "Test Corp",
            "status": "ACTIVE",
            "side": "SELL",
            "volume": 2,
        },
    ]

    before = registry.reconcile_account("acc-1", positions, stoplosses, [])
    assert before["complete"] is False
    assert before["stale_plan_orderbook_ids"] == ["ob-stale"]

    after = registry.reconcile_account(
        "acc-1",
        positions,
        stoplosses,
        [],
        prune_stale=True,
    )
    assert after["strict_fingerprint_complete"] is True
    assert after["complete"] is False
    assert after["campaign_not_tracked_active_sell_orderbook_ids"] == ["ob-1"]
    assert after["pruned_orderbook_ids"] == ["ob-stale"]
    assert registry.lookup("acc-1", "ob-stale") is None
    assert after["registry"]["entry_count"] == 1


def test_corrupt_position_registry_remains_read_only(tmp_path):
    path = tmp_path / "position-strategies.json"
    path.write_text("{not-json", encoding="utf-8")
    registry = PositionStrategyRegistry(path)

    assert registry.health()["available"] is False
    audit = registry.reconcile_account(
        "acc-1",
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "stock": "Test Corp",
                "volume": 10,
            }
        ],
        [],
        [],
    )
    assert audit["complete"] is False
    assert audit["registry_unavailable_count"] == 1
    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        registry.register_many_existing(
            [candidate()],
            tenant_session_id="primary",
            source="unit_test",
        )
    assert path.read_text(encoding="utf-8") == "{not-json"


def test_position_registry_json_is_versioned_and_account_scoped(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    registry.register_many_existing(
        [candidate()],
        tenant_session_id="primary",
        source="unit_test",
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert set(payload["accounts"]) == {"acc-1"}
    assert set(payload["accounts"]["acc-1"]["positions"]) == {"ob-1"}


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda evidence: evidence.update(
                {"protection_choice": "UNREVIEWED_CHOICE"}
            ),
            "protection_choice must be",
        ),
        (
            lambda evidence: evidence.update(
                {"evidence_as_of": "2026-01-03T00:00:00+00:00"}
            ),
            "evidence_as_of must be at or before decision_at",
        ),
        (
            lambda evidence: evidence.update(
                {
                    "decision_at": "2099-01-02T00:00:00+00:00",
                    "evidence_as_of": "2099-01-01T00:00:00+00:00",
                    "next_review_at": "2099-02-01T00:00:00+00:00",
                }
            ),
            "must not be future-dated",
        ),
        (
            lambda evidence: evidence.update(
                {
                    "next_review_at": "2026-01-03T00:00:00+00:00",
                    "valid_until": "2099-12-31T00:00:00+00:00",
                }
            ),
            "next_review_at has elapsed",
        ),
        (
            lambda evidence: evidence.update(
                {"unexpected_field": "not allowed"}
            ),
            "unexpected field: unexpected_field",
        ),
        (
            lambda evidence: evidence.update(
                {"decision_at": "2026-01-02T00:00:00"}
            ),
            "timezone-aware ISO timestamp",
        ),
        (
            lambda evidence: evidence.update({"decision_at": 20260102}),
            "timezone-aware ISO timestamp",
        ),
        (
            lambda evidence: evidence.update({"gap_risk_statement": 123}),
            "gap_risk_statement must be nonblank",
        ),
        (
            lambda evidence: evidence.update({"evidence_source_ids": [123]}),
            "evidence_source_ids must be a nonempty unique string array",
        ),
    ],
)
def test_no_stop_evidence_rejects_invalid_or_noncurrent_payloads(
    tmp_path,
    mutate,
    message,
):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    state = live_state(
        active_buy_volume=0,
        active_sell_volume=0,
        active_buy_count=0,
        active_sell_count=0,
    )
    reviewed = candidate(state)
    mutate(reviewed["no_stop_exception_evidence"])

    with pytest.raises(ValueError, match=message):
        registry.register_many_existing(
            [reviewed],
            tenant_session_id="primary",
            source="unit_test",
        )


@pytest.mark.parametrize(
    "protection_choice",
    ["TACTICAL_PROFIT_SLICE", "WIDER_CALIBRATED_CORE_ROW"],
)
def test_protective_no_stop_choice_requires_broker_action_and_stays_incomplete(
    tmp_path,
    protection_choice,
):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    state = live_state(
        active_buy_volume=0,
        active_sell_volume=0,
        active_buy_count=0,
        active_sell_count=0,
    )
    reviewed = candidate(state)
    reviewed["no_stop_exception_evidence"] = no_stop_exception_evidence(
        protection_choice
    )
    registry.register_many_existing(
        [reviewed],
        tenant_session_id="primary",
        source="unit_test",
    )

    audit = registry.reconcile_account(
        "acc-1",
        [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 10}],
        [],
        [],
    )

    assert audit["positions"][0]["position_protection_status"] == (
        "REPAIR_REQUIRED"
    )
    assert audit["zero_sell_material_positions"][0][
        "no_stop_exception_evidence_status"
    ] == "CURRENT"
    assert audit["zero_sell_material_positions"][0][
        "no_stop_exception_protection_action_required"
    ] is True
    assert audit["broker_sell_protection"]["covered_position_count"] == 0
    assert audit["protection_complete"] is False
    assert audit["governance_review_eligible"] is False


def test_calibrated_target_round_trip_and_live_under_overcoverage(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    state = live_state(
        active_buy_volume=0,
        active_buy_count=0,
        active_sell_volume=5,
        active_sell_count=1,
    )
    reviewed = candidate(state)

    preview = registry.preview_many_existing(
        [reviewed],
        tenant_session_id="primary",
        source="unit_test",
    )
    assert not path.exists()
    assert preview[0]["protection_target_antal"] == 5
    assert preview[0]["retained_core_antal"] == 5

    registry.register_many_existing(
        [reviewed],
        tenant_session_id="primary",
        source="unit_test",
    )
    restarted = PositionStrategyRegistry(path)
    persisted = restarted.enrich(state)["position_strategy"]
    assert persisted["protection_target_antal"] == 5
    assert persisted["retained_core_antal"] == 5

    def audit_at(active_antal: int) -> dict:
        return restarted.reconcile_account(
            "acc-1",
            [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 10}],
            [
                {
                    "account_id": "acc-1",
                    "orderbook_id": "ob-1",
                    "status": "ACTIVE",
                    "side": "SELL",
                    "stop_loss_id": f"sell-{active_antal}",
                    "volume": active_antal,
                }
            ],
            [],
        )

    under = audit_at(3)
    assert under["strategy_target_coverage_mismatch_orderbook_ids"] == [
        "ob-1"
    ]
    assert under["broker_sell_protection"]["per_instrument"][0][
        "strategy_target_coverage_status"
    ] == "UNDERCOVERED"
    assert under["broker_sell_protection"]["review_status"] == (
        "PROTECTION_REVIEW_REQUIRED"
    )
    assert under["complete"] is False

    over = audit_at(7)
    assert over["broker_sell_protection"]["per_instrument"][0][
        "strategy_target_coverage_status"
    ] == "OVERCOVERED"
    assert over["complete"] is False


def test_expired_non_stop_evidence_no_longer_excludes_position(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    state = live_state(
        holding=100,
        active_buy_volume=0,
        active_sell_volume=0,
        active_buy_count=0,
        active_sell_count=0,
    )
    reviewed = candidate(state)
    reviewed.pop("no_stop_exception_evidence")
    reviewed["protection_classification"] = "NON_STOP_ELIGIBLE"
    reviewed["protection_reason"] = "Stops are unsupported for this instrument."
    reviewed["non_stop_eligible_evidence"] = non_stop_eligible_evidence()
    registry.register_many_existing(
        [reviewed],
        tenant_session_id="primary",
        source="unit_test",
    )

    payload = json.loads(path.read_text(encoding="utf-8"))
    evidence = payload["accounts"]["acc-1"]["positions"]["ob-1"][
        "non_stop_eligible_evidence"
    ]
    evidence["valid_until"] = "2026-01-02T00:00:00+00:00"
    path.write_text(json.dumps(payload), encoding="utf-8")

    audit = PositionStrategyRegistry(path).reconcile_account(
        "acc-1",
        [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 100}],
        [],
        [],
    )
    row = audit["positions"][0]
    assert row["position_protection_status"] == "INVALID"
    assert row["broker_sell_protection"]["non_stop_eligible_verified"] is False
    assert row["broker_sell_protection"]["status"] == "MISSING"
    assert audit["zero_sell_material_position_count"] == 1
    assert audit["broker_sell_protected"] is False
    assert audit["complete"] is False


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (
            "evidence_as_of",
            20260101,
            "evidence_as_of must be a timezone-aware ISO timestamp",
        ),
        ("capability_statement", 123, "capability_statement must be nonblank"),
        (
            "evidence_source_ids",
            [123],
            "evidence_source_ids must be a nonempty unique string array",
        ),
    ],
)
def test_non_stop_capability_evidence_rejects_non_string_values(
    tmp_path,
    field,
    value,
    message,
):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    state = live_state(
        holding=100,
        active_buy_volume=0,
        active_sell_volume=0,
        active_buy_count=0,
        active_sell_count=0,
    )
    reviewed = candidate(state)
    reviewed.pop("no_stop_exception_evidence")
    reviewed["protection_classification"] = "NON_STOP_ELIGIBLE"
    reviewed["protection_reason"] = "Stops are unsupported for this instrument."
    reviewed["non_stop_eligible_evidence"] = non_stop_eligible_evidence()
    reviewed["non_stop_eligible_evidence"][field] = value

    with pytest.raises(ValueError, match=message):
        registry.register_many_existing(
            [reviewed],
            tenant_session_id="primary",
            source="unit_test",
        )


def test_legacy_named_exception_with_token_sell_cannot_fabricate_completion(
    tmp_path,
):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    state = live_state(
        holding=100,
        active_buy_volume=0,
        active_sell_volume=1,
        active_buy_count=0,
        active_sell_count=1,
    )
    registry.register_many_existing(
        [candidate(state)],
        tenant_session_id="primary",
        source="unit_test",
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    entry = payload["accounts"]["acc-1"]["positions"]["ob-1"]
    entry["protection_classification"] = "NAMED_EXCEPTION"
    entry["protection_reason"] = "Legacy named exception with token SELL row."
    entry.pop("protection_target_antal")
    entry.pop("retained_core_antal")
    path.write_text(json.dumps(payload), encoding="utf-8")

    audit = PositionStrategyRegistry(path).reconcile_account(
        "acc-1",
        [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 100}],
        [
            {
                "account_id": "acc-1",
                "orderbook_id": "ob-1",
                "status": "ACTIVE",
                "side": "SELL",
                "stop_loss_id": "token-sell",
                "volume": 1,
            }
        ],
        [],
    )

    assert audit["positions"][0]["position_protection_status"] == (
        "CONTRADICTION"
    )
    assert audit["broker_sell_protection"]["per_instrument"][0][
        "strategy_target_coverage_status"
    ] == "MISSING"
    assert audit["strategy_target_coverage_mismatch_count"] == 1
    assert audit["protection_complete"] is False
    assert audit["governance_review_eligible"] is False
    assert audit["complete"] is False


def test_position_registry_preserves_unavailable_non_equity_identity_fields(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    non_equity = candidate()
    non_equity["ticker"] = None
    non_equity["venue"] = None

    registry.register_many_existing(
        [non_equity],
        tenant_session_id="primary",
        source="unit_test",
    )

    recorded = registry.enrich(live_state())
    assert recorded["position_strategy_status"] == "RECORDED"
    assert recorded["position_strategy"]["ticker"] is None
    assert recorded["position_strategy"]["venue"] is None


def scoped_live_rows(orderbook_id="ob-1"):
    positions = [
        {"account_id": "acc-1", "orderbook_id": orderbook_id, "stock": "Test Corp", "volume": 10}
    ]
    stops = [
        {"account_id": "acc-1", "orderbook_id": orderbook_id, "status": "ACTIVE", "side": "BUY", "volume": 3},
        {"account_id": "acc-1", "orderbook_id": orderbook_id, "status": "ACTIVE", "side": "SELL", "stop_loss_id": "sell-1", "volume": 2},
    ]
    return positions, stops, []


def test_scoped_position_audit_excludes_unrelated_live_and_closed_plans(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    registry.register_many_existing(
        [
            candidate(),
            candidate({**live_state(), "orderbook_id": "ob-other"}),
            candidate({**live_state(), "orderbook_id": "ob-closed"}),
        ],
        tenant_session_id="tenant-test",
        source="unit_test",
    )
    positions, stops, orders = scoped_live_rows()
    positions.append({"account_id": "acc-1", "orderbook_id": "ob-other", "volume": 11})
    positions.append({"account_id": "foreign-account", "orderbook_id": "ob-1", "volume": 999})
    before = path.read_bytes()
    full = registry.reconcile_account("acc-1", positions, stops, orders)
    scoped = registry.reconcile_account("acc-1", positions, stops, orders, orderbook_ids=["ob-1"])

    assert full["complete"] is False
    assert full["stale_plan_orderbook_ids"] == ["ob-closed"]
    assert scoped["complete"] is False
    assert scoped["scoped_complete"] is False
    assert scoped["strict_fingerprint_complete"] is True
    assert scoped["campaign_not_tracked_active_sell_orderbook_ids"] == ["ob-1"]
    assert scoped["account_complete"] is None
    assert scoped["account_governance_complete"] is None
    assert scoped["governance_review_eligible"] is False
    assert scoped["scoped_governance_complete"] is False
    assert scoped["planned_count"] == scoped["row_count"] == 1
    assert scoped["stale_plan_orderbook_ids"] == []
    assert [row["orderbook_id"] for row in scoped["positions"]] == ["ob-1"]
    assert scoped["positions"][0] == full["positions"][0]
    assert path.read_bytes() == before
    assert registry.reconcile_account("acc-1", positions, stops, orders, orderbook_ids=None) == full

    closed = registry.reconcile_account("acc-1", positions, stops, orders, orderbook_ids=["ob-closed"])
    assert closed["complete"] is False
    assert closed["stale_plan_orderbook_ids"] == ["ob-closed"]
    assert closed["not_found_orderbook_ids"] == []
    assert closed["planned_count"] == 1
    assert registry.lookup("acc-1", "ob-other") is not None
    assert registry.lookup("acc-1", "ob-closed") is not None
    assert path.read_bytes() == before


def test_scoped_position_audit_unknown_is_explicit_and_account_isolated(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    foreign = candidate({**live_state(), "account_id": "foreign-account"})
    registry.register_many_existing([foreign], tenant_session_id="foreign", source="unit_test")
    before = path.read_bytes()
    audit = registry.reconcile_account(
        "acc-1",
        [{"account_id": "foreign-account", "orderbook_id": "ob-1", "volume": 10}],
        [], [], orderbook_ids=["ob-1"],
    )
    assert audit["complete"] is False
    assert audit["review_required"] is True
    assert audit["not_found_count"] == 1
    assert audit["not_found_orderbook_ids"] == ["ob-1"]
    assert audit["row_count"] == audit["planned_count"] == 0
    assert audit["governance_review_eligible"] is False
    assert path.read_bytes() == before


@pytest.mark.parametrize("scope", [None, ["ob-1"]])
def test_position_registry_unavailable_empty_audit_never_passes(tmp_path, scope):
    path = tmp_path / "position-strategies.json"
    path.write_text("{not-json", encoding="utf-8")
    registry = PositionStrategyRegistry(path)
    before = path.read_bytes()
    audit = registry.reconcile_account("acc-1", [], [], [], orderbook_ids=scope)
    assert audit["row_count"] == 0
    assert audit["registry"]["available"] is False
    for field in (
        "complete", "strict_fingerprint_complete", "protection_complete",
        "protection_classification_complete", "governance_complete", "governance_review_eligible",
        "broker_sell_presence_complete", "broker_sell_protection_complete", "strategy_target_coverage_complete",
    ):
        assert audit[field] is False
    assert audit["broker_sell_protection"]["assessment_status"] == "REGISTRY_UNAVAILABLE"
    assert audit["not_found_orderbook_ids"] == []
    assert path.read_bytes() == before


@pytest.mark.parametrize("scope", [[], [""], ["   "], "ob-1", {"ob-1": True}, [None], [1]])
def test_scoped_position_audit_rejects_empty_or_malformed_scope(tmp_path, scope):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    with pytest.raises(ValueError, match="orderbook_ids"):
        registry.reconcile_account("acc-1", [], [], [], orderbook_ids=scope)


def test_scoped_position_audit_rejects_pruning_without_changing_bytes(tmp_path):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    registry.register_many_existing([candidate()], tenant_session_id="test", source="unit_test")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="cannot prune"):
        registry.reconcile_account("acc-1", [], [], [], orderbook_ids=["ob-1"], prune_stale=True)
    assert path.read_bytes() == before


def test_scoped_position_audit_keeps_stop_and_regular_order_only_exposure(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    audit = registry.reconcile_account(
        "acc-1", [],
        [
            {"account_id": "acc-1", "orderbook_id": "buy-only", "status": "ACTIVE", "side": "BUY", "volume": 2},
            {"account_id": "acc-1", "orderbook_id": "sell-only", "status": "ACTIVE", "side": "SELL", "stop_loss_id": "sl-orphan", "volume": 3},
            {"account_id": "acc-1", "orderbook_id": "unselected", "status": "ACTIVE", "side": "BUY", "volume": 9},
        ],
        [
            {"account_id": "acc-1", "order_book_id": "order-only", "status": "OPEN", "side": "BUY", "Volume": 4},
            {"account_id": "acc-1", "order_book_id": "terminal", "status": "CANCELLED", "side": "BUY", "Volume": 5},
        ],
        orderbook_ids=(value for value in ["buy-only", "sell-only", "order-only", "terminal"]),
    )
    rows = {row["orderbook_id"]: row for row in audit["positions"]}
    assert set(rows) == {"buy-only", "sell-only", "order-only"}
    assert all(row["holding"] == 0 for row in rows.values())
    assert rows["buy-only"]["active_buy_volume"] == 2
    assert rows["buy-only"]["active_buy_count"] == 1
    assert rows["sell-only"]["active_sell_volume"] == 3
    assert rows["sell-only"]["active_sell_rows"] == [{"stop_loss_id": "sl-orphan", "antal": 3}]
    assert rows["order-only"]["open_buy_volume"] == 4
    assert rows["order-only"]["open_buy_count"] == 1
    assert audit["not_found_orderbook_ids"] == ["terminal"]
    assert audit["complete"] is False


@pytest.mark.parametrize("drift", ["holding", "buy_stop", "sell_under", "sell_over", "regular_order"])
def test_scoped_position_audit_preserves_selected_gate_findings(tmp_path, drift):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    registry.register_many_existing([candidate()], tenant_session_id="test", source="unit_test")
    positions, stops, orders = scoped_live_rows()
    if drift == "holding":
        positions[0]["volume"] = 11
    elif drift == "buy_stop":
        stops[0]["volume"] = 4
    elif drift == "sell_under":
        stops[1]["volume"] = 1
    elif drift == "sell_over":
        stops[1]["volume"] = 3
    else:
        orders.append({"account_id": "acc-1", "orderbook_id": "ob-1", "side": "BUY", "status": "OPEN", "volume": 1})
    before = path.read_bytes()
    full = registry.reconcile_account("acc-1", positions, stops, orders)
    scoped = registry.reconcile_account("acc-1", positions, stops, orders, orderbook_ids=["ob-1"])
    assert scoped["positions"] == full["positions"]
    assert scoped["complete"] == full["complete"] is False
    assert scoped["strict_fingerprint_complete"] is False
    assert scoped["unresolved_mismatch_count"] == 1
    if drift in {"sell_under", "sell_over"}:
        assert scoped["strategy_target_coverage_mismatch_count"] == 1
        assert scoped["broker_sell_protection"]["per_instrument"][0]["strategy_target_coverage_status"] == (
            "UNDERCOVERED" if drift == "sell_under" else "OVERCOVERED"
        )
    assert path.read_bytes() == before


@pytest.mark.parametrize("evidence_kind", ["no_stop", "non_stop"])
def test_scoped_position_audit_keeps_expired_evidence_fail_closed(tmp_path, evidence_kind):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    state = live_state(active_buy_volume=0, active_buy_count=0, active_sell_volume=0, active_sell_count=0)
    reviewed = candidate(state)
    field = "no_stop_exception_evidence"
    if evidence_kind == "non_stop":
        reviewed.pop(field)
        field = "non_stop_eligible_evidence"
        reviewed["protection_classification"] = "NON_STOP_ELIGIBLE"
        reviewed[field] = non_stop_eligible_evidence()
    registry.register_many_existing([reviewed], tenant_session_id="test", source="unit_test")
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["accounts"]["acc-1"]["positions"]["ob-1"][field]["valid_until"] = "2026-01-02T00:00:00+00:00"
    path.write_text(json.dumps(payload), encoding="utf-8")
    registry = PositionStrategyRegistry(path)
    before = path.read_bytes()
    positions = [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 10}]
    full = registry.reconcile_account("acc-1", positions, [], [])
    scoped = registry.reconcile_account("acc-1", positions, [], [], orderbook_ids=["ob-1"])
    assert scoped["positions"] == full["positions"]
    assert scoped["complete"] == full["complete"] is False
    assert scoped["protection_invalid_count"] == 1
    assert path.read_bytes() == before


def test_core_position_strategy_summary_forwards_instrument_scope(tmp_path):
    from avanza_mcp.core.position_strategy import CorePositionStrategyMixin

    core = CorePositionStrategyMixin()
    core.position_strategy_registry = PositionStrategyRegistry(tmp_path / "position-strategies.json")
    positions, stops, orders = scoped_live_rows()
    audit = core.position_strategy_summary("acc-1", positions, stops, orders, orderbook_ids=["ob-1"])
    assert audit["audit_scope"] == "INSTRUMENT"
    assert audit["requested_orderbook_ids"] == ["ob-1"]


@pytest.mark.parametrize("account", [None, {}, {"positions": []}, {"positions": {"ob-1": "invalid"}}])
def test_malformed_position_registry_structure_never_passes_empty_audit(tmp_path, account):
    path = tmp_path / "position-strategies.json"
    path.write_text(json.dumps({"version": 1, "accounts": {"acc-1": account}}), encoding="utf-8")
    before = path.read_bytes()
    registry = PositionStrategyRegistry(path)
    for scope in (None, ["ob-1"]):
        audit = registry.reconcile_account("acc-1", [], [], [], orderbook_ids=scope)
        assert audit["registry"]["available"] is False
        assert audit["complete"] is False
        assert audit["governance_review_eligible"] is False
    assert path.read_bytes() == before


@pytest.mark.parametrize("extra_exposure", [False, True])
def test_scoped_position_audit_keeps_holding_only_exception_limits(tmp_path, extra_exposure):
    path = tmp_path / "position-strategies.json"
    registry = PositionStrategyRegistry(path)
    state = live_state(active_buy_volume=0, active_buy_count=0, active_sell_volume=0, active_sell_count=0)
    reviewed = candidate(state)
    reviewed["audit_exception"] = {
        "kind": "USER_CONTROLLED_ALLOCATION",
        "reason": "The user controls this allocation outside mechanical stop logic.",
        "owner": "user",
        "review_due": "MONTHLY_OR_ON_USER_INSTRUCTION",
        "allowed_mismatches": ["holding"],
    }
    registry.register_many_existing([reviewed], tenant_session_id="test", source="unit_test")
    positions = [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 11}]
    orders = (
        [{"account_id": "acc-1", "orderbook_id": "ob-1", "side": "BUY", "status": "OPEN", "volume": 1}]
        if extra_exposure else []
    )
    before = path.read_bytes()
    full = registry.reconcile_account("acc-1", positions, [], orders)
    scoped = registry.reconcile_account("acc-1", positions, [], orders, orderbook_ids=["ob-1"])
    assert scoped["positions"] == full["positions"]
    assert scoped["complete"] == full["complete"] is False
    assert scoped["acknowledged_mismatch_count"] == (0 if extra_exposure else 1)
    assert scoped["unresolved_mismatch_count"] == (1 if extra_exposure else 0)
    assert scoped["positions"][0]["position_strategy"]["audit_exception"]["rebaseline_authorized"] is False
    assert path.read_bytes() == before


_REVIEW = {"tenant_session_id": "primary", "source": "synthetic-review"}
_SCOPE = {"tenant_session_id": "primary", "account_id": "acc-1", "orderbook_id": "ob-1"}


def pending_candidate(state):
    reviewed = candidate(state)
    for field in ("protection_target_antal", "retained_core_antal", "no_stop_exception_evidence"):
        reviewed.pop(field, None)
    return {
        **reviewed,
        "protection_classification": "REPAIR_REQUIRED",
        "pending_protection": {
            "target_sell_antal": 4,
            "retained_core_antal": 6,
            "decision_at": "2020-05-01T10:00:00+00:00",
            "next_review_at": "2099-05-01T10:00:00+00:00",
            "evidence_source_ids": ["review:synthetic-gap"],
        },
    }


@pytest.mark.parametrize("active", [0, 2])
def test_pending_gap_never_counts_as_broker_coverage_or_trade_authority(tmp_path, active):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    state = live_state(active_sell_volume=active, active_sell_count=int(active > 0))
    reviewed = pending_candidate(state)
    registry.register_many_existing([reviewed], **_REVIEW)
    positions, stops, orders = scoped_live_rows()
    if not active:
        stops.pop()
    restarted = PositionStrategyRegistry(registry.path)
    for scope in (None, ["ob-1"]):
        audit = restarted.reconcile_account("acc-1", positions, stops, orders, orderbook_ids=scope)
        row = audit["positions"][0]
        assert row["position_strategy"]["pending_protection"] == reviewed["pending_protection"]
        assert row["position_strategy_status"] == "RECORDED"
        assert row["position_protection_status"] == "REPAIR_REQUIRED"
        metrics = audit["broker_sell_protection"]["per_instrument"][0]
        assert metrics["pending_sell_gap_antal"] == 4 - active
        assert metrics["protected_antal"] == active
        assert metrics["protection_target_antal"] == 4 and metrics["retained_core_antal"] == 6
        assert metrics["strategy_target_coverage_status"] == "UNDERCOVERED"
        assert metrics["trade_authority"] is False
        assert audit["strategy_target_coverage_mismatch_orderbook_ids"] == ["ob-1"]
        assert not audit["complete"] and not audit["governance_complete"]
    new_stops = [s for s in stops if s["side"] == "BUY"]
    new_stops.append({"account_id": "acc-1", "orderbook_id": "ob-1", "status": "ACTIVE", "side": "SELL", "volume": 4})
    moved = restarted.reconcile_account("acc-1", positions, new_stops, orders)
    assert moved["mismatched_orderbook_ids"] == ["ob-1"]
    assert moved["positions"][0]["position_strategy"]["protection_classification"] == "REPAIR_REQUIRED"
    assert moved["positions"][0]["broker_sell_protection"]["strategy_target_coverage_complete"] is False
    assert not moved["complete"]


@pytest.mark.parametrize(("field", "value"), [
    ("target_sell_antal", 2), ("retained_core_antal", 7), ("target_sell_antal", True),
    ("evidence_source_ids", ["same", "same"]), ("decision_at", "2020-05-01T10:00:00"),
    ("next_review_at", "2021-05-01T10:00:00+00:00"), ("unknown_authority", True),
])
def test_invalid_pending_decision_preserves_preimage(tmp_path, field, value):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    registry.register_many_existing([candidate()], **_REVIEW)
    before = registry.path.read_bytes()
    reviewed = pending_candidate(live_state())
    reviewed["pending_protection"][field] = value
    with pytest.raises(ValueError, match="pending_protection"):
        registry.register_many_existing([reviewed], **_REVIEW)
    assert registry.path.read_bytes() == before


def test_pending_target_cannot_overcommit_or_acknowledge_exposure_drift(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    state = live_state(open_sell_count=1, open_sell_volume=2)
    reviewed = pending_candidate(state)
    registry.register_many_existing([reviewed], **_REVIEW)
    before = registry.path.read_bytes()
    for new_state, message in (
        ({**state, "open_sell_volume": 3}, "active and open SELL"),
        ({**state, "active_buy_volume": 4}, "current reviewed live fingerprint"),
        ({**state, "active_sell_volume": 5}, "active SELL below target"),
    ):
        with pytest.raises(ValueError, match=message):
            registry.register_many_existing([pending_candidate(new_state)], **_REVIEW)
    with pytest.raises(ValueError, match="tenant scope"):
        registry.register_many_existing([reviewed], tenant_session_id="other", source="review")
    assert registry.path.read_bytes() == before


def test_expired_pending_review_remains_a_repair_not_a_new_decision(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    registry.register_many_existing([pending_candidate(live_state())], **_REVIEW)
    payload = json.loads(registry.path.read_bytes())
    payload["accounts"]["acc-1"]["positions"]["ob-1"]["pending_protection"]["next_review_at"] = "2021-01-01T00:00:00Z"
    registry.path.write_text(json.dumps(payload), encoding="utf-8")
    audit = registry.reconcile_account("acc-1", *scoped_live_rows())
    row = audit["positions"][0]
    assert row["position_protection_status"] == "REPAIR_REQUIRED"
    assert row["broker_sell_protection"]["pending_protection_review_status"] == "EXPIRED"
    assert row["broker_sell_protection"]["pending_sell_gap_antal"] == 2
    assert not audit["complete"]


def test_pending_respects_remaining_campaign_allowance_and_floor(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    registry.register_many_existing([candidate()], **_REVIEW)
    payload = json.loads(registry.path.read_bytes())
    entry = payload["accounts"]["acc-1"]["positions"]["ob-1"]
    entry["campaign"] = {
        "campaign_id": "reviewed-sales", "approval_source_id": "approval-a",
        "approved_baseline_antal": 11, "frozen_core_floor_antal": 6,
        "sale_consumed_before_history_antal": 1, "cumulative_sale_allowance_antal": 4,
    }
    registry.path.write_text(json.dumps(payload), encoding="utf-8")
    before = registry.path.read_bytes()
    with pytest.raises(ValueError, match="campaign sale allowance"):
        registry.register_many_existing([pending_candidate(live_state())], **_REVIEW)
    assert registry.path.read_bytes() == before
    reviewed = pending_candidate(live_state())
    reviewed["pending_protection"].update(target_sell_antal=3, retained_core_antal=7)
    assert registry.register_many_existing([reviewed], **_REVIEW)[0]["campaign"] == entry["campaign"]


@pytest.fixture
def closure_case(tmp_path, monkeypatch):
    # Keep the fixture chronology independent of the test runner's local date.
    monkeypatch.setattr("avanza_mcp.position_strategy_registry._utc_timestamp", lambda: "2020-06-02T12:00:00Z")
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    prior = live_state(holding=12)
    state = {**prior, "holding": 10, "active_sell_volume": 0, "active_sell_count": 0}
    other = {**prior, "orderbook_id": "another-book"}
    registry.register_many_existing([candidate(prior), candidate(other)], **_REVIEW)
    reviewed = sale_transition_candidate(registry, prior, state, source_id="earlier-sale")
    reviewed["campaign_transition"]["source_transaction_at"] = "2020-06-01"
    reviewed["verified_sell_source"]["executed_at"] = "2020-06-01"
    reviewed["pending_protection"] = pending_candidate(state)["pending_protection"]
    registry.register_many_existing([reviewed], **_REVIEW)
    closure = position_strategy_live_fingerprint({"account_id": "acc-1", "orderbook_id": "ob-1"})
    closure.update(fund_order_count=0, failed_order_count=0, unresolved_order_count=0)
    ids = ["final-a", "final-b"]
    sources = [{
        **_SCOPE, "transaction_id": key, "antal": amount, "side": "SELL", "durable": True,
        "chronology_complete": True, "intervening_source_ids": ids,
        "chronology_anchor": "2020-06-02T12:00:00Z", "executed_at": "2020-06-03",
        "native_source": "AVANZA_TRANSACTIONS_DETAILS", "native_row_sha256": digit * 64,
        "source_price": 25, "source_amount": 25 * amount, "source_price_currency": "USD",
    } for key, amount, digit in zip(ids, [6, 4], ["a", "b"], strict=True)]
    return registry, {**_SCOPE, "closure_state": closure, "verified_sell_sources": sources}


def test_archive_reentry_requires_new_plan_and_preserves_distinct_closures(closure_case):
    registry, args = closure_case
    other = registry.lookup("acc-1", "another-book")
    prior = registry.lookup("acc-1", "ob-1")
    assert prior["campaign_history"][0]["prior_plan"]["holding"] == 12
    before = registry.path.read_bytes()
    stale_client = PositionStrategyRegistry(registry.path)
    preview = registry.archive_closed_position(**args)
    assert registry.path.read_bytes() == before
    assert preview["prior_plan"] == prior and not preview["archived"]
    token = preview["fingerprint"]
    with pytest.raises(ValueError, match="fingerprint"):
        registry.archive_closed_position(**args, confirm=True)
    first = registry.archive_closed_position(**args, confirm=True, expected_fingerprint=token)
    assert first["prior_plan"] == prior and first["archived"] and not first["trade_authority"]
    assert stale_client.lookup("acc-1", "ob-1") is None
    assert stale_client.lookup_archive_history(**_SCOPE) == [first]
    assert stale_client.lookup_archive_history(**{**_SCOPE, "tenant_session_id": "other"}) == []
    assert stale_client.lookup("acc-1", "another-book") == other
    reentry = stale_client.reconcile_account("acc-1", *scoped_live_rows(), orderbook_ids=["ob-1"])
    assert reentry["missing_orderbook_ids"] == ["ob-1"] and not reentry["scoped_complete"]
    with pytest.raises(ValueError, match="prior plan"):
        registry.archive_closed_position(**args, confirm=True, expected_fingerprint=token)

    stale_client.register_many_existing([candidate()], **_REVIEW)
    assert stale_client.lookup("acc-1", "ob-1")["campaign_history"] == []
    with pytest.raises(ValueError, match="already allocated"):
        registry.archive_closed_position(**args)
    current = {**live_state(), "holding": 8, "active_sell_volume": 0, "active_sell_count": 0}
    replay = sale_transition_candidate(registry, live_state(), current, source_id="earlier-sale")
    with pytest.raises(ValueError, match="already allocated"):
        registry.register_many_existing([replay], **_REVIEW)
    second_args = deepcopy(args)
    ids = ["new-sale-a", "new-sale-b"]
    for row, key, digit in zip(second_args["verified_sell_sources"], ids, ["c", "d"], strict=True):
        row.update(transaction_id=key, intervening_source_ids=ids, native_row_sha256=digit * 64)
    second_preview = registry.archive_closed_position(**second_args)
    assert second_preview["prior_history_fingerprint"] and second_preview["fingerprint"] != token
    with pytest.raises(ValueError, match="fingerprint"):
        registry.archive_closed_position(**second_args, confirm=True, expected_fingerprint=token)
    second = registry.archive_closed_position(**second_args, confirm=True, expected_fingerprint=second_preview["fingerprint"])
    restarted = PositionStrategyRegistry(registry.path)
    assert restarted.lookup_archive_history(**_SCOPE) == [first, second]
    assert restarted.lookup("acc-1", "another-book") == other


def test_archive_changed_native_evidence_or_preimage_invalidates_preview(closure_case):
    registry, args = closure_case
    preview = registry.archive_closed_position(**args)
    before = registry.path.read_bytes()
    changed = deepcopy(args)
    changed["verified_sell_sources"][0]["source_amount_currency"] = "EUR"
    with pytest.raises(ValueError, match="fingerprint"):
        registry.archive_closed_position(**changed, expected_fingerprint=preview["fingerprint"], confirm=True)
    assert registry.path.read_bytes() == before

    second = PositionStrategyRegistry(registry.path)
    state = live_state(active_sell_volume=0, active_sell_count=0)
    edited = pending_candidate(state)
    edited["thesis"] = "New synthetic thesis with the same live exposure and timestamp."
    second.register_many_existing([edited], **_REVIEW)
    before = registry.path.read_bytes()
    with pytest.raises(ValueError, match="fingerprint"):
        registry.archive_closed_position(**args, confirm=True, expected_fingerprint=preview["fingerprint"])
    assert registry.lookup("acc-1", "ob-1")["thesis"] == edited["thesis"]
    assert registry.path.read_bytes() == before


@pytest.mark.parametrize(("section", "field", "value"), [
    ("scope", "tenant_session_id", "other"), ("scope", "orderbook_id", ""),
    ("closure", "account_id", "other"), ("closure", "holding", 1), ("closure", "active_buy_count", 1),
    ("closure", "active_sell_volume", 1), ("closure", "open_sell_count", 1), ("closure", "open_buy_count", 1),
    ("closure", "fund_order_count", 1), ("closure", "failed_order_count", 1), ("closure", "unresolved_order_count", None),
    ("source", "durable", False), ("source", "side", "BUY"), ("source", "antal", 5),
    ("source", "account_id", "other"), ("source", "transaction_id", "intra-day-1"),
    ("source", "chronology_complete", False), ("source", "intervening_source_ids", ["third"]),
    ("source", "chronology_anchor", "other"), ("source", "executed_at", "2020-06-02"),
    ("source", "native_row_sha256", None), ("source", "source_amount", 0),
])
def test_archive_rejects_ambiguous_closure_without_removing_plan(closure_case, section, field, value):
    registry, args = closure_case
    before = registry.path.read_bytes()
    changed = deepcopy(args)
    target = {"scope": changed, "closure": changed["closure_state"], "source": changed["verified_sell_sources"][0]}[section]
    if value is None:
        target.pop(field)
    else:
        target[field] = value
    with pytest.raises(ValueError):
        registry.archive_closed_position(**changed)
    assert registry.path.read_bytes() == before
    assert registry.lookup_archive_history(**_SCOPE) == []


def test_archive_date_only_sale_cannot_follow_review_on_same_stockholm_day(closure_case, monkeypatch):
    registry, args = closure_case
    anchor = "2020-06-02T23:30:00Z"  # Already June 3 in Stockholm.
    monkeypatch.setattr("avanza_mcp.position_strategy_registry._utc_timestamp", lambda: anchor)
    state = live_state(active_sell_volume=0, active_sell_count=0)
    registry.register_many_existing([pending_candidate(state)], **_REVIEW)
    for source in args["verified_sell_sources"]:
        source.update(chronology_anchor=anchor, executed_at="2020-06-03")
    before = registry.path.read_bytes()
    with pytest.raises(ValueError, match="unambiguously follow"):
        registry.archive_closed_position(**args)
    assert registry.path.read_bytes() == before


def test_archive_failed_replace_preserves_active_plan_history_and_other_books(closure_case, monkeypatch):
    registry, args = closure_case
    before = registry.path.read_bytes()
    prior = registry.lookup("acc-1", "ob-1")
    other = registry.lookup("acc-1", "another-book")
    token = registry.archive_closed_position(**args)["fingerprint"]

    def fail_replace(*_):
        raise OSError("synthetic write failure")

    monkeypatch.setattr("avanza_mcp.position_strategy_registry.os.replace", fail_replace)
    with pytest.raises(OSError, match="synthetic"):
        registry.archive_closed_position(**args, confirm=True, expected_fingerprint=token)
    assert registry.path.read_bytes() == before
    assert registry.lookup("acc-1", "ob-1") == prior
    assert registry.lookup("acc-1", "another-book") == other
    assert registry.lookup_archive_history(**_SCOPE) == []


def _proof_digest(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@pytest.fixture
def mixed_case(tmp_path, monkeypatch):
    registry = PositionStrategyRegistry(tmp_path / "synthetic-plans.json")
    anchor = "2021-06-01T10:00:00+00:00"
    monkeypatch.setattr("avanza_mcp.position_strategy_registry._utc_timestamp", lambda: anchor)
    pre = live_state(holding=12, active_buy_count=0, active_buy_volume=0, active_sell_count=0, active_sell_volume=0)
    original = candidate(pre)
    original["source_snapshot_at"] = anchor
    prior = registry.register_many_existing([original], tenant_session_id="primary", source="MCP_REVIEWED_CLEAN_SHEET")[0]
    decision = "2021-06-05T15:00:00+00:00"
    monkeypatch.setattr("avanza_mcp.position_strategy_registry._utc_timestamp", lambda: decision)
    post = {**pre, "holding": 10, "active_sell_volume": 2, "active_sell_count": 1,
            "active_sell_rows": [{"stop_loss_id": "sell-now", "antal": 2}]}
    reviewed = pending_candidate(post)
    reviewed["pending_protection"]["decision_at"] = decision
    reviewed["source_snapshot_at"] = decision
    fills = [{
        **_SCOPE, "transaction_id": key, "side": side, "antal": abs(signed), "signed_antal": signed,
        "executed_at": "2021-06-02", "durable": True, "source_price": 17,
        "source_amount": 17 * abs(signed), "signed_amount": -17 * signed,
        "native_row_sha256": digit * 64, "native_source": "AVANZA_TRANSACTIONS_DETAILS",
    } for key, side, signed, digit in (("buy-id", "BUY", 2, "a"), ("sell-id", "SELL", -4, "b"))]

    def stop(active):
        key = "sell-now" if active else "absent-sell"
        until = "2099-12-01" if active else "2021-06-04"
        common = {**_SCOPE, "stop_loss_id": key, "side": "SELL", "valid_until": until,
                  "recorded_at": "2021-06-03T10:00:00Z"}
        record = {**common, "volume": 2, "trigger_type": "LESS_OR_EQUAL", "trigger_value": 15,
                  "trigger_value_type": "MONETARY", "order_price": 14, "order_price_type": "MONETARY",
                  "strategy_intent": "TACTICAL_PROFIT_SLICE", "strategy_reason": "Synthetic review.",
                  "source": "MCP_REVIEWED_BACKFILL", "updated_at": common["recorded_at"]}
        return {
            **common, "antal": 2, "reviewed_stop_record": record,
            "native_source": "AVANZA_ACTIVE_STOP_AND_REGISTRY" if active else "BROKER_REVIEWED_STOP_REGISTRY",
            "native_row_sha256": "c" * 64 if active else _proof_digest(record),
            **({} if active else {"terminal_cause": "UNKNOWN", "observation": "ABSENT_AFTER_RECORDED_VALIDITY"}),
        }

    proof = {
        **_SCOPE, "chronology_anchor": anchor, "prior_plan_sha256": _proof_digest(prior),
        "chronology_complete": True, "stop_evidence_complete": True, "current_orders_verified": True,
        "intermediate_stop_lifecycle": "UNKNOWN", "pre_fingerprint": position_strategy_live_fingerprint(pre),
        "post_fingerprint": position_strategy_live_fingerprint(post), "fills": fills,
        "current_stops": [stop(True)], "absent_stops": [stop(False)], "current_orders": [],
        "failed_order_count": 0, "unresolved_order_count": 0, "fund_order_count": 0,
    }
    return registry, {**_SCOPE, "candidate": reviewed, "verified_proof": proof}


@pytest.mark.parametrize("with_observation", [True, False])
def test_mixed_inventory_review_retains_history_without_inferring_stop_lifecycle(mixed_case, with_observation):
    registry, args = mixed_case
    proof, candidate_row = args["verified_proof"], args["candidate"]
    if not with_observation:
        proof["absent_stops"] = []
    prior = registry.lookup("acc-1", "ob-1")
    before = registry.path.read_bytes()
    preview = registry.reconcile_mixed_position(**args)
    assert not preview["recorded"] and registry.path.read_bytes() == before
    assert preview["prior_plan"] == prior and preview["pending_sell_gap_antal"] == 2
    assert proof["intermediate_stop_lifecycle"] == "UNKNOWN"
    change = registry.reconcile_mixed_position(**args, expected_fingerprint=preview["fingerprint"], confirm=True)
    assert change["recorded"] and not change["trade_authority"]
    restarted = PositionStrategyRegistry(registry.path)
    stored = restarted.lookup("acc-1", "ob-1")
    history = stored["mixed_reconciliation_history"]
    assert history[0]["prior_plan"] == prior
    assert history[0]["verified_proof"] == proof
    assert history[0]["reviewed_plan"]["pending_protection"] == candidate_row["pending_protection"]
    assert history[0]["fingerprint"] == preview["fingerprint"]
    assert stored["campaign_history"] == [] and stored["campaign"] is None
    assert stored["recorded_at"] == prior["recorded_at"]
    positions = [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 10}]
    stops = [{"account_id": "acc-1", "orderbook_id": "ob-1", "volume": 2, "status": "ACTIVE",
              "side": "SELL", "stop_loss_id": "sell-now"}]
    audit = restarted.reconcile_account("acc-1", positions, stops, [])
    assert audit["strict_fingerprint_complete"] and audit["protection_repair_required_orderbook_ids"] == ["ob-1"]
    assert audit["positions"][0]["broker_sell_protection"]["protected_antal"] == 2
    assert audit["positions"][0]["mixed_reconciliation_count"] == 1
    assert audit["campaign_baseline_unset_orderbook_ids"] == ["ob-1"]
    assert not audit["governance_complete"] and not audit["complete"]
    before = restarted.path.read_bytes()
    with pytest.raises(ValueError, match="prior plan digest"):
        restarted.reconcile_mixed_position(**args, expected_fingerprint=preview["fingerprint"], confirm=True)
    assert restarted.path.read_bytes() == before
    reviewed = candidate(candidate_row["live_state"])
    with pytest.raises(ValueError, match="history cannot be supplied"):
        restarted.register_many_existing([{**reviewed, "mixed_reconciliation_history": []}], **_REVIEW)
    with pytest.raises(ValueError, match="cannot change or clear"):
        restarted.register_many_existing([reviewed], **_REVIEW)
    next_review = restarted.register_many_existing([candidate_row], **_REVIEW)[0]
    assert next_review["mixed_reconciliation_history"] == history
    assert next_review["campaign_status"] == "BASELINE_UNSET"
    assert not restarted.reconcile_account("acc-1", positions, stops, [])["governance_complete"]
    assert restarted.reconcile_account("acc-1", [], [], [], prune_stale=True)["pruned_count"] == 0


@pytest.mark.parametrize(("keys", "value"), [
    (("tenant_session_id",), "other"),
    (("verified_proof", "prior_plan_sha256"), "d" * 64),
    (("verified_proof", "pre_fingerprint", "holding"), 15),
    (("verified_proof", "post_fingerprint", "holding"), 15),
    (("verified_proof", "chronology_complete"), False),
    (("verified_proof", "fills", 0, "durable"), False),
    (("verified_proof", "fills", 0, "signed_antal"), -2),
    (("verified_proof", "fills", 1, "signed_amount"), -68),
    (("verified_proof", "fills", 1, "transaction_id"), "buy-id"),
    (("verified_proof", "fills", 1, "executed_at"), "2021-06-01"),
    (("verified_proof", "fills", 1, "side"), "BUY"),
    (("verified_proof", "intermediate_stop_lifecycle"), "EXPIRED"),
    (("verified_proof", "current_stops", 0, "reviewed_stop_record", "account_id"), "other"),
    (("verified_proof", "current_stops", 0, "reviewed_stop_record", "volume"), 3),
    (("verified_proof", "absent_stops", 0, "terminal_cause"), "EXECUTED"),
    (("verified_proof", "absent_stops", 0, "valid_until"), "2099-01-01"),
    (("verified_proof", "absent_stops", 0, "native_row_sha256"), "e" * 64),
    (("verified_proof", "current_orders"), [{"order_id": "unresolved"}]),
    (("verified_proof", "fund_order_count"), 1),
    (("candidate", "live_state", "active_sell_rows", 0, "stop_loss_id"), "different-row"),
])
def test_mixed_reconciliation_rejects_unproven_evidence_without_write(mixed_case, keys, value):
    registry, args = mixed_case
    before = registry.path.read_bytes()
    target = args
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    with pytest.raises(ValueError):
        registry.reconcile_mixed_position(**args)
    assert registry.path.read_bytes() == before


def test_mixed_reconciliation_binds_reviewed_terms_fills_and_current_stop_preimage(mixed_case):
    registry, args = mixed_case
    token = registry.reconcile_mixed_position(**args)["fingerprint"]
    before = registry.path.read_bytes()
    for kind in ("native_fill", "terms", "native_stop", "missing_token"):
        changed = deepcopy(args)
        if kind == "native_fill":
            changed["verified_proof"]["fills"][0]["native_row_sha256"] = "e" * 64
        elif kind == "terms":
            changed["candidate"]["pending_protection"].update(target_sell_antal=5, retained_core_antal=5)
        elif kind == "native_stop":
            changed["verified_proof"]["current_stops"][0]["native_row_sha256"] = "e" * 64
        with pytest.raises(ValueError, match="fingerprint"):
            registry.reconcile_mixed_position(**changed, expected_fingerprint=None if kind == "missing_token" else token, confirm=True)
    assert registry.path.read_bytes() == before
    first = args["verified_proof"]["fills"][0]
    first.update(antal=3, signed_antal=3, source_amount=51, signed_amount=-51)
    with pytest.raises(ValueError, match="holding change"):
        registry.reconcile_mixed_position(**args)
    assert registry.path.read_bytes() == before


def test_mixed_reconciliation_rejects_changed_prior_and_frozen_campaign(mixed_case):
    registry, args = mixed_case
    token = registry.reconcile_mixed_position(**args)["fingerprint"]
    payload = json.loads(registry.path.read_bytes())
    prior = payload["accounts"]["acc-1"]["positions"]["ob-1"]
    prior["campaign"] = {
        "campaign_id": "campaign-a", "approval_source_id": "review-a", "approved_baseline_antal": 12,
        "frozen_core_floor_antal": 8, "sale_consumed_before_history_antal": 0, "cumulative_sale_allowance_antal": 4,
    }
    registry.path.write_text(json.dumps(payload), encoding="utf-8")
    before = registry.path.read_bytes()
    with pytest.raises(ValueError, match="prior plan digest"):
        registry.reconcile_mixed_position(**args, confirm=True, expected_fingerprint=token)
    args["verified_proof"]["prior_plan_sha256"] = _proof_digest(prior)
    with pytest.raises(ValueError, match="without campaign or exception"):
        registry.reconcile_mixed_position(**args)
    assert registry.path.read_bytes() == before


def test_mixed_history_tamper_blocks_reopen_and_registration(mixed_case):
    registry, args = mixed_case
    token = registry.reconcile_mixed_position(**args)["fingerprint"]
    registry.reconcile_mixed_position(**args, confirm=True, expected_fingerprint=token)
    payload = json.loads(registry.path.read_bytes())
    entry = payload["accounts"]["acc-1"]["positions"]["ob-1"]
    entry["mixed_reconciliation_history"][0]["verified_proof"]["fills"][0]["signed_antal"] = 9
    registry.path.write_text(json.dumps(payload), encoding="utf-8")
    before = registry.path.read_bytes()
    reopened = PositionStrategyRegistry(registry.path)
    assert not reopened.health()["available"]
    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        reopened.register_many_existing([candidate()], **_REVIEW)
    assert registry.path.read_bytes() == before


def test_mixed_distinct_reconciliations_append_and_reject_previously_consumed_evidence(mixed_case, monkeypatch):
    registry, args = mixed_case
    proof, reviewed = args["verified_proof"], args["candidate"]
    live = reviewed["live_state"]
    live.update(active_sell_count=0, active_sell_volume=0, active_sell_rows=[])
    proof.update(current_stops=[], absent_stops=[], post_fingerprint=position_strategy_live_fingerprint(live))
    token = registry.reconcile_mixed_position(**args)["fingerprint"]
    first = registry.reconcile_mixed_position(**args, expected_fingerprint=token, confirm=True)["position_strategy"]
    monkeypatch.setattr("avanza_mcp.position_strategy_registry._utc_timestamp", lambda: "2021-06-08T15:00:00Z")
    reviewed["source_snapshot_at"] = reviewed["pending_protection"]["decision_at"] = "2021-06-08T15:00:00Z"
    proof.update(prior_plan_sha256=_proof_digest(first), pre_fingerprint=position_strategy_live_fingerprint(first),
                 chronology_anchor=first["updated_at"])
    live["holding"] = 8
    reviewed["pending_protection"]["retained_core_antal"] = 4
    proof["post_fingerprint"] = position_strategy_live_fingerprint(live)
    for row in proof["fills"]:
        row["executed_at"] = "2021-06-07"
    before = registry.path.read_bytes()
    with pytest.raises(ValueError, match="already allocated"):
        registry.reconcile_mixed_position(**args)
    assert registry.path.read_bytes() == before
    for row, digit in zip(proof["fills"], ("c", "d"), strict=True):
        row["transaction_id"] += "-later"
        row["native_row_sha256"] = digit * 64
    next_token = registry.reconcile_mixed_position(**args)["fingerprint"]
    with pytest.raises(ValueError, match="fingerprint"):
        registry.reconcile_mixed_position(**args, expected_fingerprint=token, confirm=True)
    registry.reconcile_mixed_position(**args, expected_fingerprint=next_token, confirm=True)
    persisted = PositionStrategyRegistry(registry.path).lookup("acc-1", "ob-1")
    original, second = persisted["mixed_reconciliation_history"]
    assert original == first["mixed_reconciliation_history"][0]
    assert {**second["prior_plan"], "mixed_reconciliation_history": [original]} == first
    assert second["verified_proof"]["fills"] == proof["fills"]
    assert persisted["holding"] == 8 and persisted["active_sell_volume"] == 0


def test_mixed_failed_replace_does_not_consume_fills_or_drop_prior(mixed_case, monkeypatch):
    registry, args = mixed_case
    preview = registry.reconcile_mixed_position(**args)
    before = registry.path.read_bytes()

    def reject_write(*_):
        raise OSError("synthetic write failure")

    with monkeypatch.context() as patch:
        patch.setattr("avanza_mcp.position_strategy_registry.os.replace", reject_write)
        with pytest.raises(OSError, match="synthetic"):
            registry.reconcile_mixed_position(**args, expected_fingerprint=preview["fingerprint"], confirm=True)
    assert registry.path.read_bytes() == before
    assert registry.lookup("acc-1", "ob-1") == preview["prior_plan"]
    assert registry.reconcile_mixed_position(**args)["fingerprint"] == preview["fingerprint"]


def test_mixed_date_only_fill_cannot_predate_a_decision_on_its_own_stockholm_day(mixed_case):
    registry, args = mixed_case
    before = registry.path.read_bytes()
    args["candidate"]["pending_protection"]["decision_at"] = "2021-06-05T22:01:00Z"  # 00:01 in Stockholm.
    fill = args["verified_proof"]["fills"][0]
    fill["executed_at"] = "2021-06-06"
    with pytest.raises(ValueError, match="Execution must unambiguously"):
        registry.reconcile_mixed_position(**args)
    fill["executed_at"] = "2021-06-06T00:00:30+02:00"
    assert registry.reconcile_mixed_position(**args)["pending_sell_gap_antal"] == 2
    assert registry.path.read_bytes() == before


def _completion_args(mixed_case, monkeypatch, *, survivor=True):
    registry, args = mixed_case
    mixed = args["verified_proof"]
    live = args["candidate"]["live_state"]
    previous_rows = deepcopy(mixed["current_stops"])
    if not survivor:
        mixed["current_stops"] = []
        live.update(active_sell_volume=0, active_sell_count=0, active_sell_rows=[])
        mixed["post_fingerprint"] = position_strategy_live_fingerprint(live)
    token = registry.reconcile_mixed_position(**args)["fingerprint"]
    prior = registry.reconcile_mixed_position(**args, expected_fingerprint=token, confirm=True)["position_strategy"]
    registered = "2021-06-07T10:00:00Z"
    reviewed = "2021-06-08T10:00:00Z"
    monkeypatch.setattr("avanza_mcp.position_strategy_registry._utc_timestamp", lambda: reviewed)
    new = deepcopy(previous_rows[0])
    new.update(stop_loss_id="added-stop", antal=2 if survivor else 4, recorded_at=registered, native_row_sha256="7" * 64)
    new["reviewed_stop_record"].update(stop_loss_id="added-stop", volume=new["antal"], recorded_at=registered, updated_at=registered)
    rows = [*mixed["current_stops"], new]
    live = {**live, "active_sell_volume": 4, "active_sell_count": len(rows),
            "active_sell_rows": [{"stop_loss_id": r["stop_loss_id"], "antal": r["antal"]} for r in rows]}
    calibrated = candidate(live)
    calibrated["source_snapshot_at"] = reviewed
    proof = {
        **mixed, "prior_plan_sha256": _proof_digest(prior), "chronology_anchor": prior["updated_at"],
        "pre_fingerprint": position_strategy_live_fingerprint(prior), "post_fingerprint": position_strategy_live_fingerprint(live),
        "no_new_executions": True, "fills": [], "absent_stops": [], "current_stops": rows,
        "original_fills_sha256": _proof_digest(mixed["fills"]), "replay_anchor": mixed["chronology_anchor"],
        "mixed_review_fingerprint": token, "added_stop_ids": ["added-stop"],
        "native_chronology": {"chronology_anchor": mixed["chronology_anchor"], "verified_prior_fills": deepcopy(mixed["fills"])},
    }
    return PositionStrategyRegistry(registry.path), prior, {**_SCOPE, "candidate": calibrated, "verified_proof": proof}


@pytest.mark.parametrize("survivor", [True, False])
def test_mixed_completion_binds_broker_rows_and_keeps_history_and_governance(mixed_case, monkeypatch, survivor):
    registry, prior, args = _completion_args(mixed_case, monkeypatch, survivor=survivor)
    before = registry.path.read_bytes()
    preview = registry.complete_mixed_protection(**args)
    assert preview["prior_plan"] == prior and not preview["recorded"]
    with pytest.raises(ValueError, match="cannot change or clear"):
        registry.register_many_existing([args["candidate"]], **_REVIEW)
    with pytest.raises(ValueError, match="fingerprint"):
        registry.complete_mixed_protection(**args, confirm=True)
    assert registry.path.read_bytes() == before
    result = registry.complete_mixed_protection(**args, expected_fingerprint=preview["fingerprint"], confirm=True)
    assert result["pending_sell_gap_antal"] == 0 and result["recorded"] and not result["trade_authority"]
    restarted = PositionStrategyRegistry(registry.path)
    entry = restarted.lookup("acc-1", "ob-1")
    old, closed = entry["mixed_reconciliation_history"]
    assert old == prior["mixed_reconciliation_history"][0]
    assert {**closed["prior_plan"], "mixed_reconciliation_history": [old]} == prior
    assert closed["transition_kind"] == "PROTECTION_COMPLETED"
    assert closed["fingerprint"] == preview["fingerprint"]
    assert closed["verified_proof"]["current_stops"] == args["verified_proof"]["current_stops"]
    assert closed["verified_proof"]["fills"] == [] and entry["campaign_history"] == []
    assert entry.get("pending_protection") is None
    assert entry["protection_target_antal"] == 4 and entry["retained_core_antal"] == 6
    stops = [{**row["reviewed_stop_record"], "status": "ACTIVE"}
             for row in args["verified_proof"]["current_stops"]]
    audit = restarted.reconcile_account("acc-1", [{**_SCOPE, "volume": 10}], stops, [])
    assert audit["strategy_target_coverage_complete"] and audit["strict_fingerprint_complete"]
    assert audit["positions"][0]["position_protection_status"] == "VALID"
    assert audit["positions"][0]["broker_sell_protection"]["protected_antal"] == 4
    assert not audit["governance_complete"] and audit["campaign_baseline_unset_orderbook_ids"] == ["ob-1"]
    before = restarted.path.read_bytes()
    with pytest.raises(ValueError, match="prior plan digest"):
        restarted.complete_mixed_protection(**args, expected_fingerprint=preview["fingerprint"], confirm=True)
    assert restarted.path.read_bytes() == before


@pytest.mark.parametrize(("keys", "value"), [
    (("candidate", "protection_target_antal"), 3), (("candidate", "retained_core_antal"), 5),
    (("candidate", "source_snapshot_at"), "2021-06-01T10:00:00Z"),
    (("verified_proof", "added_stop_ids"), []),
    (("verified_proof", "fills"), [{"side": "BUY", "antal": 1}]),
    (("verified_proof", "no_new_executions"), False),
    (("verified_proof", "native_chronology", "verified_prior_fills", 0, "source_price"), 99),
    (("verified_proof", "original_fills_sha256"), "d" * 64),
    (("verified_proof", "mixed_review_fingerprint"), "f" * 64),
    (("verified_proof", "current_orders"), [{"id": "test-order"}]),
    (("verified_proof", "fund_order_count"), 1), (("verified_proof", "failed_order_count"), 1),
    (("verified_proof", "unresolved_order_count"), 1),
    (("verified_proof", "current_stops", 0, "reviewed_stop_record", "trigger_value"), 20),
    (("verified_proof", "current_stops", 0, "native_row_sha256"), "b" * 64),
    (("verified_proof", "current_stops", 1, "reviewed_stop_record", "recorded_at"), "2021-06-01T10:00:00Z"),
    (("verified_proof", "current_stops", 1, "reviewed_stop_record", "order_price"), None),
])
def test_mixed_completion_rejects_changed_terms_history_or_exposure(mixed_case, monkeypatch, keys, value):
    registry, prior, args = _completion_args(mixed_case, monkeypatch)
    before = registry.path.read_bytes()
    token = registry.complete_mixed_protection(**args)["fingerprint"]
    target = args
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    with pytest.raises(ValueError):
        registry.complete_mixed_protection(**args, expected_fingerprint=token, confirm=True)
    assert registry.lookup("acc-1", "ob-1") == prior and registry.path.read_bytes() == before


def test_mixed_completion_rejects_an_old_absent_id_or_different_native_readback(mixed_case, monkeypatch):
    registry, prior, args = _completion_args(mixed_case, monkeypatch)
    before = registry.path.read_bytes()
    token = registry.complete_mixed_protection(**args)["fingerprint"]
    new = args["verified_proof"]["current_stops"][1]
    new["native_row_sha256"] = "6" * 64
    with pytest.raises(ValueError, match="fingerprint"):
        registry.complete_mixed_protection(**args, confirm=True, expected_fingerprint=token)
    old_id = prior["mixed_reconciliation_history"][0]["verified_proof"]["absent_stops"][0]["stop_loss_id"]
    new["stop_loss_id"] = new["reviewed_stop_record"]["stop_loss_id"] = old_id
    args["candidate"]["live_state"]["active_sell_rows"][1]["stop_loss_id"] = old_id
    args["verified_proof"]["added_stop_ids"] = [old_id]
    with pytest.raises(ValueError, match="reuse observed historical"):
        registry.complete_mixed_protection(**args)
    assert registry.path.read_bytes() == before


def test_mixed_completed_review_detects_same_quantity_stop_replacement(mixed_case, monkeypatch):
    registry, _, args = _completion_args(mixed_case, monkeypatch)
    token = registry.complete_mixed_protection(**args)["fingerprint"]
    registry.complete_mixed_protection(**args, expected_fingerprint=token, confirm=True)
    stops = [{**_SCOPE, "side": "SELL", "status": "ACTIVE", "stop_loss_id": stop, "volume": 2}
             for stop in ("sell-now", "different-stop")]
    audit = registry.reconcile_account("acc-1", [{**_SCOPE, "volume": 10}], stops, [])
    row = audit["positions"][0]
    assert row["position_strategy_mismatches"] == ["active_sell_rows"]
    assert row["broker_sell_protection"]["strategy_target_coverage_status"] == "ROW_MISMATCH"
    assert row["broker_sell_protection"]["protected_antal"] == 4
    assert audit["stop_exposure_drift_count"] == 1 and not audit["strict_fingerprint_complete"]


@pytest.mark.parametrize(("field", "changed"), [
    ("trigger_value", 19), ("order_price", 13), ("valid_until", "2098-01-01"), ("trigger_type", None),
])
def test_mixed_completed_review_detects_in_place_stop_amendment(mixed_case, monkeypatch, field, changed):
    registry, _, args = _completion_args(mixed_case, monkeypatch)
    token = registry.complete_mixed_protection(**args)["fingerprint"]
    registry.complete_mixed_protection(**args, expected_fingerprint=token, confirm=True)
    stops = [{**row["reviewed_stop_record"], "status": "ACTIVE"} for row in args["verified_proof"]["current_stops"]]
    stops[0][field] = changed
    before = registry.path.read_bytes()
    audit = registry.reconcile_account("acc-1", [{**_SCOPE, "volume": 10}], stops, [], orderbook_ids=["ob-1"])
    row = audit["positions"][0]
    assert row["position_strategy_mismatches"] == ["active_sell_rows"]
    assert row["broker_sell_protection"]["strategy_target_coverage_status"] == "ROW_MISMATCH"
    assert row["broker_sell_protection"]["protected_antal"] == 4
    assert not audit["scoped_complete"] and not audit["strategy_target_coverage_complete"]
    assert registry.path.read_bytes() == before


def _baseline_request(*states, pct=0.75):
    return {
        "tenant_session_id": "primary", "account_id": "acc-1",
        "items": [{"orderbook_id": s["orderbook_id"], "frozen_core_floor_pct": pct,
                   "approval_source_id": "synthetic-decision"} for s in states],
        "live_states": {s["orderbook_id"]: {**s, "fund_order_count": 0, "failed_order_count": 0,
                                          "unresolved_order_count": 0} for s in states},
    }


def test_reviewed_marker_below_frozen_floor_blocks_even_an_exact_zero_sell_audit(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "synthetic.json")
    state = live_state(holding=1, active_buy_volume=0, active_buy_count=0, active_sell_volume=0, active_sell_count=0)
    marker = candidate(state)
    marker.pop("no_stop_exception_evidence")
    marker["protection_classification"] = "MARKER_EXCEPTION"
    registry.register_many_existing([marker], **_REVIEW)
    plan = registry._data["accounts"]["acc-1"]["positions"]["ob-1"]
    plan["campaign"] = {
        "campaign_id": "original", "approval_source_id": "fixture",
        "approved_baseline_antal": 8, "frozen_core_floor_antal": 6,
        "cumulative_sale_allowance_antal": 2, "sale_consumed_before_history_antal": 0,
    }
    registry._save_locked()
    before = registry.path.read_bytes()

    audit = registry.reconcile_account("acc-1", [{"orderbook_id": "ob-1", "volume": 1}], [], [])
    row = audit["positions"][0]
    assert audit["strict_fingerprint_complete"] and audit["protection_complete"]
    assert row["position_strategy"]["campaign_status"] == "LIMIT_BREACH"
    limits = row["campaign_compliance"]
    assert limits["baseline_status"] == "RECORDED" and limits["issues"] == ["HELD_BELOW_FROZEN_FLOOR"]
    assert (limits["held_antal"], limits["frozen_core_floor_antal"], limits["pending_sell_antal"]) == (1, 6, 0)
    assert audit["campaign_baseline_unset_count"] == 0
    assert audit["campaign_compliance_issue_orderbook_ids"] == ["ob-1"]
    assert not audit["campaign_review_complete"] and not audit["complete"] and not audit["governance_review_eligible"]
    assert registry.path.read_bytes() == before


def test_campaign_combines_all_outstanding_sells_and_charges_gross_sales_despite_rebuy(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "synthetic.json")
    state = live_state(holding=12, active_buy_volume=0, active_buy_count=0, active_sell_volume=3)
    registry.register_many_existing([candidate(state)], **_REVIEW)
    args = _baseline_request(state, pct=0.5)
    token = registry.register_campaign_baselines(**args)["fingerprint"]
    registry.register_campaign_baselines(**args, expected_fingerprint=token, confirm=True)
    after = {**state, "holding": 9, "active_sell_volume": 0, "active_sell_count": 0}
    reviewed = sale_transition_candidate(registry, state, after)
    # This synthetic transition follows the immutable baseline.
    timestamp = datetime.now(timezone.utc).isoformat()
    reviewed["campaign_transition"]["source_transaction_at"] = reviewed["verified_sell_source"]["executed_at"] = timestamp
    registry.register_many_existing([reviewed], **_REVIEW)
    before = registry.path.read_bytes()
    stops = [{"orderbook_id": "ob-1", "status": "ACTIVE", "side": "SELL", "volume": 1, "stop_loss_id": sid}
             for sid in ("stop-a", "stop-b")]
    regular = {"orderbook_id": "ob-1", "status": "OPEN", "side": "SELL", "Volume": 9, "remaining_volume": 1}
    open_buy = {**regular, "side": "BUY", "Volume": 20, "remaining_volume": 20}

    def check(held, remaining):
        orders = [{**regular, "remaining_volume": remaining}, open_buy]
        return registry.reconcile_account("acc-1", [{"orderbook_id": "ob-1", "volume": held}], stops, orders)

    exact = check(9, 1)["positions"][0]["campaign_compliance"]
    assert exact["status"] == "CURRENT" and exact["held_after_all_sells_antal"] == 6
    assert exact["recorded_gross_sales_antal"] == 3 and exact["allowance_after_all_sells_antal"] == 0
    short = check(9, 2)["positions"][0]["campaign_compliance"]
    assert short["pending_sell_antal"] == 4 and short["issues"] == [
        "PENDING_SELL_BREACHES_FROZEN_FLOOR", "PENDING_SELL_EXCEEDS_REMAINING_ALLOWANCE",
    ]
    rebought = check(15, 2)
    limits = rebought["positions"][0]["campaign_compliance"]
    assert limits["recorded_gross_sales_antal"] == 3 and limits["allowance_after_all_sells_antal"] == -1
    assert limits["issues"] == ["INVENTORY_CHANGE_UNVERIFIED", "PENDING_SELL_EXCEEDS_REMAINING_ALLOWANCE"]
    assert not rebought["campaign_review_complete"] and registry.path.read_bytes() == before


@pytest.mark.parametrize("history,issue,charged", [
    ([{"source_transaction_id": "sale-a", "source_antal": 3}], "GROSS_SALES_EXCEED_ALLOWANCE", 3),
    ([{"source_transaction_id": "sale-a", "source_antal": 1}] * 2, "SALE_HISTORY_UNVERIFIED", None),
    (None, "SALE_HISTORY_UNVERIFIED", None),
])
def test_bad_historical_allowance_is_not_cleared_by_matching_live_terms(tmp_path, history, issue, charged):
    registry = PositionStrategyRegistry(tmp_path / "synthetic.json")
    state = live_state(holding=10, active_sell_volume=0, active_sell_count=0, active_buy_volume=0, active_buy_count=0)
    registry.register_many_existing([candidate(state)], **_REVIEW)
    plan = registry._data["accounts"]["acc-1"]["positions"]["ob-1"]
    plan["campaign"] = {
        "campaign_id": "legacy", "approval_source_id": "fixture",
        "approved_baseline_antal": 10, "frozen_core_floor_antal": 8,
        "cumulative_sale_allowance_antal": 2, "sale_consumed_before_history_antal": 0,
    }
    plan["campaign_history"] = history
    registry._save_locked()
    before = registry.path.read_bytes()

    audit = registry.reconcile_account("acc-1", [{"orderbook_id": "ob-1", "volume": 10}], [], [])
    limits = audit["positions"][0]["campaign_compliance"]
    assert limits["baseline_status"] == "RECORDED" and limits["issues"] == [issue]
    assert limits["recorded_gross_sales_antal"] == charged
    assert limits["status"] == ("UNVERIFIED" if charged is None else "LIMIT_BREACH")
    assert audit["strict_fingerprint_complete"] and not audit["campaign_review_complete"]
    assert registry.path.read_bytes() == before


def test_recorded_target_does_not_vanish_when_holding_drops_to_one_share(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "synthetic.json")
    registry.register_many_existing([candidate()], **_REVIEW)
    audit = registry.reconcile_account("acc-1", [{"orderbook_id": "ob-1", "volume": 1}], [], [])
    assert audit["strategy_target_coverage_mismatch_orderbook_ids"] == ["ob-1"]
    assert audit["strategy_target_coverage_state_counts"] == {"NO_ACTIVE_SELL": 1}
    assert audit["campaign_baseline_unset_orderbook_ids"] == ["ob-1"]
    broker = audit["broker_sell_protection"]
    assert broker["eligible_position_count"] == 0 and broker["target_coverage_state_counts"] == {}
    assert not audit["strategy_target_coverage_complete"]


def test_regular_sell_only_needs_baseline_and_unknown_remaining_is_not_zero(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "synthetic.json")
    order = {"orderbook_id": "ob-1", "status": "OPEN", "side": "SELL", "Volume": 9, "remaining_volume": 1}
    positions = [{"orderbook_id": "ob-1", "volume": 1}]
    result = registry.reconcile_account("acc-1", positions, [], [order])
    assert result["campaign_baseline_unset_orderbook_ids"] == ["ob-1"] and not result["campaign_review_complete"]
    assert result["broker_sell_protection"]["active_sell_row_count"] == 0
    assert result["positions"][0]["open_sell_volume"] == 1
    with pytest.raises(ValueError, match="remaining volume"):
        registry.reconcile_account("acc-1", positions, [], [{**order, "remaining_volume": None}])


def test_campaign_baseline_sale_limits_are_immutable_and_audit_turns_current(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    a = live_state()
    b = {**a, "orderbook_id": "other", "holding": 11}
    old = registry.register_many_existing([candidate(a), candidate(b)], **_REVIEW)
    args = _baseline_request(a, b)
    args["items"][1]["frozen_core_floor_pct"] = 0.50
    before = registry.path.read_bytes()
    audit = registry.reconcile_account("acc-1", *scoped_live_rows(), orderbook_ids=["ob-1"])
    assert not audit["scoped_complete"] and audit["campaign_baseline_unset_orderbook_ids"] == ["ob-1"]
    preview = registry.register_campaign_baselines(**args)
    assert registry.path.read_bytes() == before and not preview["rejections"] and preview["dry_run"]
    assert [r["campaign"]["frozen_core_floor_antal"] for r in preview["items"]] == [8, 6]
    with pytest.raises(ValueError, match="expected_fingerprint"):
        registry.register_campaign_baselines(**args, confirm=True)
    result = registry.register_campaign_baselines(**args, confirm=True, expected_fingerprint=preview["fingerprint"])
    assert result["registry_write_committed"] and not result["trade_authority"]
    reopened = PositionStrategyRegistry(registry.path)
    for previous, row in zip(old, result["items"], strict=True):
        stored = reopened.lookup("acc-1", row["orderbook_id"])
        assert stored == {**previous, "campaign": row["campaign"], "campaign_status": "CURRENT"}
        assert row["campaign"]["sale_consumed_before_history_antal"] == 0
    audit = reopened.reconcile_account("acc-1", *scoped_live_rows(), orderbook_ids=["ob-1"])
    assert audit["scoped_complete"] and audit["positions"][0]["position_strategy"]["campaign_status"] == "CURRENT"
    assert not audit["governance_review_eligible"]
    before = registry.path.read_bytes()
    with pytest.raises(ValueError, match="immutable"):
        reopened.register_campaign_baselines(**args, confirm=True, expected_fingerprint=preview["fingerprint"])
    assert registry.path.read_bytes() == before


@pytest.mark.parametrize(("problem", "reason"), [
    ("missing", "No existing"), ("tenant", "scope mismatch"), ("zero", "holding must be positive"),
    ("holding", "Live fingerprint"), ("orders", "Live fingerprint"), ("active", "SELL exposure"),
    ("open", "SELL exposure"), ("pending", "Pending protection target"), ("duplicate", "Duplicate"),
    ("approval", "approval_source_id"), ("pct", "0.50 or 0.75"), ("extra", "Supply only"),
    ("fund", "unresolved orders"),
])
def test_campaign_baseline_refuses_entire_batch_on_any_rejection(tmp_path, problem, reason):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    first = live_state()
    other = {**first, "orderbook_id": "other"}
    if problem == "zero":
        other.update(holding=0, active_sell_volume=0, active_sell_count=0)
    elif problem == "active":
        other.update(active_sell_volume=3)
    elif problem == "open":
        other.update(open_sell_volume=1, open_sell_count=1)
    registry.register_many_existing([candidate(first)], **_REVIEW)
    if problem != "missing":
        plan = pending_candidate(other) if problem == "pending" else candidate(other)
        if problem == "zero":
            plan.pop("no_stop_exception_evidence")
            plan["protection_classification"] = "REPAIR_REQUIRED"
        registry.register_many_existing([plan], tenant_session_id="other" if problem == "tenant" else "primary", source="review")
    args = _baseline_request(first, other)
    live = args["live_states"]["other"]
    item = args["items"][1]
    if problem == "holding":
        live["holding"] = 12
    elif problem == "orders":
        live.update(open_buy_count=1, open_buy_volume=1)
    elif problem == "duplicate":
        item["orderbook_id"] = first["orderbook_id"]
    elif problem == "approval":
        item["approval_source_id"] = "  "
    elif problem == "pct":
        item["frozen_core_floor_pct"] = 75
    elif problem == "extra":
        item["approved_baseline_antal"] = 20
    elif problem == "fund":
        live["fund_order_count"] = 1
    before = registry.path.read_bytes()
    preview = registry.register_campaign_baselines(**args)
    assert not preview["ok"] and preview["fingerprint"] is None
    assert preview["items"][0]["orderbook_id"] == first["orderbook_id"]
    assert len(preview["rejections"]) == 1 and reason in preview["rejections"][0]["reason"]
    with pytest.raises(ValueError, match=reason):
        registry.register_campaign_baselines(**args, confirm=True, expected_fingerprint="e" * 64)
    assert registry.lookup("acc-1", "ob-1")["campaign"] is None
    assert registry.path.read_bytes() == before


def test_campaign_baseline_excludes_previous_sales_and_charges_future_sales_once(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    initial = live_state(holding=8, active_sell_volume=4, active_sell_count=2)
    first = {**initial, "holding": 5, "active_sell_volume": 1, "active_sell_count": 1}
    registry.register_many_existing([candidate(initial)], **_REVIEW)
    update = sale_transition_candidate(registry, initial, first, source_id="before-baseline")
    del update["protection_target_antal"], update["retained_core_antal"]
    registry.register_many_existing([update], **_REVIEW)
    registry.register_many_existing([candidate(first)], **_REVIEW)
    args = _baseline_request(first)
    token = registry.register_campaign_baselines(**args)["fingerprint"]
    result = registry.register_campaign_baselines(**args, confirm=True, expected_fingerprint=token)
    terms = result["items"][0]["campaign"]
    assert (terms["approved_baseline_antal"], terms["frozen_core_floor_antal"], terms["cumulative_sale_allowance_antal"]) == (5, 4, 1)
    assert terms["baseline_history_offset"] == 1 and terms["sale_consumed_before_history_antal"] == 0
    assert result["items"][0]["historical_sale_antal"] == 3
    assert registry.enrich(first)["position_strategy"]["campaign_status"] == "CURRENT"
    second = {**first, "holding": 4, "active_sell_volume": 0, "active_sell_count": 0}
    after = sale_transition_candidate(registry, first, second, source_id="after-baseline")
    def set_execution(row, stamp):
        row["campaign_transition"]["source_transaction_at"] = row["verified_sell_source"]["executed_at"] = stamp

    before = registry.path.read_bytes()
    for ambiguous in (terms["baseline_at"], terms["baseline_at"][:10]):
        set_execution(after, ambiguous)
        with pytest.raises(ValueError, match="Execution must unambiguously"):
            registry.register_many_existing([after], **_REVIEW)
        assert registry.path.read_bytes() == before
    set_execution(after, datetime.now(timezone.utc).isoformat())
    entry = registry.register_many_existing([after], **_REVIEW)[0]
    assert [row["source_antal"] for row in entry["campaign_history"]] == [3, 1]
    assert registry.enrich(second)["position_strategy"]["campaign_status"] == "CURRENT"
    extra = {**second, "holding": 3}
    later = sale_transition_candidate(registry, second, extra, source_id="excess")
    set_execution(later, datetime.now(timezone.utc).isoformat())
    with pytest.raises(ValueError, match="cumulative sale allowance"):
        registry.register_many_existing([later], **_REVIEW)


def test_campaign_baseline_preserves_mixed_pending_completion(mixed_case, monkeypatch):
    registry, pending, completion = _completion_args(mixed_case, monkeypatch)
    pre = completion["verified_proof"]["pre_fingerprint"]
    pre["active_sell_rows"] = [{"stop_loss_id": "sell-now", "antal": 2}]
    args = _baseline_request(pre, pct=0.50)
    token = registry.register_campaign_baselines(**args)["fingerprint"]
    registry.register_campaign_baselines(**args, confirm=True, expected_fingerprint=token)
    current = registry.lookup("acc-1", "ob-1")
    assert current["mixed_reconciliation_history"] == pending["mixed_reconciliation_history"]
    assert current["campaign_status"] == "CURRENT" and current["protection_classification"] == "REPAIR_REQUIRED"
    completion["verified_proof"]["prior_plan_sha256"] = _proof_digest(current)
    del pre["active_sell_rows"]  # The native pre-fingerprint remains canonical.
    approval = registry.complete_mixed_protection(**completion)["fingerprint"]
    completed = registry.complete_mixed_protection(**completion, expected_fingerprint=approval, confirm=True)["position_strategy"]
    assert completed["campaign"] == current["campaign"] and completed["campaign_status"] == "CURRENT"
    assert completed["mixed_reconciliation_history"][0] == current["mixed_reconciliation_history"][0]


def test_campaign_baseline_pending_target_uses_only_post_baseline_history(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    before_sale = live_state(holding=10, active_sell_volume=5)
    held = {**before_sale, "holding": 5, "active_sell_volume": 0, "active_sell_count": 0}
    registry.register_many_existing([candidate(before_sale)], **_REVIEW)
    transitioned = sale_transition_candidate(registry, before_sale, held)
    registry.register_many_existing([transitioned], **_REVIEW)
    args = _baseline_request(held)
    token = registry.register_campaign_baselines(**args)["fingerprint"]
    registry.register_campaign_baselines(**args, expected_fingerprint=token, confirm=True)
    pending = pending_candidate(held)
    pending["pending_protection"].update(target_sell_antal=1, retained_core_antal=4)
    saved = registry.register_many_existing([pending], **_REVIEW)[0]
    assert saved["campaign_status"] == "CURRENT" and saved["campaign_history"][0]["source_antal"] == 5
    before = registry.path.read_bytes()
    pending["pending_protection"].update(target_sell_antal=2, retained_core_antal=3)
    with pytest.raises(ValueError, match="sale allowance"):
        registry.register_many_existing([pending], **_REVIEW)
    assert registry.path.read_bytes() == before


def test_campaign_baseline_preview_cannot_confirm_changed_approval_or_plan(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    state = live_state(holding=9.1)
    registry.register_many_existing([candidate(state)], **_REVIEW)
    args = _baseline_request(state)
    preview = registry.register_campaign_baselines(**args)
    assert preview["items"][0]["campaign"]["cumulative_sale_allowance_antal"] == 2.1
    changed = deepcopy(args)
    changed["items"][0]["approval_source_id"] = "different-review"
    with pytest.raises(ValueError, match="expected_fingerprint"):
        registry.register_campaign_baselines(**changed, expected_fingerprint=preview["fingerprint"], confirm=True)
    registry.register_many_existing([{**candidate(state), "thesis": "New synthetic thesis."}], **_REVIEW)
    before = registry.path.read_bytes()
    with pytest.raises(ValueError, match="expected_fingerprint"):
        registry.register_campaign_baselines(**args, expected_fingerprint=preview["fingerprint"], confirm=True)
    assert registry.path.read_bytes() == before


@pytest.mark.parametrize(("review_date", "expected"), [
    ("2021-06-07T10:00:00Z", "EXPIRED"), ("2021-06-01T10:00:00Z", "INVALID"),
])
def test_mixed_completion_expired_review_still_needs_valid_pending_terms(mixed_case, monkeypatch, review_date, expected):
    registry, _, args = _completion_args(mixed_case, monkeypatch)
    data = json.loads(registry.path.read_bytes())
    plan = data["accounts"]["acc-1"]["positions"]["ob-1"]
    plan["pending_protection"]["next_review_at"] = review_date
    registry.path.write_text(json.dumps(data), encoding="utf-8")
    before = registry.path.read_bytes()
    args["verified_proof"]["prior_plan_sha256"] = _proof_digest(plan)
    if expected == "INVALID":
        with pytest.raises(ValueError, match="valid target and core"):
            registry.complete_mixed_protection(**args)
        assert registry.path.read_bytes() == before
        return
    token = registry.complete_mixed_protection(**args)["fingerprint"]
    registry.complete_mixed_protection(**args, expected_fingerprint=token, confirm=True)
    stored = PositionStrategyRegistry(registry.path).lookup("acc-1", "ob-1")
    step = stored["mixed_reconciliation_history"][-1]
    assert step["pending_review_status_at_completion"] == "EXPIRED"
    assert step["prior_plan"]["pending_protection"] == plan["pending_protection"]
    assert stored["campaign_status"] == "BASELINE_UNSET" and stored["protection_target_antal"] == 4


def test_campaign_history_only_non_sale_refresh_retains_prior_sale_and_allows_later_baseline(tmp_path):
    from zoneinfo import ZoneInfo

    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    initial = live_state(holding=10, active_sell_volume=4)
    held = {**initial, "holding": 6, "active_sell_volume": 0, "active_sell_count": 0}
    registry.register_many_existing([candidate(initial)], **_REVIEW)
    original = registry.register_many_existing([sale_transition_candidate(registry, initial, held)], **_REVIEW)[0]
    live = {**held, "holding": 10, "active_sell_volume": 2, "active_sell_count": 1}
    today = datetime.now(ZoneInfo("Europe/Stockholm")).date().isoformat()
    scope = {k: original[k] for k in ("account_id", "orderbook_id", "tenant_session_id")}
    terms = {**scope, "side": "SELL", "volume": 2, "stop_loss_id": "new-guard"}
    proof = {**scope, "prior_plan_sha256": _proof_digest(original), "chronology_anchor": original["updated_at"],
             "chronology_complete": True, "native_chronology": {"date_range": {"from": today, "to": today}},
             "fills": [{**scope, "transaction_id": "new-buy", "executed_at": datetime.now(timezone.utc).isoformat(),
                        "side": "BUY", "durable": True, "antal": 4, "signed_antal": 4, "native_row_sha256": "a" * 64,
                        "native_source": "AVANZA_TRANSACTIONS_DETAILS"}],
             "sell_count": 0, "pre_fingerprint": position_strategy_live_fingerprint(held),
             "post_fingerprint": position_strategy_live_fingerprint(live),
             "current_stops": [{"stop_loss_id": "new-guard", "antal": 2, "reviewed_stop_record": terms}]}
    registry.register_many_existing([{**candidate(live), "verified_exposure_review": proof}], **_REVIEW)
    reopened = PositionStrategyRegistry(registry.path)
    saved = reopened.lookup("acc-1", "ob-1")
    assert saved["campaign_history"] == original["campaign_history"] and saved["campaign"] is None
    assert saved["exposure_review_history"][0]["proof"] == proof
    args = _baseline_request(live)
    token = reopened.register_campaign_baselines(**args)["fingerprint"]
    result = reopened.register_campaign_baselines(**args, expected_fingerprint=token, confirm=True)
    assert result["items"][0]["campaign"]["baseline_history_offset"] == 1
    assert result["items"][0]["campaign"]["approved_baseline_antal"] == 10


def test_campaign_reconciliation_cannot_be_substituted_by_a_client_checkpoint(tmp_path):
    registry = PositionStrategyRegistry(tmp_path / "plans.json")
    held = live_state(holding=10)
    registry.register_many_existing([candidate(held)], **_REVIEW)
    approval = _baseline_request(held, pct=0.50)
    token = registry.register_campaign_baselines(**approval)["fingerprint"]
    registry.register_campaign_baselines(**approval, confirm=True, expected_fingerprint=token)
    before = registry.lookup("acc-1", "ob-1")
    after = {**held, "holding": 9, "active_buy_volume": 4}
    # Neither a client-provided replacement history nor its alleged intermediate
    # exposure permits ordinary registration to move the frozen fingerprint.
    with pytest.raises(ValueError, match="verified transition"):
        registry.register_many_existing([{**candidate(after), "campaign_history": [],
                                          "exposure_review_history": [{"kind": "CAMPAIGN_RECONCILIATION",
                                                                       "post_fingerprint": after}]}], **_REVIEW)
    assert PositionStrategyRegistry(registry.path).lookup("acc-1", "ob-1") == before
