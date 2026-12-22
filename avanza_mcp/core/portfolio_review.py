"""One read-only account capture. The index remembers hashes, never broker state."""

from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from avanza.constants import TransactionsDetailsType

from avanza_mcp.core.position_strategy import _validate_position_envelope, native_quantity
from avanza_mcp.core.review import canonical_position
from avanza_mcp.market_data import (
    instrument_chart_summary_from_payload, map_account_performance_period, map_instrument_chart_resolution, payload_to_dict,
)
from avanza_mcp.native_identity import native_account_id, native_book_id, native_id
from avanza_mcp.records import confirmed_trade_window, transaction_price
from avanza_mcp.rendering import fund_order_items, open_order_mcp_dict
from avanza_mcp.review_contract import REVIEW_MODES, digest, exact_scope, instant, require, review_mode, text
from avanza_mcp.review_delta import governance_blockers
from avanza_mcp.review_lifecycle import expiry_issues, quantity
from avanza_mcp.review_path import review_price_path
from avanza_mcp.venue_state import STOCKHOLM

_MAX_FILLS = 20000
_FAILURES = {"ERROR", "FAILED", "REJECTED", "FAULTY", "FELAKTIG"}
_TERMINAL = {"CANCELLED", "CANCELED", "EXPIRED", "DELETED", "FILLED", "EXECUTED", "COMPLETED", "SETTLED"}


def review_startup(status: dict) -> dict:
    """One projection of status, capability and session data from the same observation."""
    auth = status["live_authorization"]
    sessions = sorted(({
        key: row[key] for key in ("session_id", "active", "selected_account_id", "accounts_loaded", "auth_valid")
    } for row in status["sessions"]), key=lambda row: row["session_id"])
    return {
        "review_version": 2, "action_review_supported": True, "app_version": status["app_version"],
        "review_modes": list(REVIEW_MODES), "default_review_mode": "governance",
        "mcp_contract_revision": status["mcp_contract_revision"], "mcp_enabled": status["mcp_enabled"],
        "read_write": status["read_write"], "paper_supported": True,
        "paper_trading_enabled": status["paper_trading_enabled"],
        "active_session_id": status["active_session_id"], "selected_account_id": status["selected_account_id"],
        "live_trading_allowed_for_account": status["live_trading_allowed_for_account"],
        "authorization_state": auth["authorization_state"], "authorization_revision": auth["authorization_revision"],
        "authorized_accounts": sorted(({
            "tenant_session_id": row["tenant_session_id"], "account_id": row["account_id"],
        } for row in auth["authorized_accounts"]), key=exact_scope),
        "sessions": sessions, "contract_features": status["contract_features"],
        "tool_list_scope": "REVIEW_FEATURES",
        "available_tools": [t for t in status["available_tools"] if t in {
            "avanza_portfolio_review", "avanza_review_price_path", "avanza_validate_review_packet",
            "avanza_review_evidence", "avanza_review_registry",
        }],
        "trade_authority": False, "broker_mutation": False,
    }


def _sek(value: Any) -> str | None:
    if not isinstance(value, dict) or value.get("unit") != "SEK" or value.get("value") is None:
        return None
    return str(native_quantity(value))


def _trade_window(avanza, account: str, start: date, end: date):
    payload = avanza.get_transactions_details(
        transaction_details_types=[TransactionsDetailsType.BUY, TransactionsDetailsType.SELL],
        transactions_from=start, transactions_to=end, max_elements=_MAX_FILLS,
    )
    return confirmed_trade_window(payload, account_id=account, start=start, end=end, cap=_MAX_FILLS)


