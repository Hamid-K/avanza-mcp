"""Read-only projections of a freshly reconciled position audit."""

from typing import Any

from avanza_mcp.core.position_strategy import evidence_digest
from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint


def canonical_position(row: dict[str, Any]) -> dict[str, Any]:
    """Sort only set-like broker collections; preserve ordered campaign history."""
    return {
        **row,
        **{key: sorted(row[key], key=evidence_digest)
           for key in ("active_sell_rows", "active_buy_rows", "open_order_rows", "position_strategy_mismatches")
           if len(row.get(key, ())) > 1},
    }


def _position(row: dict[str, Any]) -> dict[str, Any]:
    protection = row["broker_sell_protection"]
    plan = row.get("position_strategy") or {}
    return {
        **position_strategy_live_fingerprint(row),
        "stock": row["stock"],
        "strategy_status": row["position_strategy_status"],
        "mismatches": row["position_strategy_mismatches"],
        "protection_status": row["position_protection_status"],
        "protection_issues": row["position_protection_issues"],
        "protection_classification": plan.get("protection_classification"),
        "strategy_target_coverage_status": protection["strategy_target_coverage_status"],
        "protection_target_antal": protection["protection_target_antal"],
        "retained_core_antal": protection["retained_core_antal"],
        "campaign_status": plan.get("campaign_status"),
        "campaign_compliance": row.get("campaign_compliance"),
    }


def review_evidence(
    audit: dict[str, Any], *, tenant_session_id: str, previous_fingerprint: str | None,
    stop_items: list[dict], stop_rows: dict[int, dict], order_items: list[dict],
) -> dict[str, Any]:
    """Keep every affected identity; include position details only for a bounded basket."""
    positions = audit["position_strategy"]
    stops = audit["stoploss_strategy"]
    events = audit["event_protection_screen"]
    requested = positions["requested_orderbook_ids"]
    issues = {
        key: sorted(ids) for key, ids in positions.items()
        if key.endswith("_orderbook_ids") and key != "requested_orderbook_ids" and ids
    }
    if positions["zero_sell_material_positions"]:
        issues["zero_sell_orderbook_ids"] = sorted(row["orderbook_id"] for row in positions["zero_sell_material_positions"])
    if events["rows"]:
        issues["event_review_orderbook_ids"] = sorted(row["orderbook_id"] for row in events["rows"])
    for key in ("missing_stop_loss_ids", "mismatched_stop_loss_ids"):
        if stops[key]:
            issues[key] = sorted(stops[key])

    summary = {
        "schema_version": 1,
        "tenant_session_id": tenant_session_id,
        "account_id": audit["account_id"],
        "audit_scope": audit["audit_scope"],
        "requested_orderbook_ids": requested,
        "scoped_complete": audit["scoped_complete"],
        "scoped_governance_complete": audit["scoped_governance_complete"],
        "review_required": audit["review_required"] or bool(issues) or not audit["scoped_governance_complete"],
        "position_registry_available": positions["registry"]["available"],
        "stop_registry_available": stops["registry"]["available"],
        "position_count": positions["row_count"],
        "active_stop_count": stops["row_count"],
        "open_order_count": audit["open_order_count"],
        "stop_errors": sorted(audit["stop_errors"], key=evidence_digest),
        "order_errors": sorted(audit["order_errors"], key=evidence_digest),
        "issues": issues,
    }
    # Exclude read times and timings, but bind plans and native terms, not just
    # aggregate quantities. In particular a repriced BUY can leave totals intact.
    fingerprint = evidence_digest({
        "scope": summary,
        "positions": [canonical_position(row) for row in positions["positions"]],
        "events": sorted(events["rows"], key=evidence_digest),
        "stops": sorted(evidence_digest((item, stop_rows[id(item)])) for item in stop_items),
        "orders": sorted(evidence_digest(item) for item in order_items),
    })
    unchanged = previous_fingerprint == fingerprint
    if requested is None:
        view = "ACCOUNT_EXCEPTIONS"
    elif unchanged and not summary["review_required"]:
        view = "UNCHANGED"
    else:
        view = "INSTRUMENTS"
    result = {
        **summary,
        "view": view,
        "evidence_fingerprint": fingerprint,
        "unchanged": unchanged,
        "sources": audit["sources"],
        "refresh_requested": True,
        "snapshot_atomic": False,
        "account_audit_complete": None,
        "governance_review_eligible": False,
        "broker_mutation": False,
        "trade_authority": False,
    }
    if view == "INSTRUMENTS":
        result["positions"] = [_position(row) for row in positions["positions"]]
    result["returned_position_count"] = len(result.get("positions", ()))
    return result
