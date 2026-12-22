"""MCP bridge lifecycle and tool-call dispatch."""

import secrets
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

from avanza.entities import StopLossOrderEvent, StopLossTrigger
from avanza_mcp import avanza_ext, config, courtage, utils
from avanza_mcp.avanza_ext import estimate_avanza_fee
from avanza_mcp.config import (
    APP_VERSION,
    DEFAULT_FX_FEE_RATE,
    LIVE_REFRESH_SECONDS,
    MCP_CONTRACT_REVISION,
    TRADINGVIEW_DEFAULT_EXCHANGE,
    TRADINGVIEW_DEFAULT_MARKET,
    TRADINGVIEW_LOGIN_URL,
    TRADINGVIEW_WATCHLIST_ROW_LIMIT,
)
from avanza_mcp.core.portfolio_review import native_price_path, portfolio_capture, read_review_sources, review_startup
from avanza_mcp.core.position_strategy import (
    _REGULAR_BUCKETS, _WORKING_ORDER_STATUSES, _native_order_status, _native_orders,
    evidence_digest, native_quantity,
)
from avanza_mcp.core.review import canonical_position, review_evidence
from avanza_mcp.external import feeds, tradingview_data as tv_data, zacks as zacks_feed
from avanza_mcp.external.tradingview_data import (
    tradingview_heatmap_snapshot,
    tradingview_preopen_batch_snapshot,
    tradingview_watchlist_id_from_input,
    tradingview_watchlist_snapshot,
)
from avanza_mcp.external.tradingview_session import (
    clear_tradingview_session,
    load_tradingview_session,
    save_tradingview_session,
    tradingview_auto_login_and_capture_session,
    tradingview_cookie_from_inputs,
    tradingview_session_status,
)
from avanza_mcp.market_data import (
    broker_listing,
    broker_listings_conflict,
    currency_metadata_evidence,
    infer_currency_from_metadata,
    iso_from_any_timestamp,
    order_stock_name,
    orderbook_quote_row,
    payload_to_json_safe,
)
from avanza_mcp.mcp import server as mcp_server
from avanza_mcp.mcp.catalog import (
    LIVE_SNAPSHOT_SECTIONS, PAPER_SESSION_ID_TOOLS, REVIEW_BOOK_LIMIT, TENANT_SESSION_SCOPED_TOOLS,
)
from avanza_mcp.mcp.proxy import load_mcp_session
from avanza_mcp.mcp.server import (
    AvanzaMcpRequestHandler,
    mcp_session_payload,
    mcp_tools_catalog,
    remove_mcp_session_file,
    write_mcp_session_file,
)
from avanza_mcp.native_identity import native_account_id, native_book_id, native_id
from avanza_mcp.paper import (
    append_paper_event,
    cancel_paper_order,
    create_paper_order,
    create_paper_stop_loss_order,
    paper_exit_position,
    paper_open_position,
    paper_order_book_id,
    paper_order_side,
    paper_orders,
    paper_positions,
    paper_risk_state,
    paper_session_id,
    paper_session_summary,
    paper_trades,
)
from avanza_mcp.position_strategy_registry import (
    build_event_protection_screen,
    campaign_baseline_day_sources,
    campaign_exposure_anchor,
    campaign_pending_anchor,
    campaign_replay_window_start,
    campaign_tracks_stop_rows,
    legacy_open_buy_migration,
    position_strategy_live_fingerprint,
)
from avanza_mcp.records import (
    filter_mover_rows,
    first_nested_text_for_keys,
    flattened_search_hits,
    index_constituent_row,
    mcp_orderbook_filter,
    movers_rows_from_payload,
    name_matches_filter,
    native_trade_datetime,
    normalized_search_rows,
    parse_optional_iso_date,
    parse_transaction_types,
    position_mcp_dict,
    read_broker_orderbook,
    read_market_guide,
    stop_loss_mcp_dict,
    stop_loss_order_book_id,
    search_rows_with_market_data,
    transaction_account_id,
    transaction_amount,
    transaction_order_book_id,
    transaction_price,
    transaction_side,
    transaction_trade_date,
    transaction_trade_day,
    transaction_volume,
    transactions_items,
)
from avanza_mcp.rendering import (
    account_display_name,
    account_row,
    account_rows_from_overview,
    build_order_preview,
    build_stop_loss_preview,
    format_order_request,
    format_stop_loss_request,
    normalize_order_side,
    open_order_mcp_dict,
    open_order_order_book_id,
    position_order_book_id,
    rows_as_dicts,
)
from avanza_mcp.review_action import action_evidence
from avanza_mcp.review_contract import REGISTRY_TOOLS, exact_scope as review_scope, require, review_mode, text
from avanza_mcp.review_delta import packet_evidence, project_capture
from avanza_mcp.review_feedback import ReviewIssue, blocked_review, require_packet_inputs, review_steps
from avanza_mcp.review_packet import validate_review_packet
from avanza_mcp.review_registry import review_registry
from avanza_mcp.stoploss_rules import validate_valid_until
from avanza_mcp.stoploss_strategy_registry import (
    StopLossStrategyRegistry,
    stoploss_row_from_preview,
    stoploss_strategy_fingerprint,
)
from avanza_mcp.strategy_intent import (
    validate_mcp_stoploss_delete_strategy_intent,
    validate_mcp_stoploss_strategy_intent,
)
from avanza_mcp.venue_state import assess_us_equity_venue_state, fetch_official_us_venue_evidence
from avanza_mcp.utils import (
    is_unauthorized_http_error,
    mcp_call_log_line,
    mcp_result_log_detail,
    mcp_result_log_suffix,
    mcp_stock_marker,
    summarize_mcp_result,
)
COURTAGE_MUTATION_LOCK = threading.RLock()


def _bool_option(arguments: dict[str, Any], key: str, *, default: bool = True) -> bool:
    value = arguments.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean.")
    return value


def _omit_points(chart: dict[str, Any]) -> None:
    chart["point_count"] = len(chart.pop("points"))
    chart["points_omitted"] = True
    chart["returned_point_count"] = 0


def _paper_rows(rows, *, orderbook_id, instrument_name, side, status):
    if not (orderbook_id or instrument_name or side or status):
        return rows
    return [
        row for row in rows
        if (not orderbook_id or (paper_order_book_id(row) if "request" in row else row.get("orderbook_id")) == orderbook_id)
        and name_matches_filter(row.get("instrument") or row.get("name") or row.get("ticker"), instrument_name)
        and (not side or (paper_order_side(row) if "request" in row else str(row.get("side"))).upper() == side.upper())
        and (not status or str(row.get("status")).upper() == status.upper())
    ]


def _native_order_validity(order):
    validity = order.get("validDays", order.get("valid_days"))
    if (any(value is not None and (type(value) is not int or value < 0)
            for value in (order.get("validDays"), order.get("valid_days")))
        or "valid_days" in order and order["valid_days"] != validity):
        raise ValueError("Ambiguous native campaign stop order validity.")
    return validity


def _native_stop_execution_terms(raw, normalized):
    currency = normalized["currency"]
    if currency is None:
        units = [raw.get("currency"), utils.nested_value(raw, "orderbook", "currency"),
                 utils.nested_value(raw, "instrument", "currency")]
        for block, key, kind in (("order", "price", "priceType"), ("trigger", "value", "valueType")):
            if str(utils.nested_value(raw, block, kind)).upper() == "MONETARY":
                units.append(utils.nested_value(raw, block, key, "unit"))
        if any(unit not in ("", None) for unit in units):
            raise ValueError("Ambiguous native campaign stop currency.")
    return {"order_valid_days": _native_order_validity(raw.get("order") or {}), "currency": currency}


def _bind_regular_order_evidence(payload, account_id: str, orders: list[dict]) -> None:
    """Match reviewed rows to the original envelope, before grouping and display dedup."""
    if not orders:
        return
    by_id = {}
    for bucket, raw, group in _native_orders(payload, account_id, require_funds=False):
        if bucket not in _REGULAR_BUCKETS or native_account_id(raw, group) != account_id:
            continue
        oid = native_id("regular order ID", raw.get("orderId"), raw.get("id"), raw.get("order_id"))
        if oid in by_id:
            raise ValueError("Duplicate native regular order ID in account audit.")
        side = native_id("order side", *(str(raw[k]).upper() for k in ("side", "type", "orderType", "order_type")
                                         if raw.get(k) not in ("", None)),
                         {"buyOrders": "BUY", "sellOrders": "SELL"}.get(bucket))
        by_id[oid] = native_book_id(raw), side, raw
    for order in orders:
        source = by_id.get(order["order_id"])
        if (source is None or order["account_id"] != account_id
                or source[:2] != (order["order_book_id"], order["side"])):
            raise ValueError("Regular order does not match the native account, book and side.")
        order["native_row_sha256"] = evidence_digest(source[2])


def _cash_dividend_or_tax(raw: dict[str, Any]) -> str | None:
    """Only explicit dividend credits and withholding debits can use the payment day."""
    kind, detail = raw.get("type"), raw.get("backofficeType")
    tax_types = ("FOREIGN_TAX", "WITHHOLDING_TAX")
    credit = kind == "DIVIDEND" and detail in (None, "", "DIVIDEND", "CASH_DIVIDEND")
    tax = (kind == "FOREIGN_TAX" and detail in (None, "", *tax_types)
           or kind in ("DIVIDEND", "UNKNOWN", "WITHDRAW") and detail in tax_types)
    if not credit and not tax:
        return None
    if (any(raw.get(k) not in (None, "", kind, detail) for k in ("side", "transactionType"))
            or any(raw.get(k, False) is not False for k in ("intraday", "cancelled", "canceled", "isCancelled", "isCanceled"))
            or any(raw.get(k) not in (None, "") for k in ("cancelDate", "orderId", "tradeId", "executionId", "stopLossId"))
            or str(raw.get("status") or "").upper() not in {"", "BOOKED", "SETTLED", "COMPLETED"}):
        return None
    # Credits can carry eligible shares, a per-share rate, volumeFactor and noteId.
    # None of those constitute a share transfer. A debit has no eligible volume.
    if raw.get("quantity") is not None and native_quantity(raw["quantity"]) != 0:
        return None
    volume = raw.get("volume")
    if volume is not None:
        if isinstance(volume, dict) and volume.get("unitType") not in (None, "UNITLESS"):
            return None
        shares = native_quantity(volume)
        if shares < 0 or tax and shares != 0:
            return None
    amount = raw.get("amount")
    unit = amount.get("unit") if isinstance(amount, dict) else None
    if (not isinstance(unit, str) or len(unit) != 3 or not unit.isascii() or not unit.isalpha()
            or not unit.isupper() or amount.get("unitType") not in (None, "MONETARY")):
        return None
    value = native_quantity(amount)
    if credit and value > 0:
        return "DIVIDEND"
    return "FOREIGN_TAX" if tax and value < 0 else None


def _reviewed_cash_source_id(raw: dict[str, Any], *, mixed: bool = False) -> str | None:
    """Recognize only dated, posted allowlisted cash; absence of a book is not proof.

    Account identity and complete raw collection checks remain the caller's
    responsibility. This deliberately does not classify unknown cash types,
    security redemptions, or rows with execution/instrument evidence.
    """
    kind = (raw.get("type"), raw.get("backofficeType"))
    deposit = kind == ("DEPOSIT", "DEPOSIT")
    if kind != ("WITHDRAW", "PARTIAL_REPURCHASE_DATA_CLEARING") and not (
        mixed and (deposit or kind in {("UNKNOWN", "PENSION_TAX"), ("UNKNOWN", "RISK_COST"), ("WITHDRAW", "RISK_COST")})
    ):
        return None
    if mixed:
        # These fields describe independently observed cash posting shapes.
        # Unknown nonempty fields can carry instrument/execution evidence.
        cash_fields = {"id", "transactionId", "date", "settlementDate", "availabilityDate", "tradeDate",
                       "account", "description", "type", "backofficeType", "backofficeTypeText", "amount",
                       "onCreditAccount", "intraday", "cancelled", "verificationNumber", "status"}
        if (any(k not in cash_fields and v is not None for k, v in raw.items())
                or not isinstance(raw.get("account"), dict)
                or set(raw["account"]) - {"id", "name", "type", "urlParameterId"}
                or raw.get("onCreditAccount") is not False
                or not isinstance(raw.get("tradeDate"), str)
                or not isinstance(raw.get("date"), str) or not raw["date"].endswith("T00:00:00")):
            return None
        try:
            if date.fromisoformat(raw["date"][:-9]).isoformat() != raw["date"][:-9]:
                return None
        except ValueError:
            return None
        native_id("cash source ID", raw.get("transactionId"), raw.get("id"))
    source_id = str(raw.get("transactionId") or raw.get("id") or "").strip()
    if not source_id or source_id.lower().startswith("intra-day-") or raw.get("intraday") is not False:
        return None
    if raw.get("cancelled") is not False or raw.get("cancelDate") not in (None, ""):
        return None
    if transaction_trade_day(raw) is None:
        return None
    if str(raw.get("status") or "").upper() not in {"", "BOOKED", "COMPLETED", "SETTLED"}:
        return None
    # Inspect raw fields, not permissive numeric normalizers: malformed or zero
    # execution fields must not be mistaken for absent cash-only evidence.
    for field in (
        "orderbook", "orderBookId", "order_book_id", "instrument", "instrumentId",
        "instrumentName", "isin", "ISIN", "volume", "quantity", "volumeFactor",
        "price", "priceInTradedCurrency", "priceInTransactionCurrency",
        "commission", "currencyRate", "noteId", "result", "side",
        "orderId", "order_id", "orderReference", "orderNumber", "tradeId",
        "executionId", "stopLossId", "transactionType",
    ):
        if raw.get(field) not in (None, ""):
            return None
    amount = raw.get("amount")
    if not isinstance(amount, dict) or amount.get("unitType") != "MONETARY":
        return None
    if mixed and set(amount) - {"value", "unit", "unitType", "decimalPrecision"}:
        return None
    value = amount.get("value")
    currency = amount.get("unit")
    if (
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not isfinite(value) or (value <= 0 if deposit else value >= 0)
        or mixed and currency != "SEK"
        or not isinstance(currency, str) or len(currency) != 3
        or not currency.isascii() or not currency.isupper() or not currency.isalpha()
    ):
        return None
    return source_id