def native_price_path(avanza, request: dict) -> dict:
    """Bind the marker to the actual booked sale. Never accept invented chart provenance."""
    tenant, account = exact_scope(request)
    book, sale_id = text(request.get("orderbook_id"), "orderbook_id"), text(request.get("sale_id"), "sale_id")
    require(not request.keys() - {"tenant_session_id", "session_id", "account_id", "orderbook_id", "sale_id",
                                  "market", "stages", "transactions_from", "period", "through"},
            "Unsupported price path argument.")
    require(isinstance(request.get("stages"), list) and 1 <= len(request["stages"]) <= 100,
            "One to 100 recorded stages required.")
    start = date.fromisoformat(text(request.get("transactions_from"), "transactions_from"))
    through = instant(request.get("through"), "through")
    now = datetime.now(timezone.utc)
    require(start <= through.astimezone(STOCKHOLM).date() and through <= now, "Invalid path horizon.")
    period, period_enum = map_account_performance_period(request.get("period", "ONE_YEAR"))
    resolution, resolution_enum = map_instrument_chart_resolution("DAY")
    wanted = {text(stage["fill_id"], "fill_id") for stage in request["stages"]
              if isinstance(stage, dict) and "fill_id" in stage}
    fills = {}
    sale = sold_at = None
    for raw, ident, ob, side, amount, _, clock, provisional in _trade_window(
        avanza, account, start, now.astimezone(STOCKHOLM).date(),
    ):
        if ob != book or provisional:
            continue
        if ident == sale_id and side == "SELL":
            sale, sold_at = raw, clock
        elif ident in wanted and side == "BUY" and clock is not None:
            fills[ident] = (clock, quantity(amount))
    require(sale is not None, "The native window must prove one exact booked sale.")
    evidence = []
    for stage in request["stages"]:
        require(isinstance(stage, dict), "Invalid recorded stage.")
        if "fill_id" not in stage:
            continue
        fid = stage["fill_id"]
        require(fid in fills and 0 < quantity(stage.get("allocated_quantity")) <= fills[fid][1],
                "Missing, provisional or insufficiently sized booked fill.")
        evidence.append({"tenant_session_id": tenant, "account_id": account, "orderbook_id": book,
                         "sale_id": sale_id, "stage_id": stage.get("stage_id"), "allocation_id": stage.get("allocation_id"),
                         "kind": "FILL", "tool": "avanza_transactions", "side": "BUY", "evidence_id": fid,
                         "at": fills[fid][0].isoformat()})
    price_field = sale.get("priceInTradedCurrency") or sale.get("priceInTransactionCurrency")
    require(isinstance(price_field, dict), "Missing native sale price and currency.")
    price = native_quantity(price_field)
    require(sold_at is not None and sold_at < through and price > 0,
            "Sale price or intraday chronology unverified.")
    payload = payload_to_dict(avanza.get_chart_data(book, period_enum, resolution_enum))
    chart = instrument_chart_summary_from_payload(payload, orderbook_id=book, period=period, resolution=resolution)
    metadata = payload_to_dict(payload.get("metadata"))
    stamp = datetime.now(timezone.utc)
    currency = price_field.get("unit")
    require(not any(str(v) != book for v in (payload.get("orderbookId"), metadata.get("orderbookId"))
                    if v is not None), "Chart instrument mismatch.")
    source = {"tool": "avanza_instrument_chart", "tenant_session_id": tenant, "orderbook_id": book,
              "observed_at": stamp.isoformat(), "session": metadata.get("session"),
              "currency_verified": bool(currency and metadata.get("currency") == currency),
              "timestamp_basis": metadata.get("timestampBasis"), "adjustment": metadata.get("adjustment"),
              "complete": (metadata.get("complete") is True and not payload.get("truncated")
                           and not payload.get("error") and not payload.get("errors")
                           and isinstance(payload.get("ohlc"), list) and chart["point_count"] == len(payload["ohlc"]))}
    result = review_price_path(chart, {**request, "sold_at": sold_at.isoformat(), "evidence": evidence,
                                      "sale_price": str(price), "chart_source": source}, as_of=stamp)
    result.update(tenant_session_id=tenant, account_id=account, orderbook_id=book,
                  sale_id=sale_id, sale_source_hash=digest(sale))
    result.pop("digest")
    result["digest"] = digest(result)
    return result


def read_review_sources(avanza, account: str, arguments: dict) -> dict:
    require(not arguments.keys() - {"tenant_session_id", "session_id", "account_id", "transactions_from",
                                     "previous_fingerprint", "view", "review_mode"}, "Unsupported portfolio review selector.")
    mode = review_mode(arguments)
    require(arguments.get("view", "full") in ("full", "changes", "summary"), "view must be full, changes or summary.")
    if "previous_fingerprint" in arguments:
        prior = text(arguments["previous_fingerprint"], "previous_fingerprint")
        require(len(prior) == 64 and all(c in "0123456789abcdef" for c in prior), "Invalid previous_fingerprint.")
    start = date.fromisoformat(text(arguments.get("transactions_from"), "transactions_from"))
    end = datetime.now(STOCKHOLM).date()
    require(start <= end, "transactions_from is in the future.")
    overview = avanza.get_overview()
    require(isinstance(overview, dict) and isinstance(overview.get("accounts"), list)
            and not overview.get("error") and not overview.get("errors"), "Account overview unavailable.")
    matching = [a for a in overview["accounts"] if isinstance(a, dict) and str(a.get("id")) == account]
    require(len(matching) == 1, "Account absent or ambiguous in fresh overview.")
    overview_at = datetime.now(timezone.utc).isoformat()
    window = _trade_window(avanza, account, start, end)
    observed = datetime.now(timezone.utc)
    trades = defaultdict(list)
    for raw, ident, book, side, volume, stamp, clock, provisional in window:
        require(not clock or clock <= observed, "Future execution in review capture.")
        trades[book].append({"transaction_id": ident, "side": side, "volume": volume,
                             "trade_date": stamp, "executed_at": clock.isoformat() if clock else None,
                             "booked": not provisional, "price": transaction_price(raw), "source_hash": digest(raw)})
    for rows in trades.values():
        rows.sort(key=lambda t: (t["trade_date"], t["transaction_id"]))
    return {"review_mode": mode, "buying_power_sek": _sek(matching[0].get("buyingPower")),
            "overview_at": overview_at, "trades_at": observed.isoformat(),
            "window": [start.isoformat(), end.isoformat()], "trades": trades}


def _indexed(rows: list[dict], account: str, *, kind: str) -> dict[str, list[dict]]:
    by_book = defaultdict(list)
    seen = set()
    for row in rows:
        require(native_account_id(row) == account, "Unexpected account in review inventory.")
        book = native_book_id(row)
        ident = (book if kind == "holding" else native_id(
            kind, row.get("id"), row.get("stopLossId") if kind == "stop" else row.get("orderId"),
            row.get("order_id") if kind == "order" else None,
        ))
        require(ident not in seen, f"Duplicate {kind} identity.")
        seen.add(ident)
        if kind == "holding":
            require(native_quantity(row.get("volume")) >= 0, "Negative holding in review inventory.")
        else:
            status = native_id("status", row.get("status"), row.get("state")).upper()
            if status not in _FAILURES:
                require(not row.get("error") and not row.get("errors"), "Conflicting order error state.")
            if kind == "stop" and status == "ACTIVE":
                order = row.get("order")
                require(isinstance(order, dict), "Missing active stop terms.")
                side = native_id("stop side", order.get("type"), row.get("side"), row.get("orderType"))
                amount = native_quantity(order.get("volume"))
                require(side in ("BUY", "SELL") and amount > 0 and
                        (row.get("volume") is None or native_quantity(row["volume"]) == amount),
                        "Invalid active stop side or volume.")
            elif kind == "order":
                native_id("regular order side", row.get("side"), row.get("type"), row.get("orderType"),
                          row.get("order_type"), row.get("__bucket_side"))
        by_book[book].append(row)
    return by_book


def _order(row: dict, issues: set, as_of: datetime) -> dict:
    item = open_order_mcp_dict(row)
    status = item["Status"].upper()
    if status in _FAILURES:
        issues.add("ORDER_FAILED")
    if item["remaining_volume"] is None or item["side"] not in ("BUY", "SELL"):
        issues.add("ORDER_TERMS_UNVERIFIED")
    elif item["remaining_volume"] > 0:
        issues.update(expiry_issues(item["Valid Until"], as_of))
    return {"order_id": item["order_id"], "side": item["side"], "status": status,
            "ordered": item["ordered_volume"], "remaining": item["remaining_volume"],
            "filled": item["filled_volume"], "price": item["Price"], "valid_until": item["Valid Until"]}