class CoreBridgeMixin:
    """MCP bridge lifecycle and tool-call dispatch."""

    def verified_campaign_sell_source(
        self,
        avanza: Any,
        *,
        account_id: str,
        orderbook_id: str,
        transition: dict[str, Any],
        prior_entry: dict[str, Any] | None = None,
        observation: dict | None = None,
    ) -> dict[str, Any]:
        """Bind a post-fill registry transition to one durable native SELL row.

        The proof is constructed by the authenticated bridge, never accepted as
        an MCP argument. Incomplete or provisional raw history cannot rebaseline
        a strategy fingerprint.
        """

        source_id = str(transition.get("source_transaction_id") or "").strip()
        source_at = str(transition.get("source_transaction_at") or "").strip()
        source_antal = transition.get("source_antal")
        if not source_id or source_id.lower().startswith("intra-day-"):
            raise ValueError("Campaign transition requires a durable broker SELL ID.")
        if not source_at or not isinstance(source_antal, (int, float)) or isinstance(source_antal, bool) or source_antal <= 0:
            raise ValueError("Campaign transition requires an exact broker date and positive Antal.")
        if str(transition.get("stop_terminal_cause") or "").strip().upper() != "UNKNOWN":
            raise ValueError("Stop-parent cause is unverified by this broker source; use UNKNOWN.")
        cover = campaign_exposure_anchor(prior_entry) if prior_entry and (prior_entry.get("campaign") or {}).get("baseline_at") else None
        rows, excluded, anchor = self._reviewed_plan_chronology(
            avanza, account_id, orderbook_id, prior_entry, cover_from=cover, observation=observation,
        )
        if len(rows) != 1:
            raise ValueError("MULTI_FILL_TRANSITION_REQUIRED: exactly one intervening SELL is supported.")
        raw = rows[0]
        raw_id = str(raw.get("transactionId") or raw.get("id") or "").strip()
        if raw_id != source_id:
            raise ValueError("Durable broker SELL source ID must match the sole intervening transaction.")
        if transaction_trade_day(raw) <= datetime.fromisoformat(anchor).astimezone(ZoneInfo("Europe/Stockholm")).date():
            raise ValueError("Same-day broker chronology cannot prove pre/post execution order.")
        if (
            transaction_account_id(raw) != account_id
            or transaction_order_book_id(raw) != orderbook_id
            or transaction_side(raw) != "SELL"
            or transaction_trade_date(raw) != source_at
            or abs(transaction_volume(raw)) != float(source_antal)
        ):
            raise ValueError("Broker SELL source does not match the exact account, book, date and Antal.")
        return {
            "transaction_id": source_id, "tenant_session_id": str(self.active_session_id),
            "account_id": account_id, "orderbook_id": orderbook_id,
            "executed_at": source_at, "antal": float(source_antal), "durable": True,
            "chronology_complete": True, "chronology_anchor": anchor,
            "intervening_source_ids": [source_id], "excluded_cash_source_ids": excluded,
            "source_price": transaction_price(raw), "source_amount": transaction_amount(raw),
        }

    def _campaign_stop_evidence(self, scope, inventory):
        """Join every native active row on either side to freshly loaded, exact durable terms."""
        registry = StopLossStrategyRegistry(self.stoploss_strategy_registry_path)
        registry.ensure_writable()
        current = []
        for sid, raw in sorted(inventory.items()):
            if native_account_id(raw) != scope["account_id"] or native_book_id(raw) != scope["orderbook_id"]:
                continue
            entry = registry.lookup(scope["account_id"], sid)
            normalized = stop_loss_mcp_dict(raw)
            fp = stoploss_strategy_fingerprint(normalized)
            if (not entry or any(entry.get(k) != v for k, v in {**scope, **fp}.items())
                or entry.get("source") not in {"MCP_REVIEWED_BACKFILL", "MCP_EDIT", "MCP_SET", "TUI_EDIT", "TUI_SET"}
                or any(native_quantity(utils.nested_value(raw, block, key)) != fp[field] for block, key, field in (
                    ("order", "volume", "volume"), ("order", "price", "order_price"), ("trigger", "value", "trigger_value")))):
                raise ValueError("Native campaign stop differs from its durable reviewed fingerprint.")
            terms = _native_stop_execution_terms(raw, normalized)
            current.append({**scope, "stop_loss_id": sid, "side": fp["side"], "antal": fp["volume"],
                            "recorded_at": entry["recorded_at"], "valid_until": fp["valid_until"],
                            "reviewed_stop_record": entry, "native_source": "AVANZA_ACTIVE_STOP_AND_REGISTRY",
                            "native_execution_terms": terms, "native_row_sha256": evidence_digest({"status": "ACTIVE", **fp, **terms})})
        return current

    _MIGRATION_ORDER_FIELDS = frozenset("""
        orderId order_id id account accountId account_id orderbook orderBook orderBookId orderbookId orderbook_id
        order_book_id instrument type side orderType order_type status state error errors volume price validUntil valid_until
        currency filledVolume executedVolume filledQuantity remainingVolume remainingQuantity totalVolume
    """.split())

    @staticmethod
    def _migration_share_quantity(raw):
        if isinstance(raw, dict) and (raw.keys() - {"value", "unit", "unitType", "decimalPrecision"}
                                     or raw.get("unitType") not in (None, "UNITLESS")
                                     or raw.get("unit") not in (None, "", "st")):
            raise ValueError("Migration order volume requires native share units.")
        return native_quantity(raw)

    def _migration_open_buy(self, avanza, scope):
        """Bind the one regular order from the fresh complete exposure read, before display normalization."""
        account = scope["account_id"]
        payload, _ = self.cached_open_order_items(avanza, account, require_raw=True)
        current = []
        for bucket, raw, group in _native_orders(payload, account, require_funds=True):
            if native_account_id(raw, group) != account or native_book_id(raw) != scope["orderbook_id"]:
                continue
            if any(k not in self._MIGRATION_ORDER_FIELDS and v is not None for k, v in raw.items()):
                raise ValueError("Unsupported native regular BUY terms or execution evidence.")
            status = _native_order_status(raw)
            sides = {str(v).upper() for v in (raw.get("side"), raw.get("type"), raw.get("orderType"), raw.get("order_type"),
                                               {"buyOrders": "BUY", "sellOrders": "SELL"}.get(bucket)) if v not in (None, "")}
            qty, price = self._migration_share_quantity(raw.get("volume")), native_quantity(raw.get("price"))
            sid = native_id("regular order ID", raw.get("orderId"), raw.get("id"), raw.get("order_id"))
            valid = native_id("regular order validity", raw.get("validUntil"), raw.get("valid_until"))
            expiry = date.fromisoformat(valid)
            unit = native_id("regular order currency", raw.get("currency"), utils.nested_value(raw, "price", "unit"),
                             utils.nested_value(raw, "orderbook", "currency"), utils.nested_value(raw, "orderBook", "currency"),
                             utils.nested_value(raw, "instrument", "currency"),
                             utils.nested_value(raw, "instrument", "orderbook", "currency"),
                             utils.nested_value(raw, "instrument", "orderBook", "currency"), required=False)
            if (bucket not in _REGULAR_BUCKETS or status not in _WORKING_ORDER_STATUSES or sides != {"BUY"}
                or qty <= 0 or price <= 0 or sid.lower().startswith("intra-day-")
                or expiry.isoformat() != valid or expiry < datetime.now(ZoneInfo("Europe/Stockholm")).date()
                or unit and not (len(unit) == 3 and unit.isascii() and unit.isalpha() and unit.isupper())
                or isinstance(raw["price"], dict) and (raw["price"].keys() - {"value", "unit", "unitType", "decimalPrecision"}
                                                       or raw["price"].get("unitType") not in (None, "MONETARY"))
                or any(self._migration_share_quantity(raw[k]) != 0 for k in ("filledVolume", "executedVolume", "filledQuantity")
                       if raw.get(k) is not None)
                or any(self._migration_share_quantity(raw[k]) != qty for k in ("remainingVolume", "remainingQuantity", "totalVolume")
                       if raw.get(k) is not None)):
                raise ValueError("Migration requires an unambiguous active, unfilled regular BUY.")
            current.append({**scope, "order_id": sid, "side": "BUY", "status": status, "antal": qty,
                            "price": price, "currency": unit or None, "valid_until": valid, "native_source": "AVANZA_OPEN_ORDERS",
                            "native_row_sha256": evidence_digest(raw)})
        if len(current) != 1:
            raise ValueError("Migration requires exactly one current regular BUY.")
        return current

    def verified_position_review(self, avanza, scope, prior, *, campaign_review=False, split_sale=False, observation=None):
        """Bound a fresh native window to the reviewed holding; never infer no sales from a net delta."""
        book, account = scope["orderbook_id"], scope["account_id"]
        inventory, chronology = {}, {}
        state = self.exact_position_exposure(avanza, account, {book}, require_funds=True, stop_inventory=inventory)[book]
        post = position_strategy_live_fingerprint(state)
        if split_sale and any(state[k] != value for k, value in post.items()):
            raise ValueError("Native split SELL exposure is not exactly representable in the reviewed fingerprint.")
        cover = campaign_exposure_anchor(prior) if (prior.get("campaign") or {}).get("baseline_at") else None
        rows, _, review_anchor = self._reviewed_plan_chronology(
            avanza, account, book, prior, native_evidence=chronology, cover_from=cover, observation=observation,
        )
        anchor = cover or review_anchor
        inventories = None
        if campaign_review:
            checkpoint = (prior["campaign"]["approved_baseline_antal"] if anchor == prior["campaign"]["baseline_at"]
                          else prior["holding"])
            if checkpoint != prior["holding"]:
                raise ValueError("Campaign checkpoint holding conflicts with the reviewed plan.")
            inventories = checkpoint, state["holding"]
        elif split_sale:
            inventories = prior["holding"], state["holding"]
        fills, prior_ids = self._post_review_fills(rows, scope, anchor, inventory=inventories,
                                                  parity_side="SELL" if split_sale else "BUY")
        if split_sale:
            if any(row["side"] != "SELL" for row in fills):
                raise ValueError("A split campaign SELL cannot include an intervening BUY.")
        stop_proof = {}
        if campaign_tracks_stop_rows(prior):
            current = self._campaign_stop_evidence(scope, inventory)
            stops = [r for r in current if r["side"] == "SELL"]
            stop_proof = {"current_buy_stops": [r for r in current if r["side"] == "BUY"], "absent_stops": []}
        elif (prior.get("campaign") is None and prior.get("campaign_history")
            and {r["side"] for r in fills} == {"BUY", "SELL"}):
            # Compare the new calibrated rows to current durable SELL metadata.
            stops, _ = self.mixed_stop_evidence(scope, inventory, [])
        else:
            stops = []
            for sid, raw in sorted(inventory.items()):
                if native_account_id(raw) == account and native_book_id(raw) == book:
                    normalized = stop_loss_mcp_dict(raw)
                    fp = stoploss_strategy_fingerprint(normalized)
                    if fp["side"] == "SELL":
                        terms = _native_stop_execution_terms(raw, normalized)
                        stops.append({"stop_loss_id": sid, "antal": fp["volume"], "reviewed_stop_record": fp,
                                      "native_execution_terms": terms,
                                      "native_row_sha256": evidence_digest({"status": "ACTIVE", **fp, **terms})})
        return {**scope, **stop_proof, "prior_plan_sha256": evidence_digest(prior), "chronology_anchor": anchor,
                **({"intervening_source_ids": sorted(row["transaction_id"] for row in fills)} if split_sale else {}),
                "chronology_complete": True, "native_chronology": chronology,
                "excluded_pre_review_ids": sorted(prior_ids), "fills": fills,
                "sell_count": sum(row["side"] == "SELL" for row in fills),
                "pre_fingerprint": position_strategy_live_fingerprint(prior),
                "post_fingerprint": post, "current_stops": stops}

    def _post_review_fills(self, rows, scope, anchor, *, inventory=None, parity_side="BUY", proven_anchor_rows=None):
        """A date-only group on the checkpoint day needs a complete, one-sided inventory proof."""
        start = datetime.fromisoformat(anchor)
        stockholm = ZoneInfo("Europe/Stockholm")
        anchor_day = start.astimezone(stockholm).date()
        dated = []
        timed_anchor_day = False
        earlier_anchor_day = False
        fills = []
        prior_ids = []
        for raw in rows:
            stamp = raw.get("tradeDate")
            if not isinstance(stamp, str):
                raise ValueError("A native execution lacks an unambiguous broker tradeDate.")
            if len(stamp) == 10:
                day = date.fromisoformat(stamp)
                if day == anchor_day:
                    if proven_anchor_rows is not None:
                        sid = native_id("transaction ID", raw.get("transactionId"), raw.get("id"))
                        side = raw.get("type")
                        if proven_anchor_rows and proven_anchor_rows.get(sid) != (side, evidence_digest(raw)):
                            raise ValueError("Date-only baseline-day execution lacks its original native parity proof.")
                        # The registry proves a new group against both the frozen and latest inventories.
                        row = self._verified_fill(raw, anchor, scope, mixed=True, anchor_day_side=side)
                        if proven_anchor_rows:
                            row["chronology_basis"] = f"COMPLETE_{side}_INVENTORY_PARITY"
                        fills.append(row)
                        continue
                    if inventory is None or raw.get("type") != parity_side or stamp != anchor_day.isoformat():
                        raise ValueError("Date-only execution on the review day cannot establish pre/post order.")
                    dated.append(raw)
                    continue
                earlier = day < anchor_day
            else:
                executed = native_trade_datetime(stamp)
                if executed.astimezone(stockholm).date() == anchor_day:
                    timed_anchor_day = True
                    earlier_anchor_day |= executed <= start
                if executed == start:
                    raise ValueError("Ambiguous execution timestamp at the position review boundary.")
                earlier = executed < start
            if earlier:
                prior_ids.append(native_id("transaction ID", raw.get("transactionId"), raw.get("id")))
            else:
                fills.append(self._verified_fill(raw, anchor, scope, mixed=True))
        if earlier_anchor_day and proven_anchor_rows == {} and any(r["executed_at"] == anchor_day.isoformat() for r in fills):
            raise ValueError("Date-only baseline-day inference cannot overlap a pre-review execution.")
        if dated:
            if (earlier_anchor_day or (parity_side == "BUY" and timed_anchor_day)
                or any(row["side"] != parity_side for row in fills)):
                raise ValueError("Anchor-day inference requires the complete date-only group and no opposing executions.")
            for raw in dated:
                row = self._verified_fill(raw, anchor, scope, mixed=True, anchor_day_side=parity_side)
                row["chronology_basis"] = f"COMPLETE_{parity_side}_INVENTORY_PARITY"
                fills.append(row)
            held, live = (Decimal(str(q)) for q in inventory)
            if held <= 0 or held + sum(Decimal(str(r["signed_antal"])) for r in fills) != live:
                raise ValueError("All anchor-day and later executions must explain the exact holding delta.")
        fills.sort(key=lambda r: (r["executed_at"], r["transaction_id"]))
        return fills, prior_ids

    def _reviewed_plan_chronology(
        self, avanza, account_id, orderbook_id, prior_entry, *, native_evidence=None, from_campaign=False,
        cover_from=None, observation=None,
    ) -> tuple[list[dict[str, Any]], list[str], str]:
        """Read the complete native window covering the plan's prior broker snapshot."""
        bounded = native_evidence is not None

        tenant = self.tenant_session_by_id(str(self.active_session_id or ""))
        if not any(str(account.get("id")) == account_id for account in tenant.accounts):
            raise ValueError("Account does not belong to the authenticated tenant session.")

        existing = (
            prior_entry
            if prior_entry is not None
            else self.position_strategy_registry.lookup(account_id, orderbook_id)
        )
        if not isinstance(existing, dict):
            raise ValueError("Campaign transition requires an existing reviewed plan.")
        if str(existing.get("tenant_session_id") or "") != str(self.active_session_id):
            raise ValueError("Existing campaign tenant does not match the authenticated tenant.")
        if str(existing.get("source") or "") != "MCP_REVIEWED_CLEAN_SHEET":
            raise ValueError("Existing campaign has no authenticated MCP review origin.")
        recorded_at = str(existing.get("updated_at") or "").strip()
        try:
            recorded_datetime = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("Existing campaign has no system-recorded review anchor.") from exc
        if recorded_datetime.tzinfo is None:
            raise ValueError("Existing campaign review anchor must be timezone-aware.")
        scan_anchor = recorded_datetime
        supplied_snapshot_at = existing.get("source_snapshot_at")
        if supplied_snapshot_at:
            try:
                snapshot_datetime = datetime.fromisoformat(
                    str(supplied_snapshot_at).replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise ValueError("Prior source snapshot time is not parseable.") from exc
            if snapshot_datetime.tzinfo is None or snapshot_datetime > recorded_datetime:
                raise ValueError("Prior source snapshot is not a valid review anchor.")
            # The caller-supplied time may widen the scan, never narrow it.
            scan_anchor = min(scan_anchor, snapshot_datetime)
        stockholm = ZoneInfo("Europe/Stockholm")
        # Legacy plans did not store the bridge's pre-write broker capture time.
        # Include the entire preceding broker-local day so a midnight crossing
        # between capture and registry write cannot hide an offsetting fill.
        anchor_day = min(
            scan_anchor.astimezone(stockholm).date(),
            recorded_datetime.astimezone(stockholm).date() - timedelta(days=1),
        )
        if cover_from is not None:
            anchor_day = min(anchor_day, datetime.fromisoformat(cover_from).astimezone(stockholm).date())
        if from_campaign:
            anchor_day = campaign_replay_window_start(existing)
        max_elements = 10000
        end_day = datetime.now(stockholm).date() if bounded else None
        types = ["BUY", "SELL", "DIVIDEND", "WITHDRAW", "DEPOSIT", "UNKNOWN"]
        if observation is not None:
            # The receipt may already be stale by the time network/processing
            # returns. Never push the verified boundary past the native request.
            observation.setdefault("_native_transactions_observed_at", datetime.now(timezone.utc).isoformat())
        payload = avanza.get_transactions_details(
            transaction_details_types=parse_transaction_types(types),
            transactions_from=anchor_day,
            transactions_to=end_day,
            isin=None,
            max_elements=max_elements,
        )
        safe_payload = payload_to_json_safe(payload)
        if bounded:
            if not isinstance(safe_payload, dict) or not isinstance(safe_payload.get("transactions"), list):
                raise ValueError("An exact bounded read requires native transaction filter and count evidence.")
            actual_filter = safe_payload.get("transactionsFilter")
            count = safe_payload.get("transactionsAfterFiltering")
            required_filter = {"accountIds", "transactionTypes", "isin", "dateRange", "includeCancelled", "includeClosedAccounts"}
            if (not isinstance(actual_filter, dict) or set(actual_filter) != required_filter
                    or actual_filter["accountIds"] is not None or actual_filter["isin"] is not None
                    or actual_filter["includeCancelled"] is not False or actual_filter["includeClosedAccounts"] is not False
                    or not isinstance(actual_filter["transactionTypes"], list)
                    or not all(isinstance(t, str) for t in actual_filter["transactionTypes"])
                    or sorted(actual_filter["transactionTypes"]) != sorted(types)
                    or actual_filter["dateRange"] != {"from": anchor_day.isoformat(), "to": end_day.isoformat()}
                    or type(count) is not int or count != len(safe_payload["transactions"])):
                raise ValueError("Native transaction filters or full unfiltered result count do not match the request.")
            native_evidence.update({"date_range": dict(actual_filter["dateRange"]), "excluded_cash_hashes": {}})
        if isinstance(safe_payload, dict):
            if bounded:
                supported = {"transactions", "items", "firstTransactionDate", "hasMore", "nextPage", "nextCursor",
                             "totalCount", "totalElements", "error", "errors", "transactionsFilter", "transactionsAfterFiltering"}
                if (set(safe_payload) - supported or safe_payload.get("error") or safe_payload.get("errors")
                        or "transactions" in safe_payload and "items" in safe_payload):
                    raise ValueError("Unavailable or ambiguous native transaction collection.")
            raw_collection = safe_payload.get("transactions", safe_payload.get("items"))
            if not isinstance(raw_collection, list):
                raise ValueError("Native transaction chronology has no raw item collection.")
            if "hasMore" in safe_payload and safe_payload["hasMore"] is not False:
                raise ValueError("Complete intervening BUY/SELL chronology is paginated or ambiguous.")
            if safe_payload.get("nextPage") not in (None, "", False) or safe_payload.get("nextCursor") not in (None, "", False):
                raise ValueError("Complete intervening BUY/SELL chronology is paginated.")
            for total_key in ("totalCount", "totalElements"):
                if total_key not in safe_payload:
                    continue
                if isinstance(safe_payload[total_key], bool):
                    raise ValueError("Native transaction total is ambiguous.")
                try:
                    total_rows = int(safe_payload[total_key])
                    if bounded and str(total_rows) != str(safe_payload[total_key]):
                        raise ValueError("Invalid native transaction total.")
                except (TypeError, ValueError) as exc:
                    raise ValueError("Native transaction total is ambiguous.") from exc
                if total_rows != len(raw_collection):
                    raise ValueError("Complete intervening BUY/SELL chronology is truncated.")
        elif isinstance(safe_payload, list):
            raw_collection = safe_payload
        else:
            raise ValueError("Native transaction chronology payload is unavailable.")
        raw_items, _first_date = transactions_items(safe_payload)
        if len(raw_items) != len(raw_collection):
            raise ValueError("Native transaction chronology contains unparseable rows.")
        if len(raw_items) >= max_elements:
            raise ValueError("Complete intervening BUY/SELL chronology is truncated.")
        intervening: list[dict[str, Any]] = []
        excluded_cash_source_ids: list[str] = []
        seen_ids = set()
        dividend_pairs = {}
        for raw in raw_items:
            raw_account = native_account_id(raw) if bounded else transaction_account_id(raw)
            if not raw_account:
                raise ValueError("Broker chronology contains a transaction without exact account ID.")
            if raw_account != account_id:
                continue
            if bounded:
                source_id = native_id("transaction ID", raw.get("transactionId"), raw.get("id"))
                if source_id in seen_ids:
                    raise ValueError("Duplicate native source ID in account chronology.")
                seen_ids.add(source_id)
            raw_book = native_book_id(raw, required=False) if bounded else transaction_order_book_id(raw)
            if not raw_book:
                cash_source_id = _reviewed_cash_source_id(raw, mixed=bounded)
                if cash_source_id is not None:
                    if bounded:
                        if not anchor_day <= date.fromisoformat(raw["tradeDate"]) <= end_day:
                            raise ValueError("Native cash date outside the verified window.")
                        native_evidence["excluded_cash_hashes"][cash_source_id] = evidence_digest(raw)
                    excluded_cash_source_ids.append(cash_source_id)
                    continue
                raise ValueError("Broker chronology contains a same-account transaction without orderbook ID.")
            if raw_book != orderbook_id:
                continue
            trade_day = transaction_trade_day(raw)
            if trade_day is None:
                raise ValueError("Broker chronology contains an unparseable same-book trade date.")
            # A dividend can be paid inside the window with an earlier ex-date.
            if dividend_kind := _cash_dividend_or_tax(raw):
                if not isinstance(raw.get("tradeDate"), str) or not isinstance(raw.get("date"), str):
                    raise ValueError("Dividend requires ex-date and payment date.")
                ex_day = datetime.fromisoformat(raw["tradeDate"]).date()
                payment_day = datetime.fromisoformat(raw["date"]).date()
                if bounded and (ex_day > payment_day or not anchor_day <= payment_day <= end_day):
                    raise ValueError("Dividend outside the complete native window.")
                cash_id = native_id("dividend ID", raw.get("transactionId"), raw.get("id"))
                if cash_id.lower().startswith("intra-day-"):
                    raise ValueError("Dividend lacks a durable transaction ID.")
                if bounded:
                    native_evidence["excluded_cash_hashes"][cash_id] = evidence_digest(raw)
                excluded_cash_source_ids.append(cash_id)
                pair = dividend_pairs.setdefault((ex_day, payment_day, raw["amount"]["unit"]), {})
                pair[dividend_kind] = pair.get(dividend_kind, 0) + 1
                continue
            if bounded and not anchor_day <= trade_day <= end_day:
                raise ValueError("Unexpected same-book execution outside the complete native window.")
            if trade_day < anchor_day:
                continue
            if transaction_side(raw) not in {"BUY", "SELL"}:
                raise ValueError("Broker chronology contains an unclassified same-book execution.")
            raw_id = str(raw.get("transactionId") or raw.get("id") or "").strip()
            raw_status = str(raw.get("status") or "").strip().upper()
            if not raw_id or raw_id.lower().startswith("intra-day-") or raw.get("intraday") is True:
                raise ValueError("Intervening broker execution lacks a durable transaction ID.")
            if raw_status and raw_status not in {"FILLED", "EXECUTED", "SETTLED", "BOOKED", "COMPLETED"}:
                raise ValueError("Intervening broker row lacks confirmed execution status.")
            if (
                transaction_volume(raw) == 0
                or not transaction_price(raw)
                or not transaction_amount(raw)
            ):
                raise ValueError("Intervening broker row lacks execution economics.")
            intervening.append(raw)
        for pair in dividend_pairs.values():
            if "FOREIGN_TAX" in pair and pair != {"DIVIDEND": 1, "FOREIGN_TAX": 1}:
                raise ValueError("Missing or ambiguous paired dividend for withholding tax.")
        return intervening, excluded_cash_source_ids, recorded_at

    def _verified_fill(self, raw, anchor, scope, *, mixed=False, anchor_day_side=None):
        side = raw.get("type")
        allowed = {"BUY", "SELL"} if mixed else {"SELL"}
        if side not in allowed or any(raw.get(key) not in (None, "", side) for key in ("side", "transactionType")):
            raise ValueError("Contradictory or unsupported native execution side.")
        if (any(key in raw and raw[key] is not False for key in ("cancelled", "canceled", "intraday"))
                or raw.get("cancelDate") not in (None, "")
                or not str(raw.get("status") or "").strip() and not (
                    raw.get("intraday") is False and raw.get("cancelled") is False)):
            raise ValueError("Native execution is cancelled, provisional, or lacks confirmed posting evidence.")
        executed_at = transaction_trade_date(raw)
        if mixed and not raw.get("tradeDate"):
            raise ValueError("Mixed reconciliation requires a native tradeDate; booking time cannot substitute.")
        if mixed and len(executed_at) > 10:
            if datetime.fromisoformat(executed_at).tzinfo is None:
                # Preserve the exact native spelling of already-aware timestamps so
                # immutable historical proofs still replay (e.g. Z, millisecond precision).
                executed_at = native_trade_datetime(executed_at).isoformat()
        if len(executed_at) == 10:
            broker_day = date.fromisoformat(executed_at)
            prior_day = datetime.fromisoformat(anchor).astimezone(ZoneInfo("Europe/Stockholm")).date()
            if broker_day < prior_day or broker_day == prior_day and anchor_day_side != side:
                raise ValueError("Same-day date-only execution cannot prove execution after the plan review.")
        amount = native_quantity(raw.get("amount"))
        price_field = "priceInTransactionCurrency" if raw.get("priceInTransactionCurrency") is not None else "priceInTradedCurrency"
        price = native_quantity(raw.get(price_field))
        signed = native_quantity(raw.get("volume"))
        if mixed:
            quantity = raw["volume"]
            if (not isinstance(quantity, dict) or quantity.get("unitType") != "UNITLESS"
                    or quantity.get("unit") != "" or raw.get("onCreditAccount") is not False):
                raise ValueError("Mixed execution lacks native share units or has ambiguous credit scope.")
            for key in ("amount", price_field):
                money = raw[key]
                unit = money.get("unit") if isinstance(money, dict) else None
                if (not isinstance(unit, str) or not unit.isascii() or not unit.isalpha()
                        or len(unit) != 3 or unit.upper() != unit
                        or money.get("unitType") != "MONETARY"):
                    raise ValueError("Mixed execution lacks native monetary unit evidence.")
        if (price <= 0 or signed == 0 or (amount >= 0 if side == "BUY" else amount <= 0)
                or mixed and ((signed > 0) != (side == "BUY"))):
            raise ValueError("Native execution side, signed quantity or monetary economics are contradictory.")
        return {
            **scope, "transaction_id": native_id("transaction ID", raw.get("transactionId"), raw.get("id")),
            "executed_at": executed_at, "antal": abs(signed), "side": side, "durable": True,
            "chronology_complete": True, "chronology_anchor": anchor, "source_price": price, "source_amount": abs(amount),
            "source_price_currency": utils.nested_value(raw, price_field, "unit") or None,
            "source_amount_currency": utils.nested_value(raw, "amount", "unit") or None,
            "native_source": "AVANZA_TRANSACTIONS_DETAILS", "native_row_sha256": evidence_digest(raw),
            **({"signed_antal": signed, "signed_amount": amount} if mixed else {}),
        }

    def _verified_final_sells(self, avanza, account_id, orderbook_id, prior, final_sells):
        """Verify every declared final fill without accepting client-supplied proofs."""
        if not isinstance(final_sells, list) or not final_sells:
            raise ValueError("final_sells must name every final SELL.")
        requested = {}
        for item in final_sells:
            if not isinstance(item, dict) or set(item) != {"source_transaction_id", "source_transaction_at", "source_antal"}:
                raise ValueError("Each final SELL needs exactly its native ID, date and Antal.")
            source_id = item["source_transaction_id"]
            if not isinstance(source_id, str) or not source_id.strip() or source_id in requested:
                raise ValueError("Final SELL transaction IDs must be unique nonblank strings.")
            if type(item["source_antal"]) not in (int, float):
                raise ValueError("Final SELL source_antal must be a positive number.")
            requested[source_id] = (item["source_transaction_at"], native_quantity(item["source_antal"]))
        chronology = {}
        rows, excluded, anchor = self._reviewed_plan_chronology(
            avanza, account_id, orderbook_id, prior, native_evidence=chronology,
        )
        verified = []
        seen = set()
        scope = {"tenant_session_id": self.active_session_id, "account_id": account_id, "orderbook_id": orderbook_id}
        for raw in rows:
            proof = self._verified_fill(raw, anchor, scope, mixed=True)
            source_id = proof["transaction_id"]
            if proof["side"] != "SELL" or source_id not in requested or source_id in seen:
                raise ValueError("Intervening chronology must match exactly the named durable final SELLs.")
            if requested[source_id] != (proof["executed_at"], proof["antal"]):
                raise ValueError("Final SELL economics must match the native execution date and positive Antal.")
            seen.add(source_id)
            verified.append({**proof, "native_chronology": chronology, "excluded_cash_source_ids": sorted(excluded)})
        if seen != requested.keys():
            raise ValueError("Missing or incomplete durable final SELL chronology.")
        # A stable canonical list binds the exact set, not provider row order.
        verified.sort(key=lambda proof: (proof["executed_at"], proof["transaction_id"]))
        ids = [row["transaction_id"] for row in verified]
        for row in verified:
            row["intervening_source_ids"] = ids
        return verified

    def ensure_mcp_bridge_health(self) -> None:
        if self.mcp_server is None:
            return

        # If the bridge thread died, restart transparently.
        if self.mcp_thread is None or not self.mcp_thread.is_alive():
            self.record_event("mcp", "bridge_thread_dead", {"action": "restart"})
            self.write_mcp_log("[yellow]MCP bridge thread stopped; restarting.[/yellow]")
            self.stop_mcp_bridge(announce=False)
            try:
                self.start_mcp_bridge()
                self.update_mode_toggles()
            except Exception as exc:
                self.record_event("mcp", "bridge_restart_failed", {"error": str(exc)})
                self.write_mcp_log(f"[red]MCP bridge restart failed:[/red] {exc}")
            return

        # If the session file was removed or became stale, restore it.
        try:
            host, port = self.mcp_server.server_address
            expected_url = f"http://{host}:{port}"
            session = load_mcp_session(config.MCP_SESSION_FILE)
            token = str(session.get("token", ""))
            read_write = bool(session.get("read_write", False))
            if session.get("url") != expected_url or token != (self.mcp_token or "") or read_write != self.mcp_write_enabled:
                self.update_mcp_session_file()
        except Exception:
            self.update_mcp_session_file()

    def mcp_stock_marker_for_call(self, arguments: dict[str, Any]) -> str:
        marker = mcp_stock_marker(arguments)
        if marker and not marker.startswith("OB "):
            return marker

        order_book_id = str(arguments.get("order_book_id", "")).strip()
        if order_book_id:
            return self.stock_name_for_order_book(order_book_id) or f"OB {order_book_id}"

        stop_loss_id = str(arguments.get("stop_loss_id", "")).strip()
        if stop_loss_id:
            for item in self.latest_stoploss_items:
                if str(item.get("id", "")).strip() == stop_loss_id:
                    return order_stock_name(item) or marker

        order_id = str(arguments.get("order_id", "")).strip()
        if order_id:
            for item in self.latest_open_order_items:
                current = str(item.get("id", "") or item.get("orderId", "")).strip()
                if current == order_id:
                    return order_stock_name(item) or marker
        return marker

    def mcp_status_payload(self, *, account_id: str | None = None) -> dict[str, Any]:
        target_account_id = str(account_id or self.selected_account_id or "").strip()
        account = self.account_by_id(target_account_id) if target_account_id else None
        if account_id and account is None:
            raise ValueError("Account does not belong to the requested login session.")
        live_authorized = self.account_live_trading_authorized(target_account_id)
        authorization = self.live_authorization_status()
        authorization.update({
            "selected_account_id": target_account_id or None,
            "selected_account_name": account_display_name(account) if account else None,
            "live_trading": live_authorized,
        })
        catalog = mcp_tools_catalog()
        available_tools = sorted(
            tool.get("name", "")
            for tool in catalog
            if isinstance(tool, dict) and tool.get("name")
        )
        catalog_by_name = {
            str(tool.get("name")): tool
            for tool in catalog
            if isinstance(tool, dict) and tool.get("name")
        }
        transaction_properties = (
            catalog_by_name.get("avanza_transactions", {})
            .get("inputSchema", {})
            .get("properties", {})
        )
        position_strategy_item_properties = (
            catalog_by_name.get("avanza_position_strategy_register_batch", {})
            .get("inputSchema", {})
            .get("properties", {})
            .get("items", {})
            .get("items", {})
            .get("properties", {})
        )
        stop_metadata_tools = (
            "avanza_stoploss_set",
            "avanza_stoploss_set_batch",
            "avanza_stoploss_edit",
            "avanza_stoploss_delete",
        )
        def stop_schema_properties(tool: str) -> dict[str, Any]:
            properties = catalog_by_name.get(tool, {}).get("inputSchema", {}).get("properties", {})
            if tool == "avanza_stoploss_set_batch":
                return properties.get("items", {}).get("items", {}).get("properties", {})
            return properties

        live_stop_metadata_enforced = all(
            "strategy_intent" in stop_schema_properties(tool)
            and "strategy_reason" in stop_schema_properties(tool)
            for tool in stop_metadata_tools
        )
        sessions = [
            {
                "session_id": context.session_id,
                "label": context.label,
                "active": context.session_id == self.active_session_id,
                "authorized_account_ids": [row["account_id"] for row in authorization["authorized_accounts"]
                                           if row["tenant_session_id"] == context.session_id],
                "accounts_loaded": len(context.accounts),
                "selected_account_id": context.selected_account_id,
                "selected_account_name": (
                    account_display_name(next((a for a in context.accounts if str(a.get("id", "")) == str(context.selected_account_id or "")), {}))
                    if context.selected_account_id
                    else None
                ),
                "auth_valid": bool(context.auth_valid),
                "auth_error": str(context.auth_error or ""),
            }
            for context in self.tenant_sessions.values()
        ]
        return {
            "ok": True,
            "app_version": APP_VERSION,
            "mcp_contract_revision": MCP_CONTRACT_REVISION,
            "enabled": self.mcp_server is not None,
            "mcp_enabled": self.mcp_server is not None,
            "read_write": self.mcp_write_enabled,
            "read_write_enabled": self.mcp_write_enabled,
            "paper_supported": True,
            "paper_trading_enabled": self.paper_mode_enabled,
            "live_trading_allowed_for_this_session": live_authorized,
            "live_trading_allowed_for_account": live_authorized,
            "live_authorization": authorization,
            "authorization_scope": "ACCOUNT",
            "selected_account_id": target_account_id or None,
            "selected_account_name": account_display_name(account) if isinstance(account, dict) else None,
            "account_type": str(account.get("type", "") or "") if isinstance(account, dict) else None,
            "accounts_loaded": len(self.accounts),
            "poll_interval_seconds": LIVE_REFRESH_SECONDS,
            "available_tools": available_tools,
            "contract_features": {
                "account_live_authorization": True,
                "tenant_session_scope": "tenant_session_id" in transaction_properties,
                "transactions_include_raw": "include_raw" in transaction_properties,
                "live_stop_strategy_metadata": live_stop_metadata_enforced,
                "position_strategy_exception_preserve": (
                    "preserve_audit_exception_fingerprint"
                    in position_strategy_item_properties
                ),
                "position_strategy_protection_classification": (
                    "protection_classification"
                    in position_strategy_item_properties
                    and "protection_reason" in position_strategy_item_properties
                ),
                "position_strategy_typed_no_stop_evidence": (
                    "no_stop_exception_evidence"
                    in position_strategy_item_properties
                ),
                "position_strategy_non_stop_eligible_evidence": (
                    "non_stop_eligible_evidence"
                    in position_strategy_item_properties
                ),
                "position_strategy_exact_protection_target": (
                    "protection_target_antal"
                    in position_strategy_item_properties
                    and "retained_core_antal" in position_strategy_item_properties
                ),
                "position_strategy_pending_protection": "pending_protection" in position_strategy_item_properties,
                "position_strategy_retire": "avanza_position_strategy_retire" in catalog_by_name,
                "position_campaign_baseline_register": "avanza_position_campaign_baseline_register" in catalog_by_name,
                "position_strategy_reconcile_pending": "avanza_position_strategy_reconcile_pending" in catalog_by_name,
                "position_strategy_complete_pending": "avanza_position_strategy_complete_pending" in catalog_by_name,
                "position_strategy_reconcile_campaign": "avanza_position_strategy_reconcile_campaign" in catalog_by_name,
            },
            "can_read_quotes": True,
            "can_place_paper_orders": True,
            "can_place_live_orders": bool(not self.paper_mode_enabled and self.mcp_write_enabled and live_authorized),
            "can_cancel_live_orders": bool(not self.paper_mode_enabled and self.mcp_write_enabled and live_authorized),
            "active_session_id": self.active_session_id,
            "sessions_loaded": len(self.tenant_sessions),
            "sessions": sessions,
            "warning": (
                "Live mutation tools are enabled for this account. Use with extreme caution."
                if (not self.paper_mode_enabled and self.mcp_write_enabled and live_authorized)
                else "MCP R/W is enabled but live mutation is blocked by paper mode or missing account authorization."
                if self.mcp_write_enabled
                else ""
            ),
            "paper_session_file": str(self.paper_session_path),
            "stoploss_strategy_registry": self.stoploss_strategy_registry.health(),
            "position_strategy_registry": self.position_strategy_registry.health(),
            "update_available": self.update_status_outdated,
            "latest_version": self.update_status_latest or APP_VERSION,
        }

    def tenant_sessions_payload(self) -> dict[str, Any]:
        sessions: list[dict[str, Any]] = []
        for context in self.tenant_sessions.values():
            active_account = next(
                (item for item in context.accounts if str(item.get("id", "")) == str(context.selected_account_id or "")),
                None,
            )
            sessions.append(
                {
                    "session_id": context.session_id,
                    "label": context.label,
                    "color": context.color,
                    "active": context.session_id == self.active_session_id,
                    "accounts_loaded": len(context.accounts),
                    "selected_account_id": context.selected_account_id,
                    "selected_account_name": account_display_name(active_account or {}) if active_account else None,
                    "authorized_account_ids": [str(account.get("id")) for account in context.accounts
                                               if self.account_live_trading_authorized(str(account.get("id")), tenant_session_id=context.session_id)],
                    "auth_valid": bool(context.auth_valid),
                    "auth_error": str(context.auth_error or ""),
                }
            )
        return {
            "active_session_id": self.active_session_id,
            "sessions_loaded": len(self.tenant_sessions),
            "sessions": sessions,
        }

    def resolve_session_id_for_mcp(self, tool: str, arguments: dict[str, Any]) -> str | None:
        requested_session_id = str(arguments.get("tenant_session_id") or "").strip()
        # Paper-ledger tools reserve session_id for paper strategy grouping.
        if not requested_session_id and tool not in PAPER_SESSION_ID_TOOLS:
            requested_session_id = str(arguments.get("session_id") or "").strip()
        requested_account_id = str(arguments.get("account_id") or "").strip()
        if requested_session_id:
            context = self.tenant_session_by_id(requested_session_id)
            if (tool in mcp_server.REVIEW_ACCOUNT_TOOLS and "account_id" in arguments
                    and not any(str(row.get("id")) == requested_account_id for row in context.accounts)):
                raise ValueError("Account does not belong to the authenticated tenant session.")
            return requested_session_id
        if requested_account_id:
            matching_sessions = [
                context.session_id
                for context in self.tenant_sessions.values()
                if any(str(account.get("id")) == requested_account_id for account in context.accounts)
            ]
            if len(matching_sessions) > 1:
                raise ValueError("Account appears in multiple sessions; supply tenant_session_id explicitly.")
            match = self.tenant_session_for_account(requested_account_id)
            if match is not None:
                return match.session_id
        return self.active_session_id

    def stoploss_readback_match(
        self,
        avanza: Any,
        preview: dict[str, Any],
        result: Any | None = None,
    ) -> dict[str, Any] | None:
        account_id = str(preview.get("account_id") or "")
        orderbook_id = str(preview.get("order_book_id") or "")
        order_event = preview.get("stop_loss_order_event") if isinstance(preview.get("stop_loss_order_event"), dict) else {}
        side = str(order_event.get("type") or "")
        result_id = first_nested_text_for_keys(
            result,
            {"stoplossOrderId", "stopLossOrderId", "stop_loss_id", "stopLossId", "id"},
        )
        try:
            items = self.filtered_stoploss_items(
                avanza,
                account_id,
                orderbook_id=orderbook_id,
                side=side,
                refresh=True,
            )
        except Exception:
            return None
        if result_id:
            for item in items:
                if str(item.get("id") or "") == result_id:
                    return self.stoploss_mcp_row(item)
        exact_matches: list[dict[str, Any]] = []
        for item in items:
            row = self.stoploss_mcp_row(item)
            expected = stoploss_strategy_fingerprint(
                stoploss_row_from_preview(
                    str(row.get("stop_loss_id") or ""),
                    preview,
                )
            )
            actual = stoploss_strategy_fingerprint(row)
            if expected == actual:
                exact_matches.append(row)
        return exact_matches[0] if len(exact_matches) == 1 else None

    def stoploss_mutation_response(
        self,
        *,
        dry_run: bool,
        action: str,
        preview: dict[str, Any],
        result: Any | None = None,
        warnings: list[str] | None = None,
        deleted_stop_loss_id: str = "",
        deprecated_alias: bool = False,
    ) -> dict[str, Any]:
        effective_warnings = list(warnings or [])
        row = None if dry_run else self.stoploss_readback_match(self.require_connection(), preview, result)
        strategy_metadata_error = ""
        if not dry_run:
            if row is None:
                strategy_metadata_error = (
                    "Exact live stop-loss readback was unavailable or ambiguous; "
                    "strategy metadata was not persisted."
                )
                effective_warnings.append(strategy_metadata_error)
            else:
                try:
                    self.persist_stoploss_strategy_from_preview(
                        preview,
                        row,
                        source=f"MCP_{action.upper()}",
                    )
                    row = self.enrich_stoploss_strategy_row(row)
                except Exception as exc:
                    strategy_metadata_error = str(exc)
                    effective_warnings.append(
                        "The broker stop exists, but local strategy metadata "
                        f"could not be persisted: {exc}"
                    )
        order_event = preview.get("stop_loss_order_event") if isinstance(preview.get("stop_loss_order_event"), dict) else {}
        trigger = preview.get("stop_loss_trigger") if isinstance(preview.get("stop_loss_trigger"), dict) else {}
        payload: dict[str, Any] = {
            "dry_run": dry_run,
            "action": action,
            "request": preview,
            "stop_loss_id": (row or {}).get("stop_loss_id") or first_nested_text_for_keys(result, {"stoplossOrderId", "stopLossOrderId", "stop_loss_id", "stopLossId", "id"}) or deleted_stop_loss_id or None,
            "status": (row or {}).get("status"),
            "account_id": preview.get("account_id"),
            "orderbook_id": preview.get("order_book_id"),
            "stock": (row or {}).get("stock"),
            "side": normalize_order_side(order_event.get("type")),
            "volume": utils.scalar_number(order_event.get("volume")),
            "trigger_type": trigger.get("type"),
            "trigger_value": utils.scalar_number(trigger.get("value")),
            "trigger_value_type": trigger.get("value_type"),
            "order_price": utils.scalar_number(order_event.get("price")),
            "order_price_type": order_event.get("price_type"),
            "currency": preview.get("currency"),
            "valid_until": trigger.get("valid_until"),
            "order_valid_days": order_event.get("valid_days"),
            "readback": row,
            "strategy_intent": preview.get("strategy_intent"),
            "strategy_reason": preview.get("strategy_reason"),
            "strategy_metadata_status": (
                (row or {}).get("strategy_metadata_status")
                if row
                else "NOT_RECORDED"
                if not dry_run
                else "DRY_RUN"
            ),
        }
        if effective_warnings:
            payload["warnings"] = effective_warnings
        if strategy_metadata_error:
            payload["strategy_metadata_error"] = strategy_metadata_error
        if not dry_run:
            payload["metadata_persisted"] = (
                payload["strategy_metadata_status"] == "RECORDED"
            )
            payload["ok"] = bool(payload["metadata_persisted"])
        if result is not None:
            payload["result"] = result
        if deleted_stop_loss_id:
            payload["deleted_stop_loss_id"] = deleted_stop_loss_id
        if deprecated_alias:
            payload["warning"] = "avanza_stoploss_replace is deprecated; use avanza_stoploss_edit."
        return payload

    def update_mcp_session_file(self) -> None:
        if self.mcp_server is None or self.mcp_token is None:
            return
        host, port = self.mcp_server.server_address
        write_mcp_session_file(
            config.MCP_SESSION_FILE,
            mcp_session_payload(str(host), int(port), self.mcp_token, self.mcp_write_enabled),
        )

    def start_mcp_bridge(self) -> None:
        self.require_connection()
        if self.mcp_server is not None:
            return
        self.mcp_token = secrets.token_urlsafe(24)
        server = mcp_server.AvanzaMcpHttpServer(("127.0.0.1", 0), AvanzaMcpRequestHandler, self, self.mcp_token)
        self.mcp_server = server
        self.mcp_thread = threading.Thread(target=server.serve_forever, name="avanza-mcp-bridge", daemon=True)
        self.mcp_thread.start()
        self.update_mcp_session_file()
        host, port = server.server_address
        self.write_mcp_log(f"[green]MCP enabled[/green] at http://{host}:{port}.")
        self.write_mcp_log(f"Proxy command: python {config.SHIM_SCRIPT_NAME} mcp")

    def stop_mcp_bridge(self, announce: bool = True, wait: bool = True) -> None:
        if self.mcp_server is None:
            remove_mcp_session_file()
            return
        server = self.mcp_server
        thread = self.mcp_thread
        self.mcp_server = None
        self.mcp_thread = None
        self.mcp_token = None
        remove_mcp_session_file()

        def shutdown_server() -> None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
            if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=0.5 if wait else 0.05)

        if wait:
            shutdown_server()
        else:
            threading.Thread(target=shutdown_server, daemon=True, name="avanza-mcp-bridge-shutdown").start()

        if announce:
            self.write_mcp_log("[yellow]MCP disabled.[/yellow]")

    def require_mcp_write(self, confirmed: bool, *, account_id: str) -> None:
        if not confirmed:
            return
        if not self.mcp_write_enabled:
            raise PermissionError("TUI MCP mode is read-only. Enable R/W in the TUI for live mutations.")
        if not self.account_live_trading_authorized(account_id):
            raise PermissionError(
                "Live trading is blocked for this account. Explicitly authorize the exact account first."
            )
        if self.paper_mode_enabled:
            raise PermissionError("Disable paper mode before making live Avanza mutations.")

    def require_mcp_metadata_write(self, confirmed: bool) -> None:
        if confirmed and not self.mcp_write_enabled:
            raise PermissionError(
                "TUI MCP mode is read-only. Enable R/W to change local strategy metadata."
            )

    def courtage_class_snapshot(self, avanza: Any, account_id: str) -> dict[str, Any]:
        if not account_id:
            raise ValueError("account_id is required.")
        overview = avanza.get_overview()
        if not isinstance(overview, dict):
            raise ValueError("Avanza account overview is unavailable.")
        account = next(
            (item for item in account_rows_from_overview(overview) if str(item.get("id")) == account_id),
            None,
        )
        if account is None:
            raise ValueError(f"Account {account_id} is not visible in the selected tenant session.")
        snapshot = courtage.read_courtage_class(avanza)
        account_class = str(account.get("courtageClass") or "").strip().upper() or None
        snapshot.update(
            {
                "tenant_session_id": self.active_session_id,
                "account_id": account_id,
                "account_name": account_display_name(account),
                "account_class": account_class,
                "account_class_verified": account_class == snapshot["current_class"] if account_class else False,
                "jointly_owned": account.get("jointlyOwned") is True,
            }
        )
        if snapshot["jointly_owned"] or (account_class and account_class != snapshot["current_class"]):
            snapshot["warning"] = (
                "This account may not use the logged-in holder's courtage class. "
                "Joint or delegated accounts are excluded from holder-wide changes."
            )
        return snapshot

    def position_strategy_live_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        refresh: bool = True,
        prune_stale: bool = False,
        orderbook_ids: list[str] | None = None,
        compact: bool = False,
        review_request: dict[str, Any] | None = None,
        portfolio_sources: dict[str, Any] | None = None,
        registry_books: set[str] | None = None,
    ) -> dict[str, Any]:
        """Audit exact account exposure, optionally restricted to instruments."""
        if (review_request is not None or portfolio_sources is not None or registry_books is not None) and (not refresh or prune_stale):
            raise ValueError("Review evidence requires a fresh, read-only audit.")
        if portfolio_sources is not None and (review_request is not None or orderbook_ids is not None):
            raise ValueError("Portfolio review requires a full account inventory.")

        started = time.monotonic()
        selected_ids = set(orderbook_ids) if orderbook_ids is not None else None
        if selected_ids is not None and (not selected_ids or prune_stale):
            raise ValueError("A scoped audit requires non-empty IDs and cannot prune plans.")
        snapshot, context = self.account_snapshot_for_cache(account_id)
        if context is not None and not context.auth_valid:
            raise RuntimeError("Tenant session authentication is expired; refresh the session before auditing.")
        before = {
            "portfolio": snapshot.portfolio_refreshed_at,
            "stoplosses": snapshot.stoploss_refreshed_at,
            "open_orders": snapshot.open_orders_refreshed_at,
        }
        timings: dict[str, float] = {}
        read_started = time.monotonic()
        _portfolio, position_items = self.filtered_portfolio_items(
            avanza,
            account_id,
            refresh=refresh,
        )
        position_sections = ("withOrderbook", "withoutOrderbook")
        if not any(isinstance(_portfolio.get(section), list) for section in position_sections) or any(
            section in _portfolio and not isinstance(_portfolio[section], list)
            for section in position_sections
        ):
            raise RuntimeError("Portfolio response has no valid position collections; audit unavailable.")
        timings["portfolio"] = round((time.monotonic() - read_started) * 1000, 3)
        read_started = time.monotonic()
        stop_items = self.filtered_stoploss_items(
            avanza,
            account_id,
            refresh=refresh,
        )
        timings["stoplosses"] = round((time.monotonic() - read_started) * 1000, 3)
        read_started = time.monotonic()
        _orders_payload, open_order_items = self.filtered_open_order_items(
            avanza,
            account_id,
            refresh=refresh,
            require_raw=True,
        )
        timings["open_orders"] = round((time.monotonic() - read_started) * 1000, 3)
        account_counts = {
            "portfolio": len(position_items), "stoplosses": len(stop_items),
            "open_orders": len(open_order_items),
        }
        metadata_stop_items = stop_items
        if selected_ids is not None:
            position_items = [item for item in position_items if position_order_book_id(item) in selected_ids]
            stop_items = [item for item in stop_items if stop_loss_order_book_id(item) in selected_ids]
            open_order_items = [item for item in open_order_items if open_order_order_book_id(item) in selected_ids]
            # A live stop ID rebound to another instrument still invalidates
            # the originally reviewed identity; it must not vanish in a filter.
            scoped_metadata_stop_items = []
            for item in metadata_stop_items:
                if stop_loss_order_book_id(item) in selected_ids:
                    scoped_metadata_stop_items.append(item)
                    continue
                entry = self.stoploss_strategy_registry.lookup(account_id, str(item.get("id") or item.get("stopLossId") or ""))
                if isinstance(entry, dict) and str(entry.get("orderbook_id") or "") in selected_ids:
                    scoped_metadata_stop_items.append(item)
            metadata_stop_items = scoped_metadata_stop_items
        positions = []
        for item in position_items:
            if native_quantity(item.get("volume")) < 0:
                raise ValueError("Negative holding cannot establish position coverage.")
            positions.append(position_mcp_dict(item, self.realtime_status_for_position(item)))
        metadata_stop_rows = {}
        for item in metadata_stop_items:
            row = self.stoploss_mcp_row(item)
            if str(row.get("status") or "").strip().upper() == "ACTIVE":
                volume = native_quantity(utils.nested_value(item, "order", "volume"))
                if (volume <= 0 or volume != row["volume"] or row["side"] not in {"BUY", "SELL"}
                        or item.get("volume") is not None and native_quantity(item["volume"]) != volume):
                    raise ValueError("Unresolved active stop side or quantity in position audit.")
                row.update(_native_stop_execution_terms(item, row))
            metadata_stop_rows[id(item)] = row
        stoplosses = [metadata_stop_rows[id(item)] for item in stop_items]
        active_stoplosses = [
            row
            for row in stoplosses
            if str(row.get("status") or "").strip().upper() == "ACTIVE"
        ]
        open_orders = [open_order_mcp_dict(item) for item in open_order_items]
        _bind_regular_order_evidence(_orders_payload, account_id, open_orders)
        failed_statuses = {
            "ERROR",
            "FAILED",
            "REJECTED",
            "FAULTY",
            "FELAKTIG",
        }
        stop_errors = [
            row
            for row in metadata_stop_rows.values()
            if str(row.get("status") or "").strip().upper() in failed_statuses
        ]
        order_errors = [
            row
            for row in open_orders
            if str(row.get("Status") or "").strip().upper() in failed_statuses
        ]
        # Failed submissions remain explicit audit blockers, not working
        # quantities. Their remaining volume is unknown, not a reported zero.
        working_orders = (
            [row for row in open_orders if str(row.get("Status") or "").strip().upper() not in failed_statuses]
            if order_errors else open_orders
        )
        captured_at = datetime.now(timezone.utc)
        position_strategy = self.position_strategy_summary(
            account_id,
            positions,
            active_stoplosses,
            working_orders,
            prune_stale=prune_stale,
            orderbook_ids=orderbook_ids,
            as_of=captured_at,
        )
        event_protection_screen = build_event_protection_screen(
            positions,
            position_strategy["positions"],
        )
        stoploss_strategy = self.stoploss_strategy_summary(
            account_id,
            [row for row in metadata_stop_rows.values()
             if str(row.get("status") or "").strip().upper() == "ACTIVE"],
            orderbook_ids=orderbook_ids,
        )
        complete = bool(
            position_strategy["complete"] and stoploss_strategy["complete"]
            and not stop_errors
            and not order_errors
        )
        governance_complete = bool(
            position_strategy["governance_complete"]
            and stoploss_strategy["complete"]
            and not stop_errors
            and not order_errors
        )
        # Filtered success is not a whole-account checkpoint. Explicit cached
        # monitoring never earns fresh governance eligibility, even on a miss.
        account_checkpoint = selected_ids is None and refresh
        snapshot, _context = self.account_snapshot_for_cache(account_id)
        after = {
            "portfolio": snapshot.portfolio_refreshed_at,
            "stoplosses": snapshot.stoploss_refreshed_at,
            "open_orders": snapshot.open_orders_refreshed_at,
        }
        scoped_counts = {
            "portfolio": len(position_items), "stoplosses": len(stop_items),
            "open_orders": len(open_order_items),
        }
        sources = {}
        for name, stamp in after.items():
            aware = stamp.replace(tzinfo=timezone.utc) if stamp and stamp.tzinfo is None else stamp
            sources[name] = {
                "available": True,
                "as_of": aware.isoformat() if aware else None,
                "age_ms": max(0, round((captured_at - aware).total_seconds() * 1000)) if aware else None,
                "from_cache": bool(not refresh and stamp is not None and stamp == before[name]),
                "account_row_count": account_counts[name],
                "returned_row_count": scoped_counts[name],
            }
        result = {
            "account_id": account_id,
            "audit_scope": "ACCOUNT" if selected_ids is None else "INSTRUMENT",
            "requested_orderbook_ids": list(orderbook_ids) if orderbook_ids is not None else None,
            "refresh_requested": refresh,
            "account_audit_complete": complete if account_checkpoint else None,
            "scoped_complete": complete,
            "scoped_governance_complete": governance_complete,
            "complete": complete,
            "review_required": not complete,
            "governance_complete": governance_complete if account_checkpoint else False,
            "governance_review_eligible": bool(account_checkpoint and governance_complete
                                               and not self.live_trading_authorized_accounts),
            "position_strategy": position_strategy,
            "event_protection_screen": event_protection_screen,
            "stoploss_strategy": stoploss_strategy,
            "open_order_count": len(open_orders),
            "stop_error_count": len(stop_errors),
            "order_error_count": len(order_errors),
            "stop_errors": stop_errors,
            "order_errors": order_errors,
            "sources": sources,
            "compact": compact,
            "snapshot_atomic": False,
        }
        if registry_books is not None:
            result["native_terms"] = {
                "stops": sorted(evidence_digest(item) for item in stop_items
                                if stop_loss_order_book_id(item) in registry_books),
                "orders": sorted(evidence_digest(item) for item in open_order_items
                                 if open_order_order_book_id(item) in registry_books),
            }
        if portfolio_sources is not None:
            safety = {
                "read_write": self.mcp_write_enabled,
                "paper_trading_enabled": self.paper_mode_enabled,
                "authorization_revision": self.live_authorization_revision,
                "authorization_state": self.live_authorization_status()["authorization_state"],
                "live_trading_allowed_for_account": self.account_live_trading_authorized(account_id),
            }
            return portfolio_capture(
                result, tenant=self.active_session_id, sources=portfolio_sources,
                portfolio=_portfolio, holdings=position_items, stops=stop_items, metadata=metadata_stop_rows,
                orders=open_order_items, order_payload=_orders_payload, safety=safety, as_of=captured_at,
            )
        if review_request is not None:
            return review_evidence(
                result, tenant_session_id=self.active_session_id,
                previous_fingerprint=review_request.get("previous_fingerprint"),
                stop_items=metadata_stop_items, stop_rows=metadata_stop_rows, order_items=open_order_items,
            )
        if compact:
            result["position_strategy"] = self.compact_position_audit_summary(position_strategy)
        timings["total"] = round((time.monotonic() - started) * 1000, 3)
        result["timings_ms"] = timings
        return result

    @staticmethod
    def compact_position_audit_summary(summary: dict[str, Any]) -> dict[str, Any]:
        """Keep canonical findings once instead of repeating position projections."""
        compact = dict(summary)
        compact.pop("zero_sell_material_positions", None)
        coverage = summary.get("broker_sell_protection")
        if isinstance(coverage, dict):
            compact["broker_sell_protection"] = {
                key: value for key, value in coverage.items()
                if not isinstance(value, list)
            }
        compact["positions"] = [
            {key: value for key, value in row.items()
             if key != "recorded_live_state" or row.get("position_strategy_mismatches")}
            for row in summary.get("positions", [])
        ]
        return compact

    @staticmethod
    def position_audit_orderbook_ids(arguments: dict[str, Any]) -> list[str] | None:
        if "orderbook_id" in arguments and "orderbook_ids" in arguments:
            raise ValueError("Use orderbook_id or orderbook_ids, not both.")
        if "orderbook_id" in arguments:
            values = [arguments["orderbook_id"]]
        elif "orderbook_ids" in arguments:
            values = arguments["orderbook_ids"]
        else:
            return None
        if not isinstance(values, list) or not 1 <= len(values) <= 100:
            raise ValueError("orderbook_ids must contain 1-100 instrument IDs.")
        ids: list[str] = []
        for value in values:
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                raise ValueError("Every orderbook ID must be a string or positive integer.")
            text = str(value).strip()
            if not text or len(text) > 128 or any(char.isspace() for char in text) or isinstance(value, int) and value <= 0:
                raise ValueError("Every orderbook ID must be non-empty and at most 128 characters.")
            if text not in ids:
                ids.append(text)
        return ids

    def handle_mcp_tool_call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        # Never log proposal text, full captures, evidence digests or raw provider errors.
        private_review = tool in {"avanza_validate_review_packet", "avanza_review_registry", "avanza_portfolio_review"}
        safe_args = {} if private_review else arguments
        marker = self.mcp_stock_marker_for_call(safe_args)
        self.write_mcp_log(mcp_call_log_line(tool, safe_args, marker_override=marker))
        self.record_event("mcp", "tool_call", {"tool": tool, "arguments": safe_args})
        try:
            result = self.execute_mcp_tool(tool, arguments)
            verification_ok: bool | None = None
            if isinstance(result, dict) and "ok" in result:
                verification_ok = bool(result["ok"])
            if private_review and result.get("status") in ("BLOCKED", "REVISE"):
                verification_ok = False
            if verification_ok is False:
                self.write_mcp_log(f"[yellow]⚠ {tool}: call succeeded but verification FAILED.[/yellow]")
            else:
                self.write_mcp_log(f"[green]✓[/green] {tool}{mcp_result_log_suffix(result)}{mcp_result_log_detail(result)}")
            self.record_event(
                "mcp",
                "tool_result",
                {"tool": tool, "ok": True, "verification_ok": verification_ok,
                 "summary": ({k: result[k] for k in ("status", "review_mode", "view", "book_count", "returned_count")
                              if k in result} if private_review else summarize_mcp_result(result))},
            )
            response = {
                "ok": True,
                "tool": tool,
                "read_write": self.mcp_write_enabled,
                "result": result,
            }
            if verification_ok is not None:
                response["verification_ok"] = verification_ok
            return response
        except Exception as exc:
            if private_review:
                failure = blocked_review(exc)
                code = failure["blockers"][0]
                self.write_mcp_log(f"[red]✗ {tool}:[/red] {code}")
                self.record_event("mcp", "tool_error", {"tool": tool, "error": code})
                return {"ok": False, "tool": tool, "read_write": self.mcp_write_enabled,
                        "error": code, "result": failure}
            self.write_mcp_log(f"[red]✗ {tool}:[/red] {exc}")
            self.record_event("mcp", "tool_error", {"tool": tool, "error": str(exc)})
            return {
                "ok": False,
                "tool": tool,
                "read_write": self.mcp_write_enabled,
                "error": str(exc),
            }

    def execute_mcp_tool(self, tool: str, arguments: dict[str, Any]) -> Any:
        if tool == "avanza_instrument_chart_bundle":
            include_points = _bool_option(arguments, "include_points")
            include_private = bool(arguments.get("include_private_markers", False))
            session_id = str(arguments.get("tenant_session_id") or "").strip() or None
            account_id = str(arguments.get("account_id") or "").strip() or None
            if include_private and (not session_id or not account_id):
                raise ValueError("Private markers require explicit account_id and tenant_session_id.")
            if session_id:
                context = self.tenant_session_by_id(session_id)
                if account_id and not any(str(account.get("id")) == account_id for account in context.accounts):
                    raise ValueError("Account does not belong to the requested tenant session.")
            with self.temporary_tenant_scope(session_id):
                bundle = self.instrument_chart_bundle_snapshot(
                    orderbook_id=arguments.get("orderbook_id"), tv_symbol=arguments.get("tv_symbol"),
                    period=arguments.get("period", "ONE_MONTH"), resolution=arguments.get("resolution", "DAY"),
                    include_private_markers=include_private, account_id=account_id, tenant_session_id=session_id,
                )
                if not include_points:
                    _omit_points(bundle["chart"])
                return bundle
        if tool == "avanza_sessions":
            return self.tenant_sessions_payload()

        if tool == "avanza_select_session":
            requested_session_id = str(arguments["session_id"]).strip()
            if not requested_session_id:
                raise ValueError("session_id is required.")
            self.activate_tenant_session(requested_session_id)
            return {
                "ok": True,
                "active_session_id": self.active_session_id,
                "sessions": self.tenant_sessions_payload()["sessions"],
                "capabilities": self.mcp_status_payload(),
            }

        session_scope_id = (
            self.resolve_session_id_for_mcp(tool, arguments)
            if tool in TENANT_SESSION_SCOPED_TOOLS
            else None
        )
        try:
            with self.temporary_tenant_scope(session_scope_id):
                if tool in {"avanza_status", "avanza_capabilities"}:
                    status = self.mcp_status_payload(account_id=arguments.get("account_id"))
                    if _bool_option(arguments, "review_startup", default=False):
                        return review_startup(status)
                    return status
                try:
                    return self._execute_mcp_tool_inner(tool, arguments)
                except Exception as exc:
                    if session_scope_id and is_unauthorized_http_error(exc):
                        self.mark_tenant_session_auth_expired_if_confirmed(session_scope_id, exc)
                    raise
        finally:
            if tool in {"avanza_live_session_authorize", "avanza_live_session_revoke"}:
                # Publish the restored UI context, not a temporary MCP tenant.
                self.on_state_changed("mcp_status")

    def _execute_mcp_tool_inner(
        self, tool: str, arguments: dict[str, Any], *, _registry_review: bool = False,
    ) -> Any:
        if _registry_review and (tool not in REGISTRY_TOOLS or arguments.get("confirm") is not False):
            raise PermissionError("Registry evidence requires an unconfirmed position check.")
        avanza = self.require_connection()
        account_id = str(arguments.get("account_id") or self.selected_account_id or "")
        if "confirm" in arguments and not isinstance(arguments["confirm"], bool):
            raise ValueError("confirm must be a boolean.")

        if tool == "avanza_live_session_authorize":
            acknowledge = arguments.get("acknowledge") is True
            reason = str(arguments.get("reason", "") or "").strip() or None
            if not acknowledge:
                raise PermissionError("Set acknowledge=true to explicitly authorize live trading for this account.")
            if not self.mcp_write_enabled:
                raise PermissionError("Enable MCP R/W mode in the TUI before authorizing live trading.")
            self.set_account_live_authorization(True, account_id=account_id)
            self.write_mcp_log("[yellow]Live mutation mode authorized for this account.[/yellow]")
            self.record_event(
                "mcp",
                "live_session_authorized",
                {"reason": reason, "session_id": self.active_session_id, "account_id": account_id},
            )
            return {
                "ok": True,
                "live_trading_allowed_for_this_session": self.account_live_trading_authorized(account_id),
                "account_id": account_id,
                "tenant_session_id": self.active_session_id,
                "authorization_scope": "ACCOUNT",
                "read_write_enabled": self.mcp_write_enabled,
                "warning": "This account is authorized. Live mutations still require paper mode off and confirm=true.",
                "reason": reason,
            }

        if tool == "avanza_live_session_revoke":
            self.set_account_live_authorization(False, account_id=account_id)
            self.write_mcp_log("[green]Live mutation mode revoked for this account.[/green]")
            self.record_event("mcp", "live_session_revoked", {"account_id": account_id, "session_id": self.active_session_id})
            return {
                "ok": True,
                "live_trading_allowed_for_this_session": False,
                "account_id": account_id,
                "tenant_session_id": self.active_session_id,
                "authorization_scope": "ACCOUNT",
                "read_write_enabled": self.mcp_write_enabled,
            }

        if tool == "avanza_accounts":
            overview = avanza.get_overview()
            accounts = account_rows_from_overview(overview) if isinstance(overview, dict) else []
            return rows_as_dicts(["ID", "Name", "Type", "Total Value", "Buying Power", "Status"], [account_row(account) for account in accounts])

        if tool == "avanza_select_account":
            requested_account_id = str(arguments["account_id"]).strip()
            if not requested_account_id:
                raise ValueError("account_id is required.")
            if not self.accounts:
                overview = avanza.get_overview()
                if isinstance(overview, dict):
                    self.accounts = account_rows_from_overview(overview)
            account = self.account_by_id(requested_account_id)
            if not account:
                raise ValueError(f"Unknown account id: {requested_account_id}")
            restore_to = self.mcp_scope_original_session_id
            switching_foreign_session = bool(restore_to and restore_to != self.active_session_id)
            if switching_foreign_session:
                self.selected_account_id = requested_account_id
                self.sync_active_state_to_tenant()
            else:
                self.selected_account_id = requested_account_id
                try:
                    self.select_account(requested_account_id)
                except Exception:
                    # Keep MCP account context updated even if UI is not mounted.
                    self.selected_account_id = requested_account_id
                    self.sync_active_state_to_tenant()
            return {
                "ok": True,
                "session_id": self.active_session_id,
                "selected_account_id": requested_account_id,
                "selected_account_name": account_display_name(account),
                "account_type": str(account.get("type", "") or ""),
                "status": str(account.get("status", "") or ""),
                "capabilities": self.mcp_status_payload(),
            }

        if tool == "avanza_courtage_class_get":
            return self.courtage_class_snapshot(avanza, str(arguments.get("account_id") or "").strip())

        if tool == "avanza_courtage_class_set":
            requested_account_id = str(arguments.get("account_id") or "").strip()
            target_class = str(arguments.get("target_class") or "").strip().upper()
            if not target_class:
                raise ValueError("target_class is required.")
            confirmed = arguments.get("confirm") is True
            with COURTAGE_MUTATION_LOCK:
                before = self.courtage_class_snapshot(avanza, requested_account_id)
                available_codes = {item["code"] for item in before["available_classes"]}
                if not before["available_classes_verified"]:
                    raise ValueError("Available courtage classes could not be verified for this customer group.")
                if target_class not in available_codes:
                    raise ValueError(f"{target_class} is not an available courtage class for this account holder.")
                if before["jointly_owned"] or (
                    before["account_class"] and not before["account_class_verified"]
                ):
                    raise PermissionError("Cannot change the holder class for a joint or differently priced account.")
                preview = {
                    "account_id": requested_account_id,
                    "account_name": before["account_name"],
                    "tenant_session_id": before["tenant_session_id"],
                    "current_class": before["current_class"],
                    "target_class": target_class,
                    "scope": before["scope"],
                    "effective_for": before["effective_for"],
                    "derivative_order_exists": before["derivative_order_exists"],
                    "would_change": before["current_class"] != target_class,
                }
                if not confirmed:
                    return {"ok": True, "dry_run": True, **preview}

                self.require_mcp_write(True, account_id=requested_account_id)
                if self.paper_mode_enabled:
                    raise PermissionError("Disable paper mode before changing a live Avanza courtage class.")
                if before["derivative_order_exists"]:
                    raise PermissionError("Avanza reports a pending or same-day filled derivative order; class change is blocked.")
                if before["current_class"] == "START" and target_class != "START" and arguments.get("acknowledge_start_exit") is not True:
                    raise PermissionError("Leaving Start may be irreversible. Set acknowledge_start_exit=true to proceed.")
                if before["current_class"] == target_class:
                    return {"ok": True, "dry_run": False, "changed": False, "verified": True, **preview}

                try:
                    courtage.submit_courtage_class_change(avanza, target_class)
                except Exception as exc:
                    try:
                        after = self.courtage_class_snapshot(avanza, requested_account_id)
                    except Exception as readback_exc:
                        return {
                            "ok": False,
                            "dry_run": False,
                            "mutation_submitted": True,
                            "outcome_unknown": True,
                            "error": str(exc),
                            "readback_error": str(readback_exc),
                            **preview,
                        }
                    verified = after["current_class"] == target_class and (
                        not after["account_class"] or after["account_class_verified"]
                    )
                    return {
                        "ok": verified,
                        "dry_run": False,
                        "mutation_submitted": True,
                        "verified": verified,
                        "current_class_after": after["current_class"],
                        "account_class_after": after["account_class"],
                        "error": str(exc),
                        **preview,
                    }

                try:
                    after = self.courtage_class_snapshot(avanza, requested_account_id)
                except Exception as exc:
                    return {
                        "ok": False,
                        "dry_run": False,
                        "mutation_submitted": True,
                        "outcome_unknown": True,
                        "readback_error": str(exc),
                        **preview,
                    }
                verified = after["current_class"] == target_class and (
                    not after["account_class"] or after["account_class_verified"]
                )
                return {
                    "ok": verified,
                    "dry_run": False,
                    "mutation_submitted": True,
                    "verified": verified,
                    "current_class_after": after["current_class"],
                    "account_class_after": after["account_class"],
                    **preview,
                }

        if tool == "avanza_account_performance":
            requested_period = arguments.get("period", "SINCE_START")
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            return self.account_performance_snapshot(avanza, requested_account_id, requested_period)

        if tool == "avanza_instrument_chart":
            include_points = _bool_option(arguments, "include_points")
            chart = self.instrument_chart_snapshot(
                avanza,
                arguments.get("orderbook_id"),
                arguments.get("period", "THREE_MONTHS"),
                arguments.get("resolution", "DAY"),
            )
            if not include_points:
                _omit_points(chart)
            return chart

        if tool == "avanza_account_cost_attribution":
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            return self.account_cost_attribution_snapshot(
                avanza,
                requested_account_id,
                arguments.get("period", "THREE_MONTHS"),
                start_date=parse_optional_iso_date(arguments.get("start_date"), label="start_date"),
                fx_fee_rate=float(arguments.get("fx_fee_rate", DEFAULT_FX_FEE_RATE)),
                include_daily=bool(arguments.get("include_daily", False)),
                top_cost_days=int(arguments.get("top_cost_days", 10)),
            )

        if tool == "avanza_frozen_holdings_attribution":
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            requested_start_date = parse_optional_iso_date(arguments.get("start_date"), label="start_date")
            if requested_start_date is None:
                raise ValueError("start_date is required.")
            return self.frozen_holdings_attribution_snapshot(
                avanza,
                requested_account_id,
                arguments.get("period", "THREE_MONTHS"),
                start_date=requested_start_date,
                include_daily=bool(arguments.get("include_daily", False)),
            )

        if tool == "tv_scrape_symbol_analytics":
            symbol = str(arguments["symbol"])
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            snapshot = tv_data.tradingview_symbol_snapshot(symbol, exchange=exchange, market=market, cookie="")
            snapshot["mode"] = "free_scrape"
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "tv_scrape_symbol_full":
            symbol = str(arguments["symbol"])
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            snapshot = tv_data.tradingview_symbol_full_snapshot(symbol, exchange=exchange, market=market, cookie="")
            snapshot["mode"] = "free_scrape"
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "tv_auth_session_start":
            open_browser = bool(arguments.get("open_browser", True))
            opened = False
            if open_browser:
                try:
                    opened = bool(webbrowser.open(TRADINGVIEW_LOGIN_URL, new=2, autoraise=True))
                except Exception:
                    opened = False
            return {
                "login_url": TRADINGVIEW_LOGIN_URL,
                "browser_opened": opened,
                "next_step": "After logging in via browser, call tv_auth_session_set with cookie or sessionid/sessionid_sign.",
                "session_file": str(config.TRADINGVIEW_SESSION_FILE),
                "status": tradingview_session_status(),
            }

        if tool == "tv_auth_session_set":
            source = str(arguments.get("source", "manual") or "manual")
            cookie = tradingview_cookie_from_inputs(arguments)
            if not cookie:
                raise ValueError("Provide cookie or sessionid/sessionid_sign to save TradingView session.")
            saved = save_tradingview_session(cookie, source=source)
            return {
                "saved": True,
                "status": tradingview_session_status(),
                "details": saved,
            }

        if tool == "tv_auth_session_login_auto":
            timeout_seconds = int(arguments.get("timeout_seconds", 300))
            return utils.run_blocking_in_thread(
                tradingview_auto_login_and_capture_session,
                timeout_seconds=timeout_seconds,
            )

        if tool == "tv_auth_session_status":
            return tradingview_session_status()

        if tool == "tv_auth_session_clear":
            deleted = clear_tradingview_session()
            return {
                "cleared": deleted,
                "status": tradingview_session_status(),
            }

        if tool == "tv_auth_symbol_analytics":
            symbol = str(arguments["symbol"])
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            cookie = tradingview_cookie_from_inputs(arguments, load_tradingview_session())
            if not cookie:
                raise ValueError("Authenticated mode requires cookie/sessionid input, saved session, or TRADINGVIEW_SESSIONID env.")
            snapshot = tv_data.tradingview_symbol_snapshot(symbol, exchange=exchange, market=market, cookie=cookie)
            snapshot["mode"] = "authenticated_scrape"
            snapshot["experimental_scrape_mode"] = True
            snapshot["unsafe_for_execution"] = False
            return snapshot

        if tool == "tv_auth_symbol_full":
            symbol = str(arguments["symbol"])
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            cookie = tradingview_cookie_from_inputs(arguments, load_tradingview_session())
            if not cookie:
                raise ValueError("Authenticated mode requires cookie/sessionid input, saved session, or TRADINGVIEW_SESSIONID env.")
            snapshot = tv_data.tradingview_symbol_full_snapshot(symbol, exchange=exchange, market=market, cookie=cookie)
            snapshot["mode"] = "authenticated_scrape"
            snapshot["experimental_scrape_mode"] = True
            snapshot["unsafe_for_execution"] = False
            return snapshot

        if tool == "tv_preopen_symbol_snapshot":
            symbol = str(arguments["symbol"])
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            authenticated = bool(arguments.get("authenticated", True))
            cookie = tradingview_cookie_from_inputs(arguments, load_tradingview_session()) if authenticated else ""
            if authenticated and not cookie:
                raise ValueError("Authenticated pre-open mode requires saved TradingView session or cookie/sessionid input.")
            snapshot = tv_data.tradingview_preopen_symbol_snapshot(
                symbol,
                exchange=exchange,
                market=market,
                authenticated=authenticated,
                cookie=cookie,
            )
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "tv_preopen_batch_snapshot":
            raw_symbols = arguments.get("symbols") or []
            if not isinstance(raw_symbols, list):
                raise ValueError("symbols must be a list.")
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            authenticated = bool(arguments.get("authenticated", True))
            cookie = tradingview_cookie_from_inputs(arguments, load_tradingview_session()) if authenticated else ""
            if authenticated and not cookie:
                raise ValueError("Authenticated pre-open mode requires saved TradingView session or cookie/sessionid input.")
            return tradingview_preopen_batch_snapshot(
                raw_symbols,
                exchange=exchange,
                market=market,
                authenticated=authenticated,
                compact=bool(arguments.get("compact", True)),
                max_concurrency=int(arguments.get("max_concurrency", 4)),
                cookie=cookie,
            )

        if tool == "tv_scrape_heatmap":
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            limit = int(arguments.get("limit", 50))
            exchanges_raw = arguments.get("exchanges")
            exchanges = [str(item) for item in exchanges_raw] if isinstance(exchanges_raw, list) else None
            snapshot = tradingview_heatmap_snapshot(
                market=market,
                limit=limit,
                exchanges=exchanges,
                min_market_cap=utils.scalar_number(arguments.get("min_market_cap")),
                min_price=utils.scalar_number(arguments.get("min_price")),
                min_volume=utils.scalar_number(arguments.get("min_volume")),
                sector=str(arguments.get("sector") or "") or None,
                industry=str(arguments.get("industry") or "") or None,
                sort_by=str(arguments.get("sort_by", "change") or "change"),
                include_premarket=bool(arguments.get("include_premarket", True)),
                exclude_otc=bool(arguments.get("exclude_otc", True)),
                cookie="",
            )
            snapshot["mode"] = "free_scrape"
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "avanza_tv_preopen_portfolio_bundle":
            raw_symbols = arguments.get("include_symbols") or []
            include_symbols = raw_symbols if isinstance(raw_symbols, list) else []
            authenticated = bool(arguments.get("authenticated", True))
            cookie = tradingview_cookie_from_inputs(arguments, load_tradingview_session()) if authenticated else ""
            if authenticated and not cookie:
                raise ValueError("Authenticated pre-open mode requires saved TradingView session or cookie/sessionid input.")
            return self.avanza_tv_preopen_portfolio_bundle_snapshot(
                avanza,
                account_id,
                include_symbols=include_symbols,
                market=str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET)),
                authenticated=authenticated,
                compact=bool(arguments.get("compact", True)),
                cookie=cookie,
                coverage_target_percent=(
                    float(arguments["coverage_target_percent"])
                    if arguments.get("coverage_target_percent") is not None
                    else None
                ),
                coverage_targets=arguments.get("coverage_targets"),
            )

        if tool == "tv_auth_watchlist":
            reference_symbol = str(arguments.get("reference_symbol", "AAPL"))
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            limit = int(arguments.get("limit", 25))
            cookie = tradingview_cookie_from_inputs(arguments, load_tradingview_session())
            if not cookie:
                raise ValueError("Authenticated watchlist mode requires cookie/sessionid input, saved session, or TRADINGVIEW_SESSIONID env.")
            snapshot = tradingview_watchlist_snapshot(
                reference_symbol=reference_symbol,
                exchange=exchange,
                market=market,
                limit=limit,
                cookie=cookie,
            )
            snapshot["mode"] = "authenticated_scrape"
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "tv_auth_custom_lists":
            list_id = tradingview_watchlist_id_from_input(arguments.get("list_id"))
            list_id = list_id or None
            list_name = str(arguments.get("list_name", "") or "").strip() or None
            limit = int(arguments.get("limit", TRADINGVIEW_WATCHLIST_ROW_LIMIT))
            snapshot = utils.run_blocking_in_thread(
                tv_data.tradingview_custom_watchlists_from_profile,
                list_id=list_id,
                list_name=list_name,
                limit=max(1, min(limit, TRADINGVIEW_WATCHLIST_ROW_LIMIT)),
            )
            snapshot["mode"] = "authenticated_scrape"
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "zacks_scrape_symbol":
            symbol = str(arguments["symbol"])
            cookie = str(arguments.get("cookie", "") or "")
            snapshot = zacks_feed.zacks_symbol_snapshot(symbol, cookie=cookie)
            snapshot["mode"] = "free_scrape"
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "fmp_analyst_recommendations":
            symbol = str(arguments["symbol"])
            limit = int(arguments.get("limit", 52))
            api_key = str(arguments.get("api_key", "") or "") or None
            snapshot = feeds.fmp_analyst_recommendations_snapshot(symbol, limit=limit, api_key=api_key)
            snapshot["mode"] = "api"
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "polygon_analyst_insights":
            symbol = str(arguments["symbol"])
            limit = int(arguments.get("limit", 50))
            date_value = str(arguments.get("date", "") or "") or None
            api_key = str(arguments.get("api_key", "") or "") or None
            snapshot = feeds.polygon_analyst_insights_snapshot(
                symbol,
                limit=limit,
                date_value=date_value,
                api_key=api_key,
            )
            snapshot["mode"] = "api"
            snapshot["experimental_scrape_mode"] = True
            return snapshot

        if tool == "sec_filings_recent":
            ticker = str(arguments.get("ticker", "") or "") or None
            cik = str(arguments.get("cik", "") or "") or None
            limit = int(arguments.get("limit", 20))
            return feeds.sec_recent_filings_snapshot(ticker=ticker, cik=cik, limit=limit)

        if tool == "fred_series":
            series_id = str(arguments["series_id"])
            api_key = str(arguments.get("api_key", "") or "") or None
            limit = int(arguments.get("limit", 120))
            sort_order = str(arguments.get("sort_order", "desc"))
            return feeds.fred_observations_snapshot(
                series_id=series_id,
                api_key=api_key,
                limit=limit,
                sort_order=sort_order,
            )

        if tool == "data_source_status":
            symbol = str(arguments.get("symbol", "AAPL"))
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            return self.data_source_status_snapshot(symbol=symbol, exchange=exchange, market=market)

        if tool == "signal_context_bundle":
            exchange = str(arguments.get("exchange", TRADINGVIEW_DEFAULT_EXCHANGE))
            market = str(arguments.get("market", TRADINGVIEW_DEFAULT_MARKET))
            symbols = arguments.get("symbols")
            include_tradingview = bool(arguments.get("include_tradingview", True))
            include_zacks = bool(arguments.get("include_zacks", True))
            include_fmp = bool(arguments.get("include_fmp", False))
            include_polygon = bool(arguments.get("include_polygon", False))
            include_sec = bool(arguments.get("include_sec", True))
            fred_series_id = str(arguments.get("fred_series_id", "") or "") or None
            fred_api_key = str(arguments.get("fred_api_key", "") or "") or None
            fmp_api_key = str(arguments.get("fmp_api_key", "") or "") or None
            polygon_api_key = str(arguments.get("polygon_api_key", "") or "") or None
            if isinstance(symbols, list) and symbols:
                return self.signal_context_bundle_batch_snapshot(
                    symbols=symbols,
                    exchange=exchange,
                    market=market,
                    include_tradingview=include_tradingview,
                    include_zacks=include_zacks,
                    include_fmp=include_fmp,
                    include_polygon=include_polygon,
                    include_sec=include_sec,
                    fred_series_id=fred_series_id,
                    fred_api_key=fred_api_key,
                    fmp_api_key=fmp_api_key,
                    polygon_api_key=polygon_api_key,
                    compact=bool(arguments.get("compact", False)),
                )
            symbol = str(arguments.get("symbol") or "").strip()
            if not symbol:
                raise ValueError("Provide symbol or symbols.")
            return self.signal_context_bundle_snapshot(
                symbol=symbol,
                exchange=exchange,
                market=market,
                include_tradingview=include_tradingview,
                include_zacks=include_zacks,
                include_fmp=include_fmp,
                include_polygon=include_polygon,
                include_sec=include_sec,
                fred_series_id=fred_series_id,
                fred_api_key=fred_api_key,
                fmp_api_key=fmp_api_key,
                polygon_api_key=polygon_api_key,
            )

        if tool == "avanza_portfolio":
            return self.portfolio_snapshot(
                avanza,
                account_id,
                orderbook_id=mcp_orderbook_filter(arguments),
                instrument_name=str(arguments.get("instrument_name") or "") or None,
                compact=bool(arguments.get("compact", False)),
                refresh=bool(arguments.get("refresh", False)),
            )

        if tool == "avanza_stoplosses":
            return self.stoploss_snapshot(
                avanza,
                account_id,
                orderbook_id=mcp_orderbook_filter(arguments),
                instrument_name=str(arguments.get("instrument_name") or "") or None,
                side=str(arguments.get("side") or "") or None,
                status=str(arguments.get("status") or "") or None,
                compact=bool(arguments.get("compact", False)),
                refresh=bool(arguments.get("refresh", False)),
            )

        if tool == "avanza_stoploss_strategy_audit":
            snapshot = self.stoploss_snapshot(
                avanza,
                account_id,
                status="ACTIVE",
                compact=bool(arguments.get("compact", True)),
                refresh=True,
            )
            return {
                "broker_mutation": False,
                "tenant_session_id": self.active_session_id,
                **snapshot,
            }

        if tool == "avanza_stoploss_strategy_register_batch":
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_metadata_write(confirmed)
            requested_items = arguments.get("items")
            if not isinstance(requested_items, list) or not requested_items:
                raise ValueError("items must be a non-empty array.")

            broker_items = self.filtered_stoploss_items(
                avanza,
                account_id,
                refresh=True,
            )
            broker_rows = [self.stoploss_mcp_row(item) for item in broker_items]
            active_rows = [
                row
                for row in broker_rows
                if str(row.get("status") or "").upper() == "ACTIVE"
            ]
            rows_by_id = {
                str(row.get("stop_loss_id") or ""): row
                for row in active_rows
                if row.get("stop_loss_id")
            }
            candidates: list[dict[str, Any]] = []
            previews: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for index, requested in enumerate(requested_items):
                if not isinstance(requested, dict):
                    raise ValueError(f"items[{index}] must be an object.")
                stop_loss_id = str(requested.get("stop_loss_id") or "").strip()
                if stop_loss_id in seen_ids:
                    raise ValueError(
                        f"items[{index}] duplicates stop_loss_id {stop_loss_id}."
                    )
                seen_ids.add(stop_loss_id)
                row = rows_by_id.get(stop_loss_id)
                if row is None:
                    raise ValueError(
                        f"items[{index}] stop_loss_id {stop_loss_id!r} is not an "
                        "active stop in the exact account."
                    )
                expected = {
                    "account_id": account_id,
                    "stop_loss_id": stop_loss_id,
                    "orderbook_id": str(requested.get("order_book_id") or "").strip(),
                    "side": str(requested.get("side") or "").strip().upper(),
                    "volume": requested.get("volume"),
                    "trigger_type": row.get("trigger_type"),
                    "trigger_value": row.get("trigger_value"),
                    "trigger_value_type": row.get("trigger_value_type"),
                    "order_price": row.get("order_price"),
                    "order_price_type": row.get("order_price_type"),
                    "valid_until": row.get("valid_until"),
                }
                expected_fingerprint = stoploss_strategy_fingerprint(expected)
                actual_fingerprint = stoploss_strategy_fingerprint(row)
                mismatches = [
                    field
                    for field in (
                        "account_id",
                        "stop_loss_id",
                        "orderbook_id",
                        "side",
                        "volume",
                    )
                    if expected_fingerprint.get(field)
                    != actual_fingerprint.get(field)
                ]
                if mismatches:
                    raise ValueError(
                        f"items[{index}] does not exactly match live stop "
                        f"{stop_loss_id}: {', '.join(mismatches)}."
                    )
                preview = {
                    "account_id": row["account_id"],
                    "order_book_id": row["orderbook_id"],
                    "parent_stop_loss_id": "0",
                    "stop_loss_trigger": {
                        "type": row["trigger_type"],
                        "value": row["trigger_value"],
                        "value_type": row["trigger_value_type"],
                        "valid_until": row["valid_until"],
                    },
                    "stop_loss_order_event": {
                        "type": row["side"],
                        "volume": row["volume"],
                        "price": row["order_price"],
                        "price_type": row["order_price_type"],
                    },
                }
                validate_mcp_stoploss_strategy_intent(
                    requested,
                    preview,
                    live=True,
                )
                candidates.append(
                    {
                        "row": row,
                        "strategy_intent": preview["strategy_intent"],
                        "strategy_reason": preview["strategy_reason"],
                    }
                )
                previews.append(
                    {
                        "index": index,
                        "stop_loss_id": stop_loss_id,
                        "account_id": row["account_id"],
                        "orderbook_id": row["orderbook_id"],
                        "stock": row["stock"],
                        "side": row["side"],
                        "volume": row["volume"],
                        "strategy_intent": preview["strategy_intent"],
                        "strategy_reason": preview["strategy_reason"],
                    }
                )

            if not confirmed:
                return {
                    "dry_run": True,
                    "broker_mutation": False,
                    "account_id": account_id,
                    "count": len(previews),
                    "items": previews,
                }

            entries = self.persist_existing_stoploss_strategies(
                candidates,
                source="MCP_REVIEWED_BACKFILL",
            )
            reconcile = self.stoploss_strategy_summary(
                account_id,
                broker_rows,
                prune_missing=bool(arguments.get("prune_stale", False)),
            )
            active_snapshot = self.stoploss_snapshot(
                avanza,
                account_id,
                status="ACTIVE",
                compact=True,
            )
            return {
                "ok": bool(active_snapshot["strategy_metadata"]["complete"]),
                "dry_run": False,
                "broker_mutation": False,
                "account_id": account_id,
                "registered_count": len(entries),
                "prune_stale": bool(arguments.get("prune_stale", False)),
                "reconcile": reconcile,
                "strategy_metadata": active_snapshot["strategy_metadata"],
                "stoplosses": active_snapshot["stoplosses"],
            }

        if tool == "avanza_review_registry":
            return review_registry(self, arguments)

        if tool in {"avanza_portfolio_review", "avanza_validate_review_packet", "avanza_review_price_path"}:
            review_scope(arguments)
            scope = self.require_exact_position_scope(arguments)
            if tool == "avanza_review_price_path":
                return native_price_path(avanza, arguments)
            snapshot, _ = self.account_snapshot_for_cache(account_id)
            source_request = arguments
            if tool == "avanza_validate_review_packet":
                require_packet_inputs(arguments)
                packet = arguments["packet"]
                receipt_id = arguments["receipt_sha256"]
                source_request = {**scope, "transactions_from": arguments["transactions_from"],
                                  "review_mode": review_mode(arguments)}
            captures = read_review_sources(avanza, account_id, source_request)
            capture = self.position_strategy_live_snapshot(avanza, account_id, portfolio_sources=captures)
            if tool == "avanza_portfolio_review":
                return project_capture(capture, arguments, snapshot.review_indexes)
            # Match the original observation *and* an independent fresh read. The
            # remembered index has no positions, proposals or trading authority.
            index = snapshot.review_indexes.get(capture["evidence_fingerprint"], {})
            original_time = index.get("receipts", {}).get(receipt_id)
            if original_time is None:
                changed = any(receipt_id in saved["receipts"] for saved in snapshot.review_indexes.values())
                raise ReviewIssue("NATIVE_EVIDENCE_CHANGED" if changed else "RECEIPT_UNAVAILABLE", "receipt_sha256",
                                  "Obtain a new full capture and rebuild the packet. Never substitute a later receipt.")
            if "action_review" in packet:
                evidence = action_evidence(capture, packet["action_review"])
                require(evidence["dependency_fingerprint"] == arguments["dependency_fingerprint"],
                        "Action dependencies changed.")
                # A first purchase has no holding, order or booking in the account snapshot.
                for book in set(evidence["orderbook_ids"]) - index["books"].keys():
                    if broker_listing(book, read_broker_orderbook(avanza, book), require_root=True).identity != "EXACT":
                        raise ReviewIssue("ACTION_BOOK_UNVERIFIED", "orderbook_ids",
                                          "Verify the requested instrument against an exact native order book.")
            else:
                evidence = packet_evidence(capture, arguments["dependency_fingerprint"], blockers=[])
            evidence["captured_at"] = original_time
            if "registry_actions" in packet:
                check = review_registry(self, {**scope, "registry_actions": packet["registry_actions"]})
                if check["status"] != "VALIDATED":
                    return {**check, "ready_for_review": False, "review_accepted": False}
                evidence["registry_fingerprint"] = check["registry_fingerprint"]
            checked = validate_review_packet(
                packet, evidence, as_of=datetime.now(timezone.utc),
                previous=arguments.get("previous"), verdict=arguments.get("verdict"),
            )
            return {**checked, "native_rechecked_at": capture["captured_at"],
                    "governance_blockers": capture["governance_blockers"],
                    "next_steps": review_steps(checked["blockers"]),
                    "external_dependencies_verified": False, "reviewer_identity_verified": False}

        if tool == "avanza_review_evidence":
            if arguments.keys() - {"tenant_session_id", "session_id", "account_id", "orderbook_id",
                                  "orderbook_ids", "previous_fingerprint"}:
                raise ValueError("Unsupported review argument; evidence always refreshes.")
            tenant = arguments.get("tenant_session_id")
            if (not isinstance(tenant, str) or not tenant or tenant != self.active_session_id
                    or arguments.get("session_id", tenant) != tenant
                    or arguments.get("account_id") != account_id or not account_id
                    or self.account_by_id(account_id) is None):
                raise ValueError("Review requires exact tenant_session_id and account_id for the same login.")
            if "previous_fingerprint" in arguments:
                previous = arguments["previous_fingerprint"]
                if not isinstance(previous, str) or len(previous) != 64 or any(c not in "0123456789abcdef" for c in previous):
                    raise ValueError("previous_fingerprint must be a lowercase SHA-256 digest.")
            ids = self.position_audit_orderbook_ids(arguments)
            if len(arguments.get("orderbook_ids", ())) > REVIEW_BOOK_LIMIT:
                raise ValueError(f"Review at most {REVIEW_BOOK_LIMIT} instruments per request.")
            return self.position_strategy_live_snapshot(
                avanza, account_id, refresh=True, orderbook_ids=ids, review_request=arguments,
            )

        if tool == "avanza_position_strategy_audit":
            for option in ("refresh", "compact"):
                if option in arguments and not isinstance(arguments[option], bool):
                    raise ValueError(f"{option} must be a boolean.")
            return {
                "broker_mutation": False,
                "tenant_session_id": self.active_session_id,
                **self.position_strategy_live_snapshot(
                    avanza,
                    account_id,
                    refresh=arguments.get("refresh", True),
                    orderbook_ids=self.position_audit_orderbook_ids(arguments),
                    compact=arguments.get("compact", False),
                ),
            }

        if tool in {"avanza_position_strategy_reconcile_pending", "avanza_position_strategy_complete_pending",
                    "avanza_position_strategy_reconcile_campaign"}:
            campaign_review = tool == "avanza_position_strategy_reconcile_campaign"
            completing = tool == "avanza_position_strategy_complete_pending"
            allowed = {"tenant_session_id", "session_id", "account_id", "orderbook_id", "protection_reason",
                       "next_gate", "expected_fingerprint", "confirm"}
            allowed.update(("execution_ids",) if campaign_review else ("added_stop_ids", "source_snapshot_at")
                           if completing else ("absent_stop_ids", "pending_protection"))
            if set(arguments) - allowed:
                raise ValueError("Reconciliation accepts no caller-supplied native proofs or batch operations.")
            scope = self.require_exact_position_scope(arguments)
            book = scope["orderbook_id"] = native_id("orderbook_id", arguments.get("orderbook_id"))
            confirmed = arguments.get("confirm", False)
            self.require_mcp_metadata_write(confirmed)
            expected = arguments.get("expected_fingerprint")
            if confirmed and (not isinstance(expected, str) or len(expected) != 64):
                raise ValueError("Confirm requires the exact preview's expected_fingerprint.")
            if (not completing and not campaign_review and not isinstance(arguments.get("pending_protection"), dict)) or any(
                not isinstance(arguments.get(k), str) or not arguments[k].strip() for k in ("next_gate", "protection_reason")
            ):
                raise ValueError("Supply the reviewed pending decision, protection_reason and next_gate.")
            prior = self.position_strategy_registry.lookup(account_id, book)
            if not prior or any(prior.get(key) != value for key, value in scope.items()):
                raise ValueError("Reconciliation requires an existing reviewed plan for this exact scope.")
            if campaign_review and (not prior.get("campaign") or not isinstance(arguments.get("execution_ids"), list)):
                raise ValueError("Supply the exact new execution_ids for one existing frozen campaign.")
            replay_from, previous_step = prior, None
            superseding = bool(not completing and prior.get("mixed_reconciliation_history")
                               and prior.get("pending_protection") and prior["active_sell_count"])
            if completing:
                history = prior.get("mixed_reconciliation_history") or []
                if (not history or not isinstance(prior.get("pending_protection"), dict)
                        or prior.get("protection_classification") != "REPAIR_REQUIRED"):
                    raise ValueError("Completion requires the current mixed-history pending protection plan.")
                added = arguments.get("added_stop_ids")
                if (not isinstance(added, list) or not added
                        or not all(isinstance(s, str) and s and s == s.strip() for s in added)
                        or len(set(added)) != len(added) or not isinstance(arguments.get("source_snapshot_at"), str)):
                    raise ValueError("Completion requires the reviewed added_stop_ids and aware source_snapshot_at.")
                previous_step = history[-1]
                replay_from = previous_step["prior_plan"]

            def capture(observation=None):
                inventory, names = {}, {}
                state = self.exact_position_exposure(avanza, account_id, {book}, require_funds=True,
                                                     stop_inventory=inventory, instrument_names=names)[book]
                if (not names.get(book) or names[book] != prior.get("broker_instrument")
                        or names[book].casefold() != prior["instrument"].casefold()):
                    raise ValueError("Native holding no longer matches the prior reviewed instrument.")
                orders = []
                if state["open_buy_count"] or state["open_sell_count"]:
                    if not campaign_review or arguments["execution_ids"] or not legacy_open_buy_migration(prior, state):
                        raise ValueError("Mixed pending reconciliation requires zero native regular and fund orders.")
                    orders = self._migration_open_buy(avanza, scope)
                if campaign_review:
                    current, absent = self._campaign_stop_evidence(scope, inventory), []
                else:
                    current, absent = self.mixed_stop_evidence(scope, inventory, arguments.get("absent_stop_ids", []))
                chronology = {}
                rows, cash_ids, anchor = self._reviewed_plan_chronology(
                    avanza, account_id, book, replay_from, native_evidence=chronology, from_campaign=campaign_review,
                    observation=observation,
                )
                if campaign_review:
                    anchor = prior["campaign"]["baseline_at"]
                if campaign_review or superseding or completing and previous_step.get("transition_kind") == "PENDING_SUPERSEDED":
                    fills, earlier = self._post_review_fills(
                        rows, scope, anchor, proven_anchor_rows=campaign_baseline_day_sources(prior) if campaign_review else None,
                    )
                    chronology["excluded_pre_review_ids"] = sorted(earlier)
                else:
                    fills = [self._verified_fill(row, anchor, scope, mixed=True) for row in rows]
                    fills.sort(key=lambda row: (row["executed_at"], row["transaction_id"]))
                post = position_strategy_live_fingerprint(state)
                if any(value != state[key] for key, value in post.items()):
                    raise ValueError("Native exposure is not exactly representable in the reviewed fingerprint.")
                proof = {
                    **scope, "prior_plan_sha256": evidence_digest(prior),
                    "pre_fingerprint": position_strategy_live_fingerprint(prior), "post_fingerprint": post,
                    "chronology_anchor": anchor, "chronology_complete": True, "fills": fills,
                    "native_chronology": chronology,
                    "excluded_cash_source_ids": sorted(cash_ids), "current_stops": current, "absent_stops": absent,
                    "stop_evidence_complete": True, "intermediate_stop_lifecycle": "UNKNOWN",
                    "current_orders_verified": True, "current_orders": orders,
                    **{k: state[k] for k in ("fund_order_count", "failed_order_count", "unresolved_order_count")},
                }
                if campaign_review:
                    proof["current_stops"] = [row for row in current if row["side"] == "SELL"]
                    proof["current_buy_stops"] = [row for row in current if row["side"] == "BUY"]
                candidate = {key: prior.get(key) for key in (
                    "instrument", "ticker", "venue", "strategy_class", "horizon", "thesis", "gate", "audit_status",
                    "recommendation", "priority", "bucket", "stance", "proposed_correction",
                )}
                if completing:
                    initial = previous_step["verified_proof"]
                    if fills != initial["fills"]:
                        raise ValueError("Native execution chronology changed since pending review; cannot prove stop-only completion.")
                    survived = {row["stop_loss_id"] for row in initial["current_stops"]}
                    live = {row["stop_loss_id"] for row in current}
                    if not survived <= live or live - survived != set(added):
                        raise ValueError("Current stops must preserve every original row and add exactly the reviewed IDs.")
                    chronology.update(chronology_anchor=anchor, verified_prior_fills=fills)
                    proof.update(
                        fills=[], chronology_anchor=prior["updated_at"], replay_anchor=anchor, no_new_executions=True,
                        mixed_review_fingerprint=previous_step["fingerprint"], original_fills_sha256=evidence_digest(fills),
                        added_stop_ids=sorted(added),
                    )
                    pending = prior["pending_protection"]
                    candidate.update(
                        live_state={**post, "stock": names[book]}, protection_classification="CALIBRATED_STOP_PROFIT_LADDER",
                        protection_target_antal=pending["target_sell_antal"], retained_core_antal=pending["retained_core_antal"],
                        source_snapshot_at=arguments["source_snapshot_at"], protection_reason=arguments["protection_reason"],
                        next_gate=arguments["next_gate"],
                    )
                    return candidate, proof
                candidate.update({
                    "live_state": {**post, "stock": names[book]}, "protection_classification": "REPAIR_REQUIRED",
                    **{k: arguments[k] for k in ("protection_reason", "next_gate")},
                    **({} if campaign_review else {"pending_protection": arguments["pending_protection"]}),
                })
                return candidate, proof

            observation = {} if prior.get("campaign") else None
            candidate, proof = capture(observation)
            registration = {**candidate, **observation} if observation else candidate
            register = (self.position_strategy_registry.reconcile_campaign if campaign_review
                        else self.position_strategy_registry.complete_mixed_protection if completing
                        else self.position_strategy_registry.reconcile_mixed_position)
            result = register(
                **scope, candidate=registration, verified_proof=proof, confirm=confirmed, expected_fingerprint=expected,
                **({"execution_ids": arguments["execution_ids"]} if campaign_review else {}),
            )
            response = {**result, "dry_run": not confirmed, "broker_mutation": False, "trade_authority": False,
                        "registry_write_committed": confirmed, "governance_review_eligible": False, "snapshot_atomic": False,
                        **({"account_audit_complete": None} if result["position_strategy"]["protection_classification"] == "CALIBRATED_STOP_PROFIT_LADDER" else
                           {"complete": False, "governance_complete": False, "review_required": True})}
            if not confirmed:
                return response
            recorded = False
            try:
                entry = self.position_strategy_registry.lookup(account_id, book)
                recorded = bool(entry and entry == result["position_strategy"])
                refreshed = capture() == (candidate, proof)
                return {**response, "registry_readback_confirmed": recorded, "broker_evidence_confirmed": refreshed,
                        "metadata_readback_confirmed": recorded and refreshed}
            except Exception as exc:
                return {**response, "registry_readback_confirmed": recorded, "broker_evidence_confirmed": False,
                        "metadata_readback_confirmed": False, "post_audit_error": str(exc)}

        if tool == "avanza_position_campaign_baseline_register":
            if set(arguments) - {"tenant_session_id", "session_id", "account_id", "items", "confirm", "expected_fingerprint"}:
                raise ValueError("Supply only exact scope, baseline items, confirm and expected_fingerprint.")
            scope = self.require_exact_position_scope(arguments)
            confirmed = arguments.get("confirm", False)
            if type(confirmed) is not bool:
                raise ValueError("confirm must be a boolean.")
            self.require_mcp_metadata_write(confirmed)
            requested = arguments.get("items")
            if not isinstance(requested, list) or not requested:
                raise ValueError("items must be a nonempty array of campaign approvals.")
            items = []
            for item in requested:
                if not isinstance(item, dict):
                    raise ValueError("Campaign approval must be an object.")
                items.append({**item, "orderbook_id": native_id("orderbook_id", item.get("orderbook_id"))})
            books = {item["orderbook_id"] for item in items}
            native_terms = [] if _registry_review else None

            def capture_baselines():
                inventory = {}
                states = self.exact_position_exposure(
                    avanza, account_id, books, require_funds=True, stop_inventory=inventory, native_terms=native_terms,
                )
                for state in states.values():
                    state["active_sell_rows"] = []
                for sid, raw in sorted(inventory.items()):
                    if native_account_id(raw) != account_id or native_book_id(raw) not in books:
                        continue
                    fp = stoploss_strategy_fingerprint(stop_loss_mcp_dict(raw))
                    if fp["side"] == "SELL":
                        states[native_book_id(raw)]["active_sell_rows"].append({
                            "stop_loss_id": sid, "antal": fp["volume"], "broker_fingerprint": fp,
                        })
                for item in items:
                    if "pending_review_fingerprint" not in item:
                        continue
                    book = item["orderbook_id"]
                    exact = {**scope, "orderbook_id": book}
                    key = item["pending_review_fingerprint"]
                    try:
                        anchor = campaign_pending_anchor(self.position_strategy_registry.lookup(account_id, book), key, exact)
                        current_stops, _ = self.mixed_stop_evidence(exact, inventory, [])
                        chronology = {}
                        rows, _, stamp = self._reviewed_plan_chronology(avanza, account_id, book, anchor, native_evidence=chronology)
                        fills, earlier = self._post_review_fills(rows, exact, stamp)
                        states[book]["baseline_replay"] = {
                            **exact, "pending_review_fingerprint": key, "chronology_anchor": stamp, "fills": fills,
                            "chronology_complete": True,
                            "current_stops": current_stops,
                            "excluded_pre_review_ids": sorted(earlier), "native_chronology": chronology,
                        }
                    except ValueError as exc:
                        if is_unauthorized_http_error(exc):
                            raise
                        states[book]["baseline_replay_error"] = str(exc)
                return states

            states = capture_baselines()
            registry = self.position_strategy_registry
            result = registry.register_campaign_baselines(
                **scope, items=items, live_states=states, confirm=confirmed,
                expected_fingerprint=arguments.get("expected_fingerprint"),
            )
            if not confirmed:
                if native_terms is not None:
                    result["native_fingerprint"] = evidence_digest(sorted(native_terms))
                return result
            recorded = False
            try:
                recorded = all((registry.lookup(account_id, row["orderbook_id"]) or {}).get("campaign") == row["campaign"]
                               for row in result["items"])
                fresh = capture_baselines() == states
                return {**result, "ok": recorded and fresh, "registry_readback_confirmed": recorded,
                        "broker_evidence_confirmed": fresh}
            except Exception as exc:
                return {**result, "ok": False, "registry_readback_confirmed": recorded,
                        "broker_evidence_confirmed": False, "post_audit_error": str(exc)}

        if tool == "avanza_position_strategy_retire":
            allowed = {"tenant_session_id", "session_id", "account_id", "orderbook_id", "final_sells", "expected_fingerprint", "confirm"}
            if set(arguments) - allowed:
                raise ValueError("Retirement accepts only exact scope, final_sells, fingerprint and confirm.")
            scope = self.require_exact_position_scope(arguments)
            book = native_id("orderbook_id", arguments.get("orderbook_id"))
            scope["orderbook_id"] = book
            confirmed = arguments.get("confirm", False)
            self.require_mcp_metadata_write(confirmed)
            expected = arguments.get("expected_fingerprint")
            if confirmed and (not isinstance(expected, str) or len(expected) != 64):
                raise ValueError("Confirm requires the exact preview's expected_fingerprint.")
            prior = self.position_strategy_registry.lookup(account_id, book)
            if not prior:
                raise ValueError("Retirement requires an existing reviewed plan.")

            def evidence():
                state = self.exact_position_exposure(avanza, account_id, {book}, require_funds=True)[book]
                sources = self._verified_final_sells(avanza, account_id, book, prior, arguments.get("final_sells"))
                return {"closure_state": state, "verified_sell_sources": sources}

            before = evidence()
            result = self.position_strategy_registry.archive_closed_position(
                **scope, **before, confirm=confirmed, expected_fingerprint=expected,
            )
            response = {
                **result, "dry_run": not confirmed, "registry_write_committed": confirmed,
                "broker_mutation": False, "trade_authority": False,
            }
            if not confirmed:
                return response
            archive_matches = False
            try:
                history = self.position_strategy_registry.lookup_archive_history(**scope)
                archive_matches = bool(history and history[-1] == result
                                       and self.position_strategy_registry.lookup(account_id, book) is None)
                refreshed = evidence() == before
                return {**response, "ok": archive_matches and refreshed,
                        "archive_readback_confirmed": archive_matches, "broker_evidence_confirmed": refreshed}
            except Exception as exc:
                # Committed archive is immutable even if a later read fails.
                return {**response, "ok": False, "archive_readback_confirmed": archive_matches,
                        "broker_evidence_confirmed": False, "post_audit_error": str(exc)}

        if tool == "avanza_position_strategy_register_batch":
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_metadata_write(confirmed)
            requested_items = arguments.get("items")
            if not isinstance(requested_items, list) or not requested_items:
                raise ValueError("items must be a non-empty array.")
            pending_books = {
                native_id("order_book_id", row.get("order_book_id"), row.get("orderbook_id"))
                for row in requested_items if isinstance(row, dict) and "pending_protection" in row
            }
            if pending_books:
                self.require_exact_position_scope(arguments)
                if arguments.get("prune_stale"):
                    raise ValueError("A pending protection review cannot prune other position plans.")
            exact_pending = self.exact_position_exposure(avanza, account_id, pending_books) if pending_books else {}

            live_snapshot = self.position_strategy_live_snapshot(
                avanza,
                account_id,
                refresh=True,
                registry_books={str(item["order_book_id"]) for item in requested_items} if _registry_review else None,
            )
            if not live_snapshot["stoploss_strategy"]["complete"]:
                raise ValueError(
                    "Cannot baseline position plans while active stop-loss "
                    "strategy metadata is incomplete."
                )
            if (
                live_snapshot["stop_error_count"]
                or live_snapshot["order_error_count"]
            ):
                raise ValueError(
                    "Cannot baseline position plans while failed/error broker "
                    "rows remain."
                )
            live_states = live_snapshot["position_strategy"]["positions"]
            states_by_orderbook = {
                str(row.get("orderbook_id") or ""): row
                for row in live_states
                if row.get("orderbook_id")
            }
            candidates: list[dict[str, Any]] = []
            previews: list[dict[str, Any]] = []
            transition_prior_entries: dict[str, dict[str, Any]] = {}
            transition_requests: dict[str, dict[str, Any]] = {}
            transition_proofs: dict[str, dict[str, Any]] = {}
            inventory_reviews = {}
            seen_orderbooks: set[str] = set()
            live_fields = (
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
            plan_fields = (
                "instrument",
                "ticker",
                "venue",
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
                "no_stop_exception_evidence",
                "non_stop_eligible_evidence",
                "protection_target_antal",
                "retained_core_antal",
                "pending_protection",
                "proposed_correction",
                "audit_exception",
                "source_snapshot_at",
            )
            for index, requested in enumerate(requested_items):
                if not isinstance(requested, dict):
                    raise ValueError(f"items[{index}] must be an object.")
                orderbook_id = str(
                    requested.get("order_book_id")
                    or requested.get("orderbook_id")
                    or ""
                ).strip()
                if not orderbook_id:
                    raise ValueError(f"items[{index}].order_book_id is required.")
                missing_live_fields = [
                    field
                    for field in live_fields
                    if field not in {"account_id", "orderbook_id"}
                    and requested.get(field) is None
                ]
                if missing_live_fields:
                    raise ValueError(
                        f"items[{index}] requires exact live fields: "
                        + ", ".join(missing_live_fields)
                        + "."
                    )
                if orderbook_id in seen_orderbooks:
                    raise ValueError(
                        f"items[{index}] duplicates order_book_id {orderbook_id}."
                    )
                seen_orderbooks.add(orderbook_id)
                live_state = states_by_orderbook.get(orderbook_id)
                if live_state is None:
                    raise ValueError(
                        f"items[{index}] order_book_id {orderbook_id!r} is not "
                        "currently held and has no active stop or open order in "
                        "the exact account."
                    )
                expected = {
                    "account_id": account_id,
                    "orderbook_id": orderbook_id,
                    **{
                        field: requested.get(field)
                        for field in live_fields
                        if field not in {"account_id", "orderbook_id"}
                    },
                }
                expected_fingerprint = position_strategy_live_fingerprint(expected)
                actual_fingerprint = position_strategy_live_fingerprint(live_state)
                if orderbook_id in exact_pending:
                    if not isinstance(requested["pending_protection"], dict):
                        raise ValueError("pending_protection must be an object.")
                    if any(type(requested.get(field)) not in (int, float)
                           or exact_pending[orderbook_id][field] != requested[field]
                           or exact_pending[orderbook_id][field] != actual_fingerprint[field]
                           for field in live_fields if field not in {"account_id", "orderbook_id"}):
                        raise ValueError("Pending protection does not exactly match fresh native position exposure.")
                mismatches = [
                    field
                    for field in live_fields
                    if expected_fingerprint.get(field)
                    != actual_fingerprint.get(field)
                ]
                if mismatches:
                    raise ValueError(
                        f"items[{index}] does not exactly match live position "
                        f"{orderbook_id}: {', '.join(mismatches)}."
                    )
                requested_instrument = str(
                    requested.get("instrument") or ""
                ).strip()
                live_instrument = str(live_state.get("stock") or "").strip()
                if (
                    not requested_instrument
                    or requested_instrument.casefold() != live_instrument.casefold()
                ):
                    raise ValueError(
                        f"items[{index}].instrument must exactly match live "
                        f"instrument {live_instrument!r}."
                    )
                candidate = {
                    "live_state": live_state,
                    **{field: requested.get(field) for field in plan_fields},
                    "preserve_audit_exception_fingerprint": bool(
                        requested.get(
                            "preserve_audit_exception_fingerprint",
                            False,
                        )
                    ),
                }
                if "verified_exposure_review" in requested or "exposure_review_history" in requested:
                    raise ValueError("Native exposure review evidence cannot be supplied by the caller.")
                transition = requested.get("campaign_transition")
                split_sale = isinstance(transition, dict) and "source_transactions" in transition
                has_history = live_state.get("campaign_history_count", 0) or live_state.get("mixed_reconciliation_count", 0)
                has_campaign = (live_state.get("position_strategy") or {}).get("campaign") is not None
                prior_entry = self.position_strategy_registry.lookup(account_id, orderbook_id) if transition or has_history or has_campaign else None
                reviewed_sale = bool(transition is not None and prior_entry and prior_entry.get("campaign") and (
                    prior_entry.get("mixed_reconciliation_history") or prior_entry.get("exposure_review_history")
                    or actual_fingerprint["active_sell_count"] and prior_entry["campaign"].get("baseline_at")))
                refresh_inventory = bool((has_history or has_campaign) and prior_entry and transition is None
                                         and not requested.get("preserve_audit_exception_fingerprint")
                                         and position_strategy_live_fingerprint(prior_entry) != actual_fingerprint)
                observation = {} if has_campaign and (transition is not None or refresh_inventory) else None
                if reviewed_sale or refresh_inventory or split_sale:
                    if not prior_entry:
                        raise ValueError("A campaign transition or inventory refresh requires an existing reviewed plan.")
                    exact_scope = {**self.require_exact_position_scope(arguments), "orderbook_id": orderbook_id}
                    proof = self.verified_position_review(
                        avanza, exact_scope, prior_entry, campaign_review=refresh_inventory and has_campaign, split_sale=split_sale,
                        observation=observation,
                    )
                    if proof["post_fingerprint"] != actual_fingerprint:
                        raise ValueError("Native exposure changed during the position review.")
                    if reviewed_sale or refresh_inventory:
                        candidate["verified_exposure_review"] = proof
                    if refresh_inventory:
                        inventory_reviews[orderbook_id] = (exact_scope, prior_entry, proof)
                if transition is not None:
                    if not isinstance(transition, dict):
                        raise ValueError(f"items[{index}].campaign_transition must be an object.")
                    if not isinstance(prior_entry, dict):
                        raise ValueError("Campaign transition requires an existing reviewed plan.")
                    transition_prior_entries[orderbook_id] = prior_entry
                    transition_requests[orderbook_id] = transition
                    candidate["campaign_transition"] = transition
                    if split_sale:
                        candidate["verified_sell_source"] = proof
                    elif reviewed_sale:
                        if len(proof["fills"]) != 1 or proof["sell_count"] != 1:
                            raise ValueError("A mixed campaign transition requires one independent new native SELL.")
                        candidate["verified_sell_source"] = {**proof["fills"][0],
                            "intervening_source_ids": [proof["fills"][0]["transaction_id"]]}
                    else:
                        candidate["verified_sell_source"] = self.verified_campaign_sell_source(
                            avanza, account_id=account_id, orderbook_id=orderbook_id,
                            transition=transition, prior_entry=prior_entry,
                            observation=observation,
                        )
                    transition_proofs[orderbook_id] = proof if reviewed_sale or split_sale else candidate["verified_sell_source"]
                if observation:
                    candidate.update(observation)
                candidates.append(candidate)
                previews.append(
                    {
                        "index": index,
                        "account_id": account_id,
                        "orderbook_id": orderbook_id,
                        "instrument": live_instrument,
                        "holding": actual_fingerprint["holding"],
                        "active_buy_volume": actual_fingerprint[
                            "active_buy_volume"
                        ],
                        "active_sell_volume": actual_fingerprint[
                            "active_sell_volume"
                        ],
                        "open_buy_volume": actual_fingerprint["open_buy_volume"],
                        "open_sell_volume": actual_fingerprint[
                            "open_sell_volume"
                        ],
                        "strategy_class": requested.get("strategy_class"),
                        "priority": requested.get("priority"),
                        "next_gate": requested.get("next_gate"),
                        "protection_classification": requested.get(
                            "protection_classification"
                        ),
                        "protection_reason": requested.get("protection_reason"),
                        "no_stop_exception_evidence": requested.get(
                            "no_stop_exception_evidence"
                        ),
                        "non_stop_eligible_evidence": requested.get(
                            "non_stop_eligible_evidence"
                        ),
                        "protection_target_antal": requested.get(
                            "protection_target_antal"
                        ),
                        "retained_core_antal": requested.get(
                            "retained_core_antal"
                        ),
                        "pending_protection": requested.get("pending_protection"),
                        "preserve_audit_exception_fingerprint": bool(
                            requested.get(
                                "preserve_audit_exception_fingerprint",
                                False,
                            )
                        ),
                        "campaign_transition_id": (
                            transition.get("transition_id")
                            if isinstance(transition, dict)
                            else None
                        ),
                        "verified_sell_source_id": (
                            candidate["verified_sell_source"].get("transaction_id")
                            if isinstance(transition, dict)
                            else None
                        ),
                        **({"verified_sell_source_ids": proof["intervening_source_ids"]} if split_sale else {}),
                    }
                )

            validated_entries = self.preview_existing_position_strategies(
                candidates,
                source="MCP_REVIEWED_CLEAN_SHEET",
            )
            for preview, entry in zip(previews, validated_entries, strict=True):
                preview["recorded_holding_after_write"] = entry["holding"]
                if preview["orderbook_id"] in inventory_reviews:
                    proof = inventory_reviews[preview["orderbook_id"]][2]
                    label = "mixed_inventory_refresh" if proof["sell_count"] else "non_sale_refresh"
                    preview[label] = {"chronology_anchor": proof["chronology_anchor"], "sell_count": proof["sell_count"],
                                      "transaction_window": proof["native_chronology"]["date_range"]}

            if not confirmed:
                result = {
                    "dry_run": True,
                    "broker_mutation": False,
                    "account_id": account_id,
                    "count": len(previews),
                    "items": previews,
                }
                if _registry_review:
                    # Bind observed terms/history, not transient preview timestamps.
                    result["native_fingerprint"] = evidence_digest({
                        "native_terms": live_snapshot["native_terms"],
                        "positions": [canonical_position(c["live_state"]) for c in candidates],
                        "transitions": transition_proofs,
                        "inventory": {book: proof for book, (_, _, proof) in inventory_reviews.items()},
                    })
                return result

            self.ensure_position_strategy_registry_writable()
            entries = self.persist_existing_position_strategies(
                candidates,
                source="MCP_REVIEWED_CLEAN_SHEET",
            )
            try:
                post_audit = self.position_strategy_live_snapshot(
                    avanza,
                    account_id,
                    refresh=True,
                    prune_stale=bool(arguments.get("prune_stale", False)),
                )
            except Exception as exc:
                # The registry write already committed. Return this fact even if
                # broker readback fails, so callers resolve state instead of retrying.
                return {
                    "ok": False,
                    "dry_run": False,
                    "broker_mutation": False,
                    "account_id": account_id,
                    "registered_count": len(entries),
                    "registry_write_committed": True,
                    "campaign_transition_readback_confirmed": False,
                    **{("mixed_inventory_refresh" if p["sell_count"] else "non_sale_refresh") + "_readback_confirmed": False
                       for _, _, p in inventory_reviews.values()},
                    "post_audit_available": False,
                    "post_audit_error": str(exc),
                }
            audited_rows = {
                str(row.get("orderbook_id")): row
                for row in post_audit.get("position_strategy", {}).get("positions", [])
                if isinstance(row, dict)
            }
            refresh_readback = []
            for book, (scope, prior, proof) in inventory_reviews.items():
                try:
                    recorded = self.position_strategy_registry.lookup(account_id, book)
                    registry_ok = bool(recorded and recorded.get("exposure_review_history")
                                       and recorded["exposure_review_history"][-1]["proof"] == proof)
                    broker_ok = self.verified_position_review(avanza, scope, prior, campaign_review=prior.get("campaign") is not None) == proof
                    refresh_readback.append({"orderbook_id": book, "sell_count": proof["sell_count"], "confirmed": registry_ok and broker_ok})
                except Exception as exc:
                    refresh_readback.append({"orderbook_id": book, "sell_count": proof["sell_count"], "confirmed": False, "readback_error": str(exc)})
            refresh_ok = all(row["confirmed"] for row in refresh_readback)
            refresh_results = {}
            for label, mixed in (("non_sale_refresh", False), ("mixed_inventory_refresh", True)):
                rows = [r for r in refresh_readback if bool(r["sell_count"]) == mixed]
                if rows:
                    refresh_results.update({label + "_readback": rows, label + "_readback_confirmed": all(r["confirmed"] for r in rows)})
            transition_readback = []
            for preview, entry in zip(previews, entries, strict=True):
                transition_id = preview.get("campaign_transition_id")
                if transition_id is None:
                    continue
                orderbook_id = str(preview["orderbook_id"])
                recorded = (
                    audited_rows.get(orderbook_id, {}).get(
                        "latest_campaign_transition"
                    )
                    or {}
                )
                registry_confirmed = (
                    recorded.get("transition_id") == transition_id
                    and (recorded == entry["campaign_history"][-1]
                         if "verified_sell_source_ids" in preview else
                         recorded.get("source_transaction_id") == preview["verified_sell_source_id"])
                )
                try:
                    if "post_fingerprint" in transition_proofs[orderbook_id]:
                        post_write_proof = self.verified_position_review(
                            avanza, {**self.require_exact_position_scope(arguments), "orderbook_id": orderbook_id},
                            transition_prior_entries[orderbook_id],
                            split_sale="verified_sell_source_ids" in preview,
                        )
                    else:
                        post_write_proof = self.verified_campaign_sell_source(
                            avanza, account_id=account_id, orderbook_id=orderbook_id,
                            transition=transition_requests[orderbook_id], prior_entry=transition_prior_entries[orderbook_id],
                        )
                    chronology_confirmed = (
                        post_write_proof == transition_proofs[orderbook_id]
                    )
                    chronology_error = None if chronology_confirmed else "Broker chronology changed after the registry write."
                except Exception as exc:
                    chronology_confirmed = False
                    chronology_error = str(exc)
                transition_readback.append(
                    {
                        "account_id": account_id,
                        "orderbook_id": orderbook_id,
                        "transition_id": transition_id,
                        **({"source_transaction_ids": preview["verified_sell_source_ids"]} if "verified_sell_source_ids" in preview
                           else {"source_transaction_id": preview["verified_sell_source_id"]}),
                        "registry_confirmed": registry_confirmed,
                        "chronology_readback_confirmed": chronology_confirmed,
                        "chronology_readback_error": chronology_error,
                        "confirmed": registry_confirmed and chronology_confirmed,
                    }
                )
            transition_readback_confirmed = all(
                row["confirmed"] for row in transition_readback
            )
            return {
                **post_audit,
                "ok": bool(post_audit["complete"] and transition_readback_confirmed and refresh_ok),
                "dry_run": False,
                "broker_mutation": False,
                "account_id": account_id,
                "registered_count": len(entries),
                "registry_write_committed": True,
                "campaign_transition_readback": transition_readback,
                "campaign_transition_readback_confirmed": transition_readback_confirmed,
                **refresh_results,
                "post_audit_available": True,
                "prune_stale": bool(arguments.get("prune_stale", False)),
            }

        if tool == "avanza_open_orders":
            return self.open_orders_snapshot(
                avanza,
                account_id,
                orderbook_id=mcp_orderbook_filter(arguments),
                instrument_name=str(arguments.get("instrument_name") or "") or None,
                side=str(arguments.get("side") or "") or None,
                status=str(arguments.get("status") or "") or None,
                compact=bool(arguments.get("compact", False)),
                refresh=bool(arguments.get("refresh", False)),
            )

        if tool == "avanza_open_orders_raw":
            include_raw = bool(arguments.get("include_raw", False))
            return self.open_orders_snapshot(
                avanza,
                account_id,
                include_raw=include_raw,
                orderbook_id=mcp_orderbook_filter(arguments),
                instrument_name=str(arguments.get("instrument_name") or "") or None,
                side=str(arguments.get("side") or "") or None,
                status=str(arguments.get("status") or "") or None,
                compact=bool(arguments.get("compact", False)),
                refresh=bool(arguments.get("refresh", False)),
            )

        if tool == "avanza_ongoing_orders":
            filters = {
                "orderbook_id": mcp_orderbook_filter(arguments),
                "instrument_name": str(arguments.get("instrument_name") or "") or None,
                "side": str(arguments.get("side") or "") or None,
                "status": str(arguments.get("status") or "") or None,
                "compact": bool(arguments.get("compact", False)),
                "refresh": bool(arguments.get("refresh", False)),
            }
            stops = self.stoploss_snapshot(avanza, account_id, **filters)
            orders = self.open_orders_snapshot(avanza, account_id, **filters)
            return {
                "account_id": account_id or None,
                "stoplosses": stops["stoplosses"],
                "open_orders": orders["orders"],
                "fund_orders": orders["fund_orders"],
                "fund_order_count": orders["fund_order_count"],
                "fund_orders_available": orders["fund_orders_available"],
                "paper_orders": (
                    paper_orders(self.paper_session, account_id or None, active_only=True)
                    if arguments.get("include_paper", True)
                    else []
                ),
            }

        if tool == "avanza_transactions":
            transactions_from = parse_optional_iso_date(
                arguments.get("transactions_from")
                or arguments.get("changed_since")
                or arguments.get("from")
                or arguments.get("date"),
                label="transactions_from",
            )
            transactions_to = parse_optional_iso_date(
                arguments.get("transactions_to") or arguments.get("to") or arguments.get("date"),
                label="transactions_to",
            )
            return self.transactions_snapshot(
                avanza,
                account_id,
                orderbook_id=mcp_orderbook_filter(arguments),
                instrument_name=str(arguments.get("instrument_name") or "") or None,
                side=str(arguments.get("side") or "") or None,
                status=str(arguments.get("status") or "") or None,
                transactions_from=transactions_from,
                transactions_to=transactions_to,
                types=arguments.get("types"),
                isin=str(arguments.get("isin", "") or "") or None,
                max_elements=int(arguments.get("max_elements", 1000)),
                executed_only=bool(arguments.get("executed_only", True)),
                compact=bool(arguments.get("compact", False)),
                include_raw=bool(arguments.get("include_raw", False)),
                include_rows=_bool_option(arguments, "include_rows"),
            )

        if tool == "avanza_live_snapshot":
            account_id = account_id or self.require_selected_account_id()
            sections = LIVE_SNAPSHOT_SECTIONS
            if "sections" in arguments:
                sections = arguments["sections"]
                if (not isinstance(sections, list) or not sections
                        or any(name not in LIVE_SNAPSHOT_SECTIONS for name in sections)
                        or len(set(sections)) != len(sections)):
                    raise ValueError("sections must be a non-empty array of unique snapshot section names.")
            filters = {
                "orderbook_id": mcp_orderbook_filter(arguments),
                "instrument_name": str(arguments.get("instrument_name") or "") or None,
                "side": str(arguments.get("side") or "") or None,
                "status": str(arguments.get("status") or "") or None,
            }
            compact = _bool_option(arguments, "compact", default=False)
            refresh = _bool_option(arguments, "refresh", default=False)
            result = {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "account_id": account_id,
                "read_write": self.mcp_write_enabled,
                "paper_supported": True,
                "paper_trading_enabled": self.paper_mode_enabled,
                "live_trading_allowed_for_this_session": self.account_live_trading_authorized(account_id),
                "live_trading_allowed_for_account": self.account_live_trading_authorized(account_id),
                "poll_interval_seconds": LIVE_REFRESH_SECONDS,
            }
            if "sections" in arguments:
                result["omitted_sections"] = [name for name in LIVE_SNAPSHOT_SECTIONS if name not in sections]
            if "capabilities" in sections:
                result["capabilities"] = self.mcp_status_payload(account_id=account_id)
            if "portfolio" in sections or "realtime_quotes" in sections:
                _, items = self.filtered_portfolio_items(
                    avanza, account_id, orderbook_id=filters["orderbook_id"],
                    instrument_name=filters["instrument_name"], refresh=refresh,
                )
                if "portfolio" in sections:
                    result["portfolio"] = self.portfolio_from_items(account_id, items, compact=compact)
                if "realtime_quotes" in sections:
                    result["realtime_quotes"] = self.realtime_quotes_from_items(items)
            if "stoplosses" in sections:
                result["stoplosses"] = self.stoploss_snapshot(avanza, account_id, **filters, compact=compact, refresh=refresh)
            if "open_orders" in sections:
                result["open_orders"] = self.open_orders_snapshot(avanza, account_id, **filters, compact=compact, refresh=refresh)
            for name, read in (("paper_orders", paper_orders), ("paper_positions", paper_positions), ("paper_trades", paper_trades)):
                if name in sections:
                    result[name] = _paper_rows(read(self.paper_session, account_id), **filters)
            return result

        if tool == "avanza_position":
            requested_orderbook = str(arguments["orderbook_id"])
            snapshot = self.portfolio_snapshot(
                avanza,
                account_id,
                orderbook_id=requested_orderbook,
                compact=bool(arguments.get("compact", False)),
            )
            return {
                "account_id": account_id or None,
                "orderbook_id": requested_orderbook,
                "position": snapshot["positions"][0] if snapshot["positions"] else None,
            }

        if tool == "avanza_instrument_stoplosses":
            return self.stoploss_snapshot(
                avanza,
                account_id,
                orderbook_id=str(arguments["orderbook_id"]),
                side=str(arguments.get("side") or "") or None,
                status=str(arguments.get("status") or "") or None,
                compact=bool(arguments.get("compact", False)),
                refresh=bool(arguments.get("refresh", False)),
            )

        if tool == "avanza_instrument_open_orders":
            return self.open_orders_snapshot(
                avanza,
                account_id,
                include_raw=bool(arguments.get("include_raw", False)),
                orderbook_id=str(arguments["orderbook_id"]),
                side=str(arguments.get("side") or "") or None,
                status=str(arguments.get("status") or "") or None,
                compact=bool(arguments.get("compact", False)),
                refresh=bool(arguments.get("refresh", False)),
            )

        if tool == "avanza_instrument_transactions":
            transactions_from = parse_optional_iso_date(
                arguments.get("transactions_from") or arguments.get("changed_since") or arguments.get("from") or arguments.get("date"),
                label="transactions_from",
            )
            transactions_to = parse_optional_iso_date(arguments.get("transactions_to") or arguments.get("to") or arguments.get("date"), label="transactions_to")
            return self.transactions_snapshot(
                avanza,
                account_id,
                orderbook_id=str(arguments["orderbook_id"]),
                side=str(arguments.get("side") or "") or None,
                status=str(arguments.get("status") or "") or None,
                transactions_from=transactions_from,
                transactions_to=transactions_to,
                max_elements=int(arguments.get("max_elements", 1000)),
                executed_only=bool(arguments.get("executed_only", True)),
                compact=bool(arguments.get("compact", False)),
                include_raw=bool(arguments.get("include_raw", False)),
                include_rows=_bool_option(arguments, "include_rows"),
            )

        if tool == "avanza_instrument_state":
            return self.instrument_state_snapshot(
                avanza,
                account_id,
                str(arguments["orderbook_id"]),
                transactions_from=parse_optional_iso_date(
                    arguments.get("transactions_from") or arguments.get("changed_since") or arguments.get("from") or arguments.get("date"),
                    label="transactions_from",
                ),
                transactions_to=parse_optional_iso_date(arguments.get("transactions_to") or arguments.get("to") or arguments.get("date"), label="transactions_to"),
                include_raw_orders=bool(arguments.get("include_raw", True)),
            )

        if tool == "avanza_venue_state":
            tenant_session_id = str(arguments.get("tenant_session_id") or arguments.get("session_id") or "").strip()
            exact_account_id = str(arguments.get("account_id") or "").strip()
            orderbook_id = str(arguments.get("orderbook_id") or "").strip()
            if not tenant_session_id or not exact_account_id or not orderbook_id:
                raise ValueError("Venue evidence requires explicit tenant_session_id, account_id and orderbook_id.")
            if tenant_session_id != str(self.active_session_id or ""):
                raise ValueError("Venue tenant scope does not match the authenticated session.")
            tenant = self.tenant_session_by_id(tenant_session_id)
            if not any(str(account.get("id")) == exact_account_id for account in tenant.accounts):
                raise ValueError("Venue account does not belong to the authenticated tenant session.")
            payload = self.quote_payload_for_order_book(orderbook_id, refresh=bool(arguments.get("refresh", True)))
            raw_quote = payload.get("quote") if isinstance(payload, dict) and isinstance(payload.get("quote"), dict) else payload
            raw_quote = raw_quote if isinstance(raw_quote, dict) else {}
            quote = broker_listing(orderbook_id, payload)
            guide = broker_listing(orderbook_id, read_market_guide(avanza, orderbook_id))
            orderbook_data = read_broker_orderbook(avanza, orderbook_id)
            orderbook_received_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            book = broker_listing(orderbook_id, orderbook_data, require_root=True)
            identity_conflict = broker_listings_conflict(quote, guide, book)
            # Listing identity can come from the exact order book. Trading
            # status and eligibility cannot inherit that response's identity.
            symbol = "" if identity_conflict else quote.symbol or guide.symbol or book.symbol
            market = "" if identity_conflict else quote.market or guide.market or book.market
            raw_updated = raw_quote.get("updated")
            if raw_updated is None and isinstance(payload, dict):
                raw_updated = payload.get("updated")
            if raw_updated is None:
                raw_updated = raw_quote.get("timeOfLast") or (payload.get("timeOfLast") if isinstance(payload, dict) else None)
            broker_as_of = iso_from_any_timestamp(raw_updated)
            broker_evidence = {
                "source": "AUTHENTICATED_AVANZA_MARKETDATA" if quote.identity == "EXACT" and not identity_conflict else None,
                "tenant_session_id": tenant_session_id,
                "account_id": exact_account_id,
                "orderbook_id": orderbook_id,
                "symbol": symbol,
                "market": market,
                "as_of": broker_as_of,
                "status": raw_quote.get("tradingStatus") or (payload.get("tradingStatus") if isinstance(payload, dict) else None),
                "buyable": None,
                "sellable": None,
            }
            # The orderbook's own status has no account/side scope.
            status_value = orderbook_data.get("orderbookStatus")
            status_field = "orderbookStatus" if isinstance(status_value, str) and status_value.strip() else None
            status_time_field = None
            status_as_of = None
            for key in (
                "orderbookStatusUpdatedAt", "orderbookStatusUpdated", "orderbookStatusTimestamp",
                "orderbookStatusTime", "statusUpdatedAt", "statusTimestamp",
            ) if status_field else ():
                raw_status_time = orderbook_data.get(key)
                if raw_status_time is None:
                    continue
                status_time_field = key
                try:
                    if isinstance(raw_status_time, datetime):
                        candidate = raw_status_time
                    elif type(raw_status_time) in (int, float):
                        normalized = iso_from_any_timestamp(raw_status_time)
                        candidate = datetime.fromisoformat(normalized) if normalized else None
                    elif isinstance(raw_status_time, str):
                        candidate = datetime.fromisoformat(raw_status_time.strip().replace("Z", "+00:00"))
                    else:
                        candidate = None
                    if candidate is not None and candidate.tzinfo is not None and candidate.utcoffset() is not None:
                        status_as_of = candidate.astimezone(timezone.utc).isoformat(timespec="seconds")
                except (TypeError, ValueError, OverflowError):
                    pass
                break

            # Show only bounded field names and types to diagnose alternate
            # broker schemas. Do not copy values or promote these fields into
            # account/side scoped trading evidence.
            def safe_field_name(value: Any) -> bool:
                return (
                    isinstance(value, str)
                    and 1 <= len(value) <= 48
                    and value.isascii()
                    and value[0].isalpha()
                    and value.replace("_", "").isalnum()
                )

            def venue_field_type(value: Any) -> str:
                if value is None:
                    return "NULL"
                if isinstance(value, bool):
                    return "BOOLEAN"
                if isinstance(value, (int, float)):
                    return "NUMBER"
                if isinstance(value, str):
                    return "TEXT"
                if isinstance(value, dict):
                    return "OBJECT"
                if isinstance(value, (list, tuple)):
                    return "ARRAY"
                return "OTHER"

            relevant_field_fragments = (
                "status", "trad", "halt", "session", "buyab", "sellab",
                "updat", "timestamp", "time", "market",
            )
            field_inventory: list[dict[str, str]] = []
            for outer_key, outer_value in orderbook_data.items():
                if not safe_field_name(outer_key):
                    continue
                if any(fragment in outer_key.lower() for fragment in relevant_field_fragments):
                    field_inventory.append({"path": outer_key, "value_type": venue_field_type(outer_value)})
                if isinstance(outer_value, dict):
                    for inner_key, inner_value in outer_value.items():
                        if safe_field_name(inner_key) and any(
                            fragment in inner_key.lower() for fragment in relevant_field_fragments
                        ):
                            field_inventory.append({
                                "path": f"{outer_key}.{inner_key}",
                                "value_type": venue_field_type(inner_value),
                            })
            field_inventory.sort(key=lambda row: row["path"])
            field_inventory_truncated = len(field_inventory) > 48
            venue_now = datetime.now(timezone.utc)
            official = (
                fetch_official_us_venue_evidence(now=venue_now, symbol=symbol, market=market)
                if bool(arguments.get("official_sources", True))
                else {"calendar_evidence": None, "halt_evidence": None,
                      "listing_evidence": {"state": "UNKNOWN", "error": "OFFICIAL_SOURCES_NOT_REQUESTED"},
                      "halt_rss_diagnostic": None, "official_sources": []}
            )
            assessment_now = datetime.now(timezone.utc)
            # A fetch can consume the broker status's entire 15-second age
            # allowance. Assess against completion time, never request start.
            if venue_now.astimezone(ZoneInfo("America/New_York")).date() != assessment_now.astimezone(ZoneInfo("America/New_York")).date():
                official["calendar_evidence"] = None
                official["listing_evidence"] = {"state": "UNKNOWN", "error": "OFFICIAL_SESSION_DATE_CROSSED_DURING_FETCH"}
            result = assess_us_equity_venue_state(
                now=assessment_now,
                tenant_session_id=tenant_session_id,
                account_id=exact_account_id,
                orderbook_id=orderbook_id,
                symbol=symbol,
                market=market,
                side=str(arguments.get("side") or ""),
                broker_evidence=broker_evidence,
                calendar_evidence=official["calendar_evidence"],
                halt_evidence=official["halt_evidence"],
            )
            result["listing_evidence"] = official["listing_evidence"]
            result["halt_rss_diagnostic"] = official.get("halt_rss_diagnostic")
            result["official_sources"] = official["official_sources"]
            if official["listing_evidence"].get("state") != "EXACT_LISTED":
                result["blockers"].append("OFFICIAL_LISTING_UNVERIFIED")
                result["ready_for_regular_order"] = False
            result["broker_quote_error"] = None if isinstance(payload, dict) else "BROKER_QUOTE_UNAVAILABLE"
            result["broker_identity_conflict"] = identity_conflict
            result["broker_quote_identity"] = quote.identity
            result["broker_guide_identity"] = guide.identity
            result["broker_quote_timestamp_source"] = "RAW_BROKER_UPDATED_OR_TIME_OF_LAST" if broker_as_of else "UNAVAILABLE"
            result["broker_orderbook_diagnostic"] = {
                "source": "AUTHENTICATED_AVANZA_ORDERBOOK" if orderbook_data else None,
                "route_available": bool(orderbook_data),
                "received_at": orderbook_received_at,
                "identity": book.identity,
                "observed_orderbook_ids": sorted(book.ids),
                "used_for_listing_identity": not identity_conflict and bool(
                    (book.symbol and not (quote.symbol or guide.symbol))
                    or (book.market and not (quote.market or guide.market))
                ),
                "status_field": status_field,
                "status_value": status_value.strip()[:64] if status_field else None,
                "status_as_of_field": status_time_field,
                "status_as_of": status_as_of,
                "field_inventory_scope": "ROOT_AND_ONE_LEVEL_NESTED",
                "field_inventory": field_inventory[:48],
                "field_inventory_truncated": field_inventory_truncated,
                "account_scope_verified": False,
                "side_eligibility_verified": False,
                "used_for_readiness": False,
            }
            return result

        if tool == "avanza_protection_gaps":
            excludes_raw = arguments.get("exclude_orderbook_ids") or []
            excludes = [str(item) for item in excludes_raw] if isinstance(excludes_raw, list) else []
            return self.protection_gaps_snapshot(
                avanza,
                account_id,
                exclude_orderbook_ids=excludes,
                exclude_eth=bool(arguments.get("exclude_eth", False)),
                coverage_target_percent=(
                    float(arguments["coverage_target_percent"])
                    if arguments.get("coverage_target_percent") is not None
                    else None
                ),
                coverage_targets=arguments.get("coverage_targets"),
                exclude_non_stop_eligible=bool(
                    arguments.get("exclude_non_stop_eligible", True)
                ),
            )

        if tool == "avanza_sold_today_buyback_state":
            return self.sold_today_buyback_state_snapshot(
                avanza,
                account_id,
                trade_date=parse_optional_iso_date(arguments.get("date"), label="date"),
                tight_trigger_percent_max=float(arguments.get("tight_trigger_percent_max", 8.0)),
            )

        if tool == "avanza_recovery_reachability":
            include_rows = _bool_option(arguments, "include_rows")
            recovery = self.recovery_reachability_snapshot(
                avanza,
                account_id,
                max_fixed_distance_percent=float(
                    arguments.get("max_fixed_distance_percent", 15.0)
                ),
                max_practical_fixed_distance_percent=float(
                    arguments.get("max_practical_fixed_distance_percent", 8.0)
                ),
                max_reversal_trigger_percent=float(
                    arguments.get("max_reversal_trigger_percent", 4.0)
                ),
            )
            if not include_rows:
                recovery["omitted_row_count"] = len(recovery.pop("rows"))
                recovery["returned_row_count"] = 0
            return recovery

        if tool == "avanza_recent_fills_needing_protection":
            return self.recent_fills_needing_protection_snapshot(
                avanza,
                account_id,
                since=parse_optional_iso_date(arguments.get("since"), label="since"),
                exclude_eth=bool(arguments.get("exclude_eth", True)),
                coverage_target_percent=(
                    float(arguments["coverage_target_percent"])
                    if arguments.get("coverage_target_percent") is not None
                    else None
                ),
                coverage_targets=arguments.get("coverage_targets"),
            )

        if tool == "avanza_verify_no_raw_failed_orders":
            ids_raw = arguments.get("orderbook_ids") or []
            ids = [str(item) for item in ids_raw] if isinstance(ids_raw, list) else []
            return self.verify_no_raw_failed_orders_snapshot(avanza, account_id, orderbook_ids=ids)

        if tool == "avanza_verify_protection":
            ids_raw = arguments.get("orderbook_ids") or []
            ids = [str(item) for item in ids_raw] if isinstance(ids_raw, list) else []
            return self.verify_protection_snapshot(
                avanza,
                account_id,
                orderbook_ids=ids,
                full_holding=bool(arguments.get("full_holding", True)),
                exclude_eth=bool(arguments.get("exclude_eth", True)),
                coverage_target_percent=(
                    float(arguments["coverage_target_percent"])
                    if arguments.get("coverage_target_percent") is not None
                    else None
                ),
                coverage_targets=arguments.get("coverage_targets"),
                exclude_orderbook_ids=[str(item) for item in (arguments.get("exclude_orderbook_ids") or [])],
                exclude_non_stop_eligible=bool(arguments.get("exclude_non_stop_eligible", True)),
            )

        if tool == "avanza_realtime_quotes":
            account_id = account_id or self.require_selected_account_id()
            return {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "account_id": account_id,
                "poll_interval_seconds": LIVE_REFRESH_SECONDS,
                "quotes": self.realtime_quotes_snapshot(account_id),
            }

        if tool == "avanza_orderbook_quotes":
            raw_ids = arguments.get("orderbook_ids")
            if not isinstance(raw_ids, list) or not raw_ids:
                raise ValueError("orderbook_ids must be a non-empty array.")
            return self.orderbook_quotes_snapshot(
                [str(item).strip() for item in raw_ids if str(item).strip()],
                fields=arguments.get("fields") if isinstance(arguments.get("fields"), list) else None,
                refresh=bool(arguments.get("refresh", True)),
            )

        if tool == "avanza_market_movers":
            country_codes_raw = arguments.get("countryCodes", ["SE"])
            market_places_raw = arguments.get("marketPlaces")
            min_price = utils.scalar_number(arguments.get("min_price"))
            min_total_value_traded = utils.scalar_number(arguments.get("min_total_value_traded"))
            limit = int(arguments.get("limit", 30))
            country_codes = [str(item).strip().upper() for item in country_codes_raw if str(item).strip()] if isinstance(country_codes_raw, list) else ["SE"]
            market_places = [str(item).strip() for item in market_places_raw if str(item).strip()] if isinstance(market_places_raw, list) else []

            gainers_losers_payload = payload_to_json_safe(
                avanza_ext.avanza_private_post(
                    avanza,
                    "/_api/market-stock-filter/stocks/gainers-losers",
                    body={
                        "filter": {
                            "countryCodes": country_codes,
                            "marketPlaces": market_places,
                            "sectors": [],
                        }
                    },
                )
            )
            filter_options_payload = payload_to_json_safe(
                avanza_ext.avanza_private_get(
                    avanza,
                    "/_api/market-stock-filter/stocks/filter-options",
                    options={"countryCodes": country_codes},
                )
            )
            if not isinstance(gainers_losers_payload, dict):
                gainers_losers_payload = {}

            gainers_rows = movers_rows_from_payload(gainers_losers_payload.get("gainers"))
            losers_rows = movers_rows_from_payload(gainers_losers_payload.get("losers"))
            gainers_rows = filter_mover_rows(
                gainers_rows,
                min_price=min_price,
                min_total_value_traded=min_total_value_traded,
                limit=limit,
            )
            losers_rows = filter_mover_rows(
                losers_rows,
                min_price=min_price,
                min_total_value_traded=min_total_value_traded,
                limit=limit,
            )
            losers_rows.sort(key=lambda item: utils.scalar_number(item.get("one_day_change_percent")) or 0.0)
            for row in gainers_rows + losers_rows:
                orderbook_id = str(row.get("orderbook_id") or "").strip()
                if not orderbook_id:
                    continue
                self._cache_orderbook_metadata(
                    orderbook_id,
                    {
                        "orderbook_id": orderbook_id,
                        "name": row.get("name"),
                        "ticker": row.get("ticker"),
                        "market": row.get("market"),
                        "currency": row.get("currency"),
                        "currency_source": row.get("currency_source"),
                        "currency_verified": row.get("currency_verified"),
                        "currency_orderbook_id": row.get("currency_orderbook_id"),
                        "_currency_evidence_token": row.get("_currency_evidence_token"),
                        "_currency_evidence_payload_sha256": row.get("_currency_evidence_payload_sha256"),
                        "currency_conflicts": row.get("currency_conflicts"),
                        "country_code": row.get("country"),
                        "instrument_type": row.get("instrument_type"),
                    },
                )
                row.pop("_currency_evidence_token", None)
                row.pop("_currency_evidence_payload_sha256", None)
            return {
                "countryCodes": country_codes,
                "marketPlaces": market_places,
                "min_price": min_price,
                "min_total_value_traded": min_total_value_traded,
                "numberOfGainers": int(gainers_losers_payload.get("numberOfGainers") or len(gainers_rows)),
                "numberOfLosers": int(gainers_losers_payload.get("numberOfLosers") or len(losers_rows)),
                "numberOfNeutrals": int(gainers_losers_payload.get("numberOfNeutrals") or 0),
                "gainers": gainers_rows,
                "losers": losers_rows,
                "filter_options": filter_options_payload,
                "raw": gainers_losers_payload,
            }

        if tool == "avanza_index_constituents":
            index_id = str(arguments.get("index_id", "19002") or "19002").strip()
            index_name = str(arguments.get("index_name", "OMXS30") or "OMXS30").strip()
            include_quotes = bool(arguments.get("include_quotes", False))
            include_spread = bool(arguments.get("include_spread", False))
            if not index_id:
                raise ValueError("index_id is required.")

            raw_payload = payload_to_json_safe(
                avanza_ext.avanza_private_get(
                    avanza,
                    f"/_api/market-index/{index_id}/constituents",
                    options={},
                )
            )
            items: list[dict[str, Any]] = []
            if isinstance(raw_payload, list):
                items = [item for item in raw_payload if isinstance(item, dict)]
            elif isinstance(raw_payload, dict):
                for key in ("constituents", "items", "stocks", "results"):
                    candidate = raw_payload.get(key)
                    if isinstance(candidate, list):
                        items = [item for item in candidate if isinstance(item, dict)]
                        break
            rows = [index_constituent_row(item) for item in items]
            rows = [row for row in rows if row.get("orderbook_id")]
            for row in rows:
                orderbook_id = str(row.get("orderbook_id") or "").strip()
                if not orderbook_id:
                    continue
                self._cache_orderbook_metadata(
                    orderbook_id,
                    {
                        "orderbook_id": orderbook_id,
                        "name": row.get("name"),
                        "ticker": row.get("ticker"),
                        "market": row.get("market"),
                        "currency": row.get("currency"),
                        "currency_source": row.get("currency_source"),
                        "currency_verified": row.get("currency_verified"),
                        "currency_orderbook_id": row.get("currency_orderbook_id"),
                        "_currency_evidence_token": row.get("_currency_evidence_token"),
                        "_currency_evidence_payload_sha256": row.get("_currency_evidence_payload_sha256"),
                        "currency_conflicts": row.get("currency_conflicts"),
                        "country_code": row.get("country_code"),
                        "instrument_type": row.get("instrument_type"),
                    },
                )

            if include_quotes:
                enriched: list[dict[str, Any]] = []
                for row in rows:
                    orderbook_id = str(row.get("orderbook_id") or "")
                    quote_payload = self.quote_payload_for_order_book(orderbook_id, refresh=True)
                    quote_row = orderbook_quote_row(
                        orderbook_id,
                        quote_payload,
                        fallback_name=str(row.get("name") or ""),
                        fallback_ticker=str(row.get("ticker") or ""),
                        fallback_currency="SEK" if str(row.get("country_code") or "").upper() == "SE" else "",
                    )
                    merged = {
                        **row,
                        "last": quote_row.get("last"),
                        "bid": quote_row.get("bid"),
                        "ask": quote_row.get("ask"),
                    }
                    if include_spread:
                        merged["spread_absolute"] = quote_row.get("spread_absolute")
                        merged["spread_percent"] = quote_row.get("spread_percent")
                    enriched.append(merged)
                rows = enriched
            elif include_spread:
                enriched = []
                for row in rows:
                    orderbook_id = str(row.get("orderbook_id") or "")
                    quote_payload = self.quote_payload_for_order_book(orderbook_id, refresh=False)
                    quote_row = orderbook_quote_row(
                        orderbook_id,
                        quote_payload,
                        fallback_name=str(row.get("name") or ""),
                        fallback_ticker=str(row.get("ticker") or ""),
                    )
                    merged = {
                        **row,
                        "last": quote_row.get("last"),
                        "bid": quote_row.get("bid"),
                        "ask": quote_row.get("ask"),
                        "spread_absolute": quote_row.get("spread_absolute"),
                        "spread_percent": quote_row.get("spread_percent"),
                    }
                    enriched.append(merged)
                rows = enriched

            for row in rows:
                row.pop("_currency_evidence_token", None)
                row.pop("_currency_evidence_payload_sha256", None)

            return {
                "index_id": index_id,
                "index_name": index_name,
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "constituent_count": len(rows),
                "constituents": rows,
                "include_quotes": include_quotes,
                "include_spread": include_spread,
                "raw": raw_payload,
            }

        if tool == "avanza_fee_estimate":
            side = str(arguments.get("side", "")).strip()
            if not side:
                raise ValueError("side is required.")
            orderbook_id = str(arguments.get("orderbook_id") or arguments.get("order_book_id") or "").strip()
            if not orderbook_id:
                raise ValueError("orderbook_id is required.")
            price = utils.scalar_number(arguments.get("price"))
            quantity = int(arguments.get("quantity", 0) or 0)
            if price is None or price <= 0:
                raise ValueError("price must be > 0.")
            if quantity <= 0:
                raise ValueError("quantity must be > 0.")
            market = str(arguments.get("market", "")).strip()
            metadata = self.orderbook_metadata_for_quote(orderbook_id, quote_payload=None, allow_remote_lookup=True)
            warnings: list[str] = []
            currency_input = str(arguments.get("currency", "")).strip().upper()
            metadata_currency, metadata_currency_source, metadata_currency_verified = currency_metadata_evidence(metadata)
            currency_source = (
                "CALLER_ARGUMENT"
                if currency_input
                else metadata_currency_source
            )
            currency_verified = False if currency_input else metadata_currency_verified
            resolved_currency = currency_input or infer_currency_from_metadata(
                {
                    "currency": metadata_currency,
                    "country_code": metadata.get("country_code") or metadata.get("country"),
                    "market": market or metadata.get("market"),
                }
            )
            if not resolved_currency:
                market_lower = (market or str(metadata.get("market", ""))).lower()
                country_code = str(metadata.get("country_code") or metadata.get("country") or "").upper()
                fallback = infer_currency_from_metadata({"country_code": country_code, "market": market_lower})
                if fallback:
                    resolved_currency = fallback
                    currency_source = "MARKET_COUNTRY_INFERENCE"
                    currency_verified = False
                    warnings.append(f"Currency missing; inferred {fallback} from market/country metadata.")
                elif country_code == "SE" or "stockholm" in market_lower or "xsto" in market_lower:
                    resolved_currency = "SEK"
                    currency_source = "SWEDISH_MARKET_FALLBACK"
                    currency_verified = False
                    warnings.append("Currency missing; inferred SEK from Swedish market context.")
                else:
                    resolved_currency = "USD"
                    currency_source = "CONSERVATIVE_NON_SWEDISH_FALLBACK"
                    currency_verified = False
                    warnings.append("Currency unknown for non-Swedish context; using conservative USD + FX estimate.")
            estimate = estimate_avanza_fee(
                account_id=str(arguments["account_id"]),
                order_book_id=orderbook_id,
                side=side,
                price=price,
                quantity=quantity,
                currency=resolved_currency,
                market=market or str(metadata.get("market", "") or ""),
                brokerage_class=str(arguments.get("brokerage_class", "")),
            )
            provenance = estimate.get("provenance")
            if isinstance(provenance, dict):
                provenance["currency_source"] = currency_source
                provenance["currency_verified"] = currency_verified
            if bool(arguments.get("require_exact", False)) and not bool(estimate.get("exact")):
                raise ValueError(
                    "Exact fee unavailable: avanza_fee_estimate uses a local model and did not read "
                    "an exact broker fee preview or venue tariff. Retry without require_exact to receive "
                    "the explicitly modeled estimate."
                )
            if warnings:
                estimate.setdefault("warnings", [])
                if isinstance(estimate["warnings"], list):
                    estimate["warnings"].extend(warnings)
            estimate["resolved_currency"] = resolved_currency
            estimate["metadata"] = {
                "name": metadata.get("name"),
                "ticker": metadata.get("ticker"),
                "market": metadata.get("market"),
                "country": metadata.get("country") or metadata.get("country_code"),
                "instrument_type": metadata.get("instrument_type"),
            }
            return estimate

        if tool == "avanza_search_stock":
            query = str(arguments["query"])
            limit = int(arguments.get("limit", 10))
            hits = flattened_search_hits(avanza.search_for_stock(query, max(10, limit * 3)))
            rows = normalized_search_rows(hits, query=query)
            rows = search_rows_with_market_data(avanza, rows, include_market_data=True)
            trimmed: list[dict[str, Any]] = []
            for row in rows[: max(1, min(limit, 50))]:
                orderbook_id = str(row.get("orderbook_id") or "").strip()
                row_currency, row_source, row_verified = currency_metadata_evidence(
                    {**row, "orderbook_id": orderbook_id}
                )
                if orderbook_id and not row_verified:
                    metadata = self.orderbook_metadata_for_quote(
                        orderbook_id,
                        allow_remote_lookup=True,
                    )
                    row_currency, row_source, row_verified = currency_metadata_evidence(metadata)
                    row["currency"] = row_currency
                    row["currency_source"] = row_source
                    row["currency_verified"] = row_verified
                    row["currency_orderbook_id"] = metadata.get("currency_orderbook_id")
                    row["_currency_evidence_token"] = metadata.get("_currency_evidence_token")
                    row["_currency_evidence_payload_sha256"] = metadata.get("_currency_evidence_payload_sha256")
                    row["currency_conflicts"] = metadata.get("currency_conflicts", [])
                    row["market_place"] = row.get("market_place") or metadata.get("market")
                    row["country"] = row.get("country") or metadata.get("country_code") or metadata.get("country")
                    row["instrument_type"] = row.get("instrument_type") or metadata.get("instrument_type")
                if orderbook_id:
                    self._cache_orderbook_metadata(
                        orderbook_id,
                        {
                            "orderbook_id": orderbook_id,
                            "name": row.get("name"),
                            "ticker": row.get("ticker"),
                            "display_symbol": row.get("display_symbol"),
                            "market": row.get("market_place"),
                            "currency": row.get("currency"),
                            "currency_source": row.get("currency_source"),
                            "currency_verified": row.get("currency_verified"),
                            "currency_orderbook_id": row.get("currency_orderbook_id"),
                            "_currency_evidence_token": row.get("_currency_evidence_token"),
                            "_currency_evidence_payload_sha256": row.get("_currency_evidence_payload_sha256"),
                            "currency_conflicts": row.get("currency_conflicts"),
                            "country_code": row.get("country"),
                            "instrument_type": row.get("instrument_type"),
                        },
                    )
                trimmed.append(
                    {
                        "name": row.get("name"),
                        "ticker": row.get("ticker"),
                        "symbol": row.get("symbol"),
                        "display_symbol": row.get("display_symbol"),
                        "orderbook_id": row.get("orderbook_id"),
                        "market_place": row.get("market_place"),
                        "country": row.get("country"),
                        "currency": row.get("currency"),
                        "currency_source": row.get("currency_source"),
                        "currency_verified": row.get("currency_verified"),
                        "currency_orderbook_id": row.get("currency_orderbook_id"),
                        "currency_conflicts": row.get("currency_conflicts"),
                        "instrument_type": row.get("instrument_type"),
                        "tradeable": row.get("tradeable"),
                        "buyable": row.get("buyable"),
                        "sellable": row.get("sellable"),
                        "last_price": row.get("last_price"),
                        "bid": row.get("bid"),
                        "ask": row.get("ask"),
                        "spread_absolute": row.get("spread_absolute"),
                        "spread_percent": row.get("spread_percent"),
                        "isin": row.get("isin"),
                    }
                )
            return {
                "query": query,
                "count": len(trimmed),
                "results": trimmed,
            }

        if tool == "avanza_stoploss_set":
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_write(confirmed, account_id=account_id)
            trigger, order_event, preview = build_stop_loss_preview(arguments)
            warnings = self.apply_stoploss_valid_days_safety(preview, live=confirmed)
            warnings.extend(validate_mcp_stoploss_strategy_intent(arguments, preview, live=confirmed))
            if not confirmed:
                payload = self.stoploss_mutation_response(
                    dry_run=True,
                    action="set",
                    preview=preview,
                    warnings=warnings,
                )
                payload["summary"] = format_stop_loss_request(preview)
                return payload
            self.ensure_stoploss_strategy_registry_writable()
            result = avanza.place_stop_loss_order(
                parent_stop_loss_id=preview["parent_stop_loss_id"],
                account_id=preview["account_id"],
                order_book_id=preview["order_book_id"],
                stop_loss_trigger=trigger,
                stop_loss_order_event=order_event,
            )
            self.record_event("trading", "live_stoploss_set", {"request": preview, "result": result})
            return self.stoploss_mutation_response(
                dry_run=False,
                action="set",
                preview=preview,
                result=result,
                warnings=warnings,
            )

        if tool == "avanza_stoploss_set_batch":
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_write(confirmed, account_id=account_id)
            batch_items = arguments.get("items")
            if not isinstance(batch_items, list) or not batch_items:
                raise ValueError("items must be a non-empty array.")
            parent_account_id = str(arguments["account_id"])
            prepared: list[tuple[StopLossTrigger, StopLossOrderEvent, dict[str, Any], list[str]]] = []
            dry_run_results: list[dict[str, Any]] = []
            for index, item in enumerate(batch_items):
                if not isinstance(item, dict):
                    raise ValueError(f"items[{index}] must be an object.")
                item_args = {**item, "account_id": parent_account_id}
                trigger, order_event, preview = build_stop_loss_preview(item_args)
                warnings = self.apply_stoploss_valid_days_safety(preview, live=confirmed)
                warnings.extend(validate_mcp_stoploss_strategy_intent(item_args, preview, live=confirmed))
                prepared.append((trigger, order_event, preview, warnings))
                if not confirmed:
                    dry_run_results.append(
                        {
                            "index": index,
                            **self.stoploss_mutation_response(
                                dry_run=True,
                                action="set",
                                preview=preview,
                                warnings=warnings,
                            ),
                        }
                    )
            if not confirmed:
                return {
                    "dry_run": True,
                    "account_id": parent_account_id,
                    "count": len(dry_run_results),
                    "results": dry_run_results,
                }

            self.ensure_stoploss_strategy_registry_writable()
            results: list[dict[str, Any]] = []
            for index, (trigger, order_event, preview, warnings) in enumerate(prepared):
                try:
                    result = avanza.place_stop_loss_order(
                        parent_stop_loss_id=preview["parent_stop_loss_id"],
                        account_id=preview["account_id"],
                        order_book_id=preview["order_book_id"],
                        stop_loss_trigger=trigger,
                        stop_loss_order_event=order_event,
                    )
                    payload = self.stoploss_mutation_response(
                        dry_run=False,
                        action="set",
                        preview=preview,
                        result=result,
                        warnings=warnings,
                    )
                    payload["index"] = index
                    readback = payload.get("readback") if isinstance(payload.get("readback"), dict) else {}
                    if readback and str(readback.get("orderbook_id") or "") != str(preview["order_book_id"]):
                        payload["ok"] = False
                        payload["error"] = "Readback orderbook_id mismatch; stopping batch."
                        results.append(payload)
                        break
                    if payload.get("strategy_metadata_status") != "RECORDED":
                        payload["ok"] = False
                        payload["error"] = (
                            "Broker stop was placed, but durable strategy metadata "
                            "was not verified; stopping batch."
                        )
                        results.append(payload)
                        break
                    payload["ok"] = True
                    results.append(payload)
                except Exception as exc:
                    results.append(
                        {
                            "index": index,
                            "ok": False,
                            "dry_run": False,
                            "account_id": parent_account_id,
                            "orderbook_id": preview.get("order_book_id"),
                            "error": str(exc),
                        }
                    )
                    break
            self.record_event("trading", "live_stoploss_set_batch", {"count": len(results), "results": results})
            touched_ids = [
                str(item.get("orderbook_id") or "")
                for item in results
                if isinstance(item, dict) and item.get("orderbook_id")
            ]
            verification_target_volumes: dict[str, float] = {}
            verification_target_intents: dict[str, set[str]] = {}
            for item in results:
                if not isinstance(item, dict) or not item.get("ok"):
                    continue
                index = int(item.get("index", -1))
                if not 0 <= index < len(prepared):
                    continue
                preview = prepared[index][2]
                order_event = preview.get("stop_loss_order_event")
                order_event = order_event if isinstance(order_event, dict) else {}
                if str(order_event.get("type") or "").upper() != "SELL":
                    continue
                orderbook_id = str(preview.get("order_book_id") or "")
                if not orderbook_id:
                    continue
                verification_target_volumes[orderbook_id] = (
                    verification_target_volumes.get(orderbook_id, 0.0)
                    + float(order_event.get("volume") or 0.0)
                )
                intent = str(preview.get("strategy_intent") or "SPECIAL_APPROVED")
                verification_target_intents.setdefault(orderbook_id, set()).add(intent)
            verification_targets = [
                {
                    "orderbook_id": orderbook_id,
                    "target_sell_volume": volume,
                    "strategy_intent": (
                        next(iter(verification_target_intents[orderbook_id]))
                        if len(verification_target_intents.get(orderbook_id, set())) == 1
                        else "SPECIAL_APPROVED"
                    ),
                    "strategy_reason": "Aggregate confirmed SELL volume placed by this batch.",
                }
                for orderbook_id, volume in verification_target_volumes.items()
            ]
            return {
                "dry_run": False,
                "account_id": parent_account_id,
                "requested_count": len(prepared),
                "completed_count": len(results),
                "all_ok": all(bool(item.get("ok")) for item in results) and len(results) == len(prepared),
                "results": results,
                "verification": self.verify_protection_snapshot(
                    avanza,
                    parent_account_id,
                    orderbook_ids=touched_ids,
                    full_holding=False,
                    exclude_eth=False,
                    coverage_targets=verification_targets,
                ),
            }

        if tool == "avanza_order_set":
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_write(confirmed, account_id=account_id)
            order_type, condition, preview = build_order_preview(arguments)
            if not confirmed:
                return {"dry_run": True, "summary": format_order_request(preview), "request": preview}
            result = avanza.place_order(
                account_id=preview["account_id"],
                order_book_id=preview["order_book_id"],
                order_type=order_type,
                price=preview["price"],
                valid_until=date.fromisoformat(preview["valid_until"]),
                volume=preview["volume"],
                condition=condition,
            )
            self.record_event("trading", "live_order_set", {"request": preview, "result": result})
            return {"dry_run": False, "request": preview, "result": result}

        if tool in {"avanza_order_edit", "avanza_open_order_edit"}:
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_write(confirmed, account_id=account_id)
            valid_until = arguments.get("valid_until")
            if isinstance(valid_until, str):
                valid_until = date.fromisoformat(valid_until)
            if not isinstance(valid_until, date):
                raise ValueError("valid_until must be an ISO date string.")
            valid_until = validate_valid_until(valid_until, "valid_until")
            request = {
                "account_id": str(arguments["account_id"]),
                "order_id": str(arguments["order_id"]),
                "price": float(arguments["price"]),
                "valid_until": valid_until.isoformat(),
                "volume": int(arguments["volume"]),
            }
            if not confirmed:
                return {"dry_run": True, "request": request}
            result = avanza.edit_order(
                order_id=request["order_id"],
                account_id=request["account_id"],
                price=request["price"],
                valid_until=valid_until,
                volume=request["volume"],
            )
            self.record_event("trading", "live_order_edit", {"request": request, "result": result})
            return {"dry_run": False, "request": request, "result": result}

        if tool == "avanza_paper_stoploss_set":
            paper_order = create_paper_stop_loss_order(arguments, instrument=str(arguments.get("instrument", "")))
            self.paper_session.setdefault("orders", []).append(paper_order)
            append_paper_event(self.paper_session, "paper_stoploss_set", {"id": paper_order["id"], "request": paper_order["request"]})
            self.save_paper_state()
            self.record_event("trading", "paper_stoploss_set", {"order": paper_order})
            return {"paper": True, "order": paper_order}

        if tool == "avanza_paper_order_set":
            paper_order = create_paper_order(arguments, instrument=str(arguments.get("instrument", "")))
            self.paper_session.setdefault("orders", []).append(paper_order)
            append_paper_event(self.paper_session, "paper_order_set", {"id": paper_order["id"], "request": paper_order["request"]})
            if bool(arguments.get("fill_immediately", False)):
                request = paper_order.get("request", {}) if isinstance(paper_order.get("request"), dict) else {}
                session_id = paper_session_id(arguments.get("session_id"))
                price = utils.scalar_number(request.get("price")) or 0.0
                quantity = int(request.get("volume", 0) or 0)
                if quantity <= 0 or price <= 0:
                    raise ValueError("Paper fill_immediately requires price > 0 and volume > 0.")
                fee = estimate_avanza_fee(
                    account_id=str(request.get("account_id", "")),
                    order_book_id=str(request.get("order_book_id", "")),
                    side=str(request.get("order_type", "buy")),
                    price=price,
                    quantity=quantity,
                    currency="SEK",
                )
                position = paper_open_position(
                    self.paper_session,
                    session_id=session_id,
                    account_id=str(request.get("account_id", "")),
                    order_book_id=str(request.get("order_book_id", "")),
                    ticker=str(arguments.get("ticker", "") or ""),
                    name=str(paper_order.get("instrument", "") or arguments.get("instrument", "")),
                    side=str(request.get("order_type", "buy")),
                    entry_price=price,
                    quantity=quantity,
                    estimated_fees=float(fee.get("estimated_total_cost", 0.0) or 0.0),
                    entry_reason=str(arguments.get("entry_reason", "") or ""),
                    stop_price=utils.scalar_number(arguments.get("stop_price")),
                    target_price=utils.scalar_number(arguments.get("target_price")),
                )
                paper_order["status"] = "FILLED"
                paper_order["updated_at"] = datetime.now().isoformat(timespec="seconds")
                append_paper_event(
                    self.paper_session,
                    "paper_order_filled",
                    {"order_id": paper_order["id"], "position_id": position["position_id"]},
                )
            self.save_paper_state()
            self.record_event("trading", "paper_order_set", {"order": paper_order})
            return {"paper": True, "order": paper_order}

        if tool == "avanza_paper_order_exit":
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            if not requested_account_id:
                raise ValueError("account_id is required.")
            position_id = str(arguments.get("position_id", "") or "") or None
            orderbook_id = str(arguments.get("orderbook_id", "") or "") or None
            exit_price = utils.scalar_number(arguments.get("exit_price"))
            if exit_price is None or exit_price <= 0:
                raise ValueError("exit_price must be > 0.")
            session_id = paper_session_id(arguments.get("session_id"))
            candidate_positions = paper_positions(self.paper_session, account_id=requested_account_id, session_id=None, active_only=True)
            target_position = None
            if position_id:
                target_position = next((item for item in candidate_positions if str(item.get("position_id", "")) == position_id), None)
            elif orderbook_id:
                target_position = next((item for item in candidate_positions if str(item.get("orderbook_id", "")) == str(orderbook_id)), None)
            if target_position is None:
                raise ValueError("No matching open paper position found.")
            quantity = max(1, int(target_position.get("quantity", 0) or 1))
            exit_fee = estimate_avanza_fee(
                account_id=requested_account_id,
                order_book_id=str(target_position.get("orderbook_id", "") or orderbook_id or ""),
                side="sell",
                price=float(exit_price),
                quantity=quantity,
                currency="SEK",
            )
            trade = paper_exit_position(
                self.paper_session,
                account_id=requested_account_id,
                position_id=position_id,
                order_book_id=orderbook_id,
                exit_price=float(exit_price),
                estimated_exit_fees=float(exit_fee.get("estimated_total_cost", 0.0) or 0.0),
                exit_reason=str(arguments.get("exit_reason", "") or ""),
            )
            trade["session_id"] = trade.get("session_id") or session_id
            self.save_paper_state()
            self.record_event("trading", "paper_order_exit", {"trade": trade})
            return {"paper": True, "trade": trade}

        if tool == "avanza_paper_orders":
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            active_only = bool(arguments.get("active_only", False))
            return {
                "paper": True,
                "account_id": requested_account_id or None,
                "orders": paper_orders(self.paper_session, requested_account_id or None, active_only),
                "events": self.paper_session.get("events", []),
            }

        if tool == "avanza_paper_positions":
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            if not requested_account_id:
                raise ValueError("account_id is required.")
            session_id = str(arguments.get("session_id", "") or "") or None
            active_only = bool(arguments.get("active_only", False))
            return {
                "paper": True,
                "account_id": requested_account_id,
                "session_id": session_id,
                "positions": paper_positions(
                    self.paper_session,
                    account_id=requested_account_id,
                    session_id=session_id,
                    active_only=active_only,
                ),
            }

        if tool == "avanza_paper_trades":
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            if not requested_account_id:
                raise ValueError("account_id is required.")
            session_id = str(arguments.get("session_id", "") or "") or None
            return {
                "paper": True,
                "account_id": requested_account_id,
                "session_id": session_id,
                "trades": paper_trades(self.paper_session, account_id=requested_account_id, session_id=session_id),
            }

        if tool == "avanza_paper_session_summary":
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            if not requested_account_id:
                raise ValueError("account_id is required.")
            session_id = str(arguments.get("session_id", "") or "") or None
            summary = paper_session_summary(self.paper_session, session_id=session_id, account_id=requested_account_id)
            summary["paper"] = True
            return summary

        if tool == "avanza_paper_risk_state":
            requested_account_id = str(arguments.get("account_id") or self.selected_account_id or "")
            if not requested_account_id:
                raise ValueError("account_id is required.")
            session_id = paper_session_id(arguments.get("session_id"))
            return {
                "paper": True,
                **paper_risk_state(
                    self.paper_session,
                    session_id=session_id,
                    account_id=requested_account_id,
                    max_open_trades=max(1, int(arguments.get("max_open_trades", 3))),
                    max_trade_notional_sek=max(0.0, float(arguments.get("max_trade_notional_sek", 5000) or 0.0)),
                    max_loss_per_trade_sek=max(0.0, float(arguments.get("max_loss_per_trade_sek", 250) or 0.0)),
                    max_session_loss_sek=max(0.0, float(arguments.get("max_session_loss_sek", 800) or 0.0)),
                    stop_after_consecutive_losses=max(0, int(arguments.get("stop_after_consecutive_losses", 3))),
                ),
            }

        if tool == "avanza_scalp_watchlist_set":
            watchlist_id = str(arguments.get("watchlist_id", "")).strip()
            if not watchlist_id:
                raise ValueError("watchlist_id is required.")
            items = arguments.get("items")
            if not isinstance(items, list) or not items:
                raise ValueError("items must be a non-empty array.")
            normalized: list[dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                orderbook_id = str(item.get("orderbook_id", "")).strip()
                if not orderbook_id:
                    continue
                normalized.append(
                    {
                        "orderbook_id": orderbook_id,
                        "label": str(item.get("label", "") or "").strip() or None,
                    }
                )
            if not normalized:
                raise ValueError("No valid watchlist items.")
            watchlists = self.paper_session.setdefault("watchlists", {})
            watchlists[watchlist_id] = normalized
            append_paper_event(self.paper_session, "watchlist_set", {"watchlist_id": watchlist_id, "count": len(normalized)})
            self.save_paper_state()
            return {"paper": True, "watchlist_id": watchlist_id, "count": len(normalized), "items": normalized}

        if tool == "avanza_scalp_watchlist_get":
            watchlist_id = str(arguments.get("watchlist_id", "")).strip()
            if not watchlist_id:
                raise ValueError("watchlist_id is required.")
            include_quotes = bool(arguments.get("include_quotes", True))
            watchlists = self.paper_session.setdefault("watchlists", {})
            items = watchlists.get(watchlist_id)
            if not isinstance(items, list):
                raise ValueError(f"Unknown watchlist_id: {watchlist_id}")
            payload: dict[str, Any] = {
                "paper": True,
                "watchlist_id": watchlist_id,
                "count": len(items),
                "items": items,
            }
            if include_quotes:
                orderbook_ids = [str(item.get("orderbook_id", "")).strip() for item in items if str(item.get("orderbook_id", "")).strip()]
                quotes: list[dict[str, Any]] = []
                for orderbook_id in orderbook_ids:
                    quote_payload = self.quote_payload_for_order_book(orderbook_id, refresh=True)
                    fallback_name = ""
                    for item in items:
                        if str(item.get("orderbook_id", "")).strip() == orderbook_id:
                            fallback_name = str(item.get("label", "") or "")
                            break
                    quotes.append(orderbook_quote_row(orderbook_id, quote_payload, fallback_name=fallback_name))
                payload["quotes"] = quotes
            return payload

        if tool == "avanza_paper_cancel":
            paper_order = cancel_paper_order(self.paper_session, str(arguments["paper_order_id"]))
            self.save_paper_state()
            self.record_event("trading", "paper_order_cancel", {"order": paper_order})
            return {"paper": True, "order": paper_order}

        if tool in {"avanza_order_delete", "avanza_open_order_cancel"}:
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_write(confirmed, account_id=account_id)
            request = {
                "account_id": str(arguments["account_id"]),
                "order_id": str(arguments["order_id"]),
            }
            if not confirmed:
                return {"dry_run": True, "request": request}
            result = avanza.delete_order(request["account_id"], request["order_id"])
            self.record_event("trading", "live_order_delete", {"request": request, "result": result})
            return {"dry_run": False, "request": request, "result": result}

        if tool == "avanza_stoploss_delete":
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_write(confirmed, account_id=account_id)
            account_id = str(arguments["account_id"])
            stop_loss_id = str(arguments["stop_loss_id"])
            recorded_entry = self.stoploss_strategy_entry(account_id, stop_loss_id)
            strategy_intent, strategy_reason, warnings = (
                validate_mcp_stoploss_delete_strategy_intent(
                    arguments,
                    recorded_entry,
                    live=confirmed,
                )
            )
            target_snapshot = self.stoploss_snapshot(
                avanza,
                account_id,
                compact=True,
                refresh=True,
            )
            target_rows = [
                row
                for row in target_snapshot["stoplosses"]
                if str(row.get("stop_loss_id") or "") == stop_loss_id
            ]
            if len(target_rows) != 1:
                raise ValueError(
                    f"Expected one exact live stop-loss {stop_loss_id!r} in account "
                    f"{account_id}, found {len(target_rows)}."
                )
            target_row = target_rows[0]
            _, _, live_target_warnings = validate_mcp_stoploss_delete_strategy_intent(
                arguments,
                target_row,
                live=confirmed,
            )
            warnings.extend(
                warning for warning in live_target_warnings if warning not in warnings
            )
            request = {
                "account_id": account_id,
                "stop_loss_id": stop_loss_id,
                "strategy_intent": strategy_intent,
                "strategy_reason": strategy_reason,
            }
            if not confirmed:
                return {
                    "dry_run": True,
                    "action": "delete",
                    "request": request,
                    "strategy_metadata_target": target_row,
                    "warnings": warnings,
                }
            self.ensure_stoploss_strategy_registry_writable()
            result = avanza.delete_stop_loss_order(request["account_id"], request["stop_loss_id"])
            post_delete_snapshot = self.stoploss_snapshot(
                avanza,
                account_id,
                compact=True,
                refresh=True,
            )
            deletion_verified = not any(
                str(row.get("stop_loss_id") or "") == stop_loss_id
                for row in post_delete_snapshot["stoplosses"]
            )
            metadata_cleanup_error = ""
            metadata_removed = False
            if deletion_verified:
                try:
                    metadata_removed = self.remove_stoploss_strategy(
                        request["account_id"],
                        request["stop_loss_id"],
                    )
                except Exception as exc:
                    metadata_cleanup_error = str(exc)
            self.record_event("trading", "live_stoploss_delete", {"request": request, "result": result})
            payload = {
                "dry_run": False,
                "action": "delete",
                "stop_loss_id": request["stop_loss_id"],
                "account_id": request["account_id"],
                "status": "DELETED" if deletion_verified else "DELETE_UNVERIFIED",
                "ok": deletion_verified and metadata_removed,
                "request": request,
                "result": result,
                "readback": {
                    "deletion_verified": deletion_verified,
                    "matching_rows": [
                        row
                        for row in post_delete_snapshot["stoplosses"]
                        if str(row.get("stop_loss_id") or "") == stop_loss_id
                    ],
                },
                "strategy_metadata_removed": metadata_removed,
                "strategy_intent": strategy_intent,
                "strategy_reason": strategy_reason,
            }
            if not deletion_verified:
                payload["warning"] = (
                    "Broker deletion could not be verified; durable strategy metadata "
                    "was retained and the stop must be treated as active."
                )
            if metadata_cleanup_error:
                payload["strategy_metadata_cleanup_error"] = metadata_cleanup_error
            return payload

        if tool in {"avanza_stoploss_replace", "avanza_stoploss_edit"}:
            confirmed = bool(arguments.get("confirm", False))
            self.require_mcp_write(confirmed, account_id=account_id)
            stop_loss_id = str(arguments["stop_loss_id"])
            trigger, order_event, preview = build_stop_loss_preview(arguments)
            warnings = self.apply_stoploss_valid_days_safety(preview, live=confirmed)
            warnings.extend(validate_mcp_stoploss_strategy_intent(arguments, preview, live=confirmed))
            deprecated_alias = tool == "avanza_stoploss_replace"
            request = {
                "stop_loss_id": stop_loss_id,
                "replacement": preview,
            }
            if not confirmed:
                payload = self.stoploss_mutation_response(
                    dry_run=True,
                    action="edit",
                    preview=preview,
                    warnings=warnings,
                    deleted_stop_loss_id=stop_loss_id,
                    deprecated_alias=deprecated_alias,
                )
                payload["summary"] = format_stop_loss_request(preview)
                payload["request"] = request
                if deprecated_alias:
                    payload["warning"] = "avanza_stoploss_replace is deprecated; use avanza_stoploss_edit."
                return payload
            self.ensure_stoploss_strategy_registry_writable()
            # Place the replacement BEFORE deleting the old stop so a failed
            # placement can never leave the position unprotected.
            place_result = avanza.place_stop_loss_order(
                parent_stop_loss_id=preview["parent_stop_loss_id"],
                account_id=preview["account_id"],
                order_book_id=preview["order_book_id"],
                stop_loss_trigger=trigger,
                stop_loss_order_event=order_event,
            )
            payload = self.stoploss_mutation_response(
                dry_run=False,
                action="edit",
                preview=preview,
                result=place_result,
                warnings=warnings,
                deleted_stop_loss_id=stop_loss_id,
                deprecated_alias=deprecated_alias,
            )
            if not payload.get("metadata_persisted"):
                delete_result = {
                    "skipped": True,
                    "reason": (
                        "Replacement strategy metadata was not verified; the old "
                        "stop was deliberately retained."
                    ),
                }
                protection_state = "duplicate_protection"
                payload["ok"] = False
                payload.setdefault("warnings", []).append(
                    f"Replacement placed, but old stop-loss {stop_loss_id} was "
                    "retained because durable metadata for the replacement was "
                    "not verified. BOTH stops may be active."
                )
            else:
                try:
                    delete_result = avanza.delete_stop_loss_order(
                        preview["account_id"],
                        stop_loss_id,
                    )
                    protection_state = "replaced"
                except Exception as exc:
                    delete_result = {"error": str(exc)}
                    protection_state = "duplicate_protection"
                    payload["ok"] = False
                    payload.setdefault("warnings", []).append(
                        f"Replacement placed, but deleting old stop-loss "
                        f"{stop_loss_id} failed: {exc}. BOTH stops may be active."
                    )
            result = {"delete": delete_result, "place": place_result, "protection_state": protection_state}
            self.record_event(
                "trading",
                "live_stoploss_edit",
                {"request": request, "result": result, "used_deprecated_alias": deprecated_alias},
            )
            payload["result"] = result
            payload["protection_state"] = protection_state
            if protection_state == "replaced":
                try:
                    payload["replaced_strategy_metadata_removed"] = self.remove_stoploss_strategy(
                        preview["account_id"],
                        stop_loss_id,
                    )
                except Exception as exc:
                    payload["replaced_strategy_metadata_removed"] = False
                    payload["strategy_metadata_cleanup_error"] = str(exc)
                    payload.setdefault("warnings", []).append(
                        "The old broker stop was deleted, but its local strategy "
                        f"metadata could not be removed: {exc}"
                    )
                    payload["ok"] = False
            payload["request"] = request
            if deprecated_alias:
                payload["warning"] = "avanza_stoploss_replace is deprecated; use avanza_stoploss_edit."
            return payload

        raise ValueError(f"Unknown MCP tool: {tool}")