def _stop(row: dict, issues: set, as_of: datetime) -> dict:
    status = row["status"].upper()
    if status in _FAILURES:
        issues.add("STOP_FAILED")
    elif status == "ACTIVE":
        if row["strategy_metadata_status"] != "RECORDED":
            issues.add("STOP_METADATA_" + row["strategy_metadata_status"])
        if row["side"] not in ("BUY", "SELL") or not quantity(row["volume"]):
            issues.add("STOP_TERMS_UNVERIFIED")
        issues.update(expiry_issues(row["valid_until"], as_of))
    elif status not in _TERMINAL:
        issues.add("STOP_STATUS_UNVERIFIED")
    return {k: row[k] for k in ("stop_loss_id", "side", "status", "volume", "valid_until", "trigger_type",
                                 "trigger_value", "trigger_value_type", "order_price", "order_price_type",
                                 "order_valid_days", "currency", "strategy_metadata_status", "strategy_intent", "strategy_reason")}


def portfolio_capture(audit: dict, *, tenant: str, sources: dict, portfolio: dict, holdings: list[dict],
                      stops: list[dict], metadata: dict, orders: list[dict], order_payload: dict,
                      safety: dict, as_of: datetime) -> dict:
    """Project a full audit once; retain every book, including transaction-only and stale books."""
    account = audit["account_id"]
    require(audit["audit_scope"] == "ACCOUNT" and audit["refresh_requested"], "Need fresh account scope.")
    require(sources["window"][1] == as_of.astimezone(STOCKHOLM).date().isoformat(),
            "Trade date rolled over during capture.")
    _validate_position_envelope(portfolio)
    for section in ("withOrderbook", "withoutOrderbook"):
        for item in portfolio[section]:
            require(isinstance(item, dict), "Invalid portfolio row.")
            if native_account_id(item) == account:
                require(section == "withOrderbook" and native_book_id(item), "Unlisted account holding.")
    held = _indexed(holdings, account, kind="holding")
    conditional = _indexed(stops, account, kind="stop")
    regular = _indexed(orders, account, kind="order")
    funds = fund_order_items(order_payload, account_id=account)
    blockers = set()
    if funds is None:
        blockers.add("FUND_ORDERS_UNAVAILABLE")
    elif funds:
        blockers.add("FUND_COMMITMENT_REVIEW")
    if sources["buying_power_sek"] is None:
        blockers.add("BUYING_POWER_UNVERIFIED")
    mode = sources["review_mode"]
    disqualifiers = governance_blockers(safety, mode)
    if mode == "governance":
        blockers.update(disqualifiers)
    summary = audit["position_strategy"]
    plans = {p["orderbook_id"]: p for p in summary["positions"]}
    issues = defaultdict(set)
    for name, ids in summary.items():
        if name.endswith("_orderbook_ids") and ids and name != "requested_orderbook_ids":
            for book in ids:
                issues[book].add(name.removesuffix("_orderbook_ids").upper())
    for event in audit["event_protection_screen"]["rows"]:
        issues[event["orderbook_id"]].add("EVENT_REVIEW")
    for kind in ("position_strategy", "stoploss_strategy"):
        if audit[kind]["registry"]["available"] is not True:
            blockers.add(kind.upper() + "_UNAVAILABLE")
    if not audit["scoped_complete"] or not audit["scoped_governance_complete"]:
        blockers.add("ACCOUNT_AUDIT_INCOMPLETE")
    books = sorted(set(plans) | set(held) | set(conditional) | set(regular) | set(issues) | set(sources["trades"]) |
                   {r["orderbook_id"] for r in funds or () if r.get("orderbook_id")})
    rows = []
    for book in books:
        plan_row = plans.get(book, {})
        plan = plan_row.get("position_strategy") or {}
        protection = plan_row.get("broker_sell_protection", {})
        current = held[book][0] if book in held else None
        holding = native_quantity(current["volume"]) if current else 0
        flags = issues[book]
        if protection.get("broker_protection_review_required"):
            flags.add("PROTECTION_REVIEW_REQUIRED")
        if current and _sek(current.get("value")) is None:
            flags.add("POSITION_VALUE_UNVERIFIED")
        stop_list = sorted((_stop(metadata[id(s)], flags, as_of) for s in conditional[book]), key=digest)
        order_list = sorted((_order(o, flags, as_of) for o in regular[book]), key=digest)
        trades = sources["trades"].get(book, [])
        if any(not t["booked"] for t in trades):
            flags.add("PROVISIONAL_FILL")
        active = [s for s in stop_list if s["status"].upper() == "ACTIVE" and s["side"] == "SELL"]
        for side in ("BUY", "SELL"):
            working = [o["remaining"] for o in order_list if o["side"] == side and o["remaining"] is not None]
            if sum(map(quantity, working)) != quantity(plan_row.get(f"open_{side.lower()}_volume", 0)):
                flags.add("ORDER_EXPOSURE_MISMATCH")
        if quantity(holding) != quantity(plan_row.get("holding", 0)):
            flags.add("HOLDING_MISMATCH")
        sell = sum((quantity(s["volume"]) for s in active), Decimal(0))
        if sell != quantity(plan_row.get("active_sell_volume", 0)):
            flags.add("STOP_EXPOSURE_MISMATCH")
        pending = [o["remaining"] for o in order_list if o["side"] == "SELL"]
        after = None
        if funds == [] and None not in pending and not flags.intersection({"ORDER_TERMS_UNVERIFIED", "STOP_TERMS_UNVERIFIED"}):
            after = quantity(holding) - sell - sum(map(quantity, pending))
        floor = (plan.get("campaign") or {}).get("frozen_core_floor_antal")
        if floor is not None and quantity(holding) < quantity(floor):
            flags.add("BELOW_FROZEN_FLOOR")
        if after is not None and after < quantity(floor if floor is not None else 0):
            flags.add("SELL_EXPOSURE_BREACH")
        deadlines = []
        for kind in ("pending_protection", "no_stop_exception_evidence", "non_stop_eligible_evidence", "audit_exception"):
            evidence = plan.get(kind)
            if isinstance(evidence, dict):
                for field in ("next_review_at", "valid_until", "review_due"):
                    if field in evidence:
                        try:
                            deadlines.append(instant(evidence[field], field))
                        except ValueError:
                            flags.add("REVIEW_TIME_UNKNOWN")
        if deadlines and min(deadlines) <= as_of:
            flags.add("REVIEW_DUE")
        row = {
            "orderbook_id": book, "stock": plan_row.get("stock"), "holding": holding,
            "value_sek": _sek(current.get("value")) if current else None,
            "strategy_status": plan_row.get("position_strategy_status"),
            "protection_status": plan_row.get("position_protection_status"),
            "classification": plan.get("protection_classification"), "campaign_status": plan.get("campaign_status"),
            "target_coverage": protection.get("strategy_target_coverage_status"),
            "protected_antal": protection.get("protected_antal", 0 if not holding else None),
            "material_stop_eligible": protection.get("material_stop_eligible"),
            "target_antal": protection.get("protection_target_antal"), "retained_core": protection.get("retained_core_antal"),
            "frozen_floor": floor, "held_after_all_sells": str(after) if after is not None else None,
            "next_review_at": min(deadlines).isoformat() if deadlines else None,
            "stops": stop_list, "orders": order_list, "trades": trades, "blockers": sorted(flags),
            "source_fingerprint": digest({"position": canonical_position(plan_row),
                                          "stops": sorted(map(digest, conditional[book])),
                                          "orders": sorted(map(digest, regular[book]))}),
        }
        rows.append(row)
    evidence = {"schema_version": 1, "tenant_session_id": tenant, "account_id": account,
                "review_mode": mode, "governance_blockers": disqualifiers,
                "audit_complete": audit["scoped_complete"],
                "audit_governance_complete": not disqualifiers and audit["scoped_governance_complete"],
                "safety": safety, "buying_power_sek": sources["buying_power_sek"],
                "fund_orders": sorted(funds, key=digest) if funds is not None else None,
                "transaction_window": sources["window"], "blockers": sorted(blockers), "rows": rows}
    return {**evidence, "view": "full", "evidence_fingerprint": digest(evidence),
            "captured_at": as_of.isoformat(), "snapshot_atomic": False, "trade_authority": False,
            "broker_mutation": False, "governance_review_eligible": False,
            "sources": {**audit["sources"], **{
                name: {"available": True, "from_cache": False, "as_of": sources[key]}
                for name, key in (("transactions", "trades_at"), ("overview", "overview_at"))}}}
