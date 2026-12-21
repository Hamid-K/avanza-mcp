"""Read-only MCP snapshot providers backing the data tools."""

import math
import os
import re
import time
from collections.abc import Iterable
from copy import deepcopy
from datetime import date

from avanza.constants import TransactionsDetailsType
from avanza_mcp import utils
from avanza_mcp.asset_chart import build_asset_chart_bundle, tradingview_links
from avanza_mcp.frozen_holdings_attribution import (
    build_frozen_holdings_attribution,
    suppress_frozen_benchmark,
)
from avanza_mcp.config import (
    ACCOUNT_READ_CACHE_SECONDS,
    KNOWN_ORDERBOOK_METADATA,
    LIVE_REFRESH_SECONDS,
    ORDERBOOK_METADATA_FAILURE_RETRY_SECONDS,
    ORDERBOOK_METADATA_REFRESH_SECONDS,
    QUOTE_CACHE_SECONDS,
    QUOTE_REFRESH_COALESCE_SECONDS,
    REALTIME_STATUS_REFRESH_SECONDS,
    TRADINGVIEW_DEFAULT_EXCHANGE,
    TRADINGVIEW_DEFAULT_MARKET,
)
from avanza_mcp.external import feeds, tradingview_data as tv_data, zacks as zacks_feed
from avanza_mcp.external.tradingview_data import (
    normalize_tv_symbol,
    tradingview_compact_preopen_row,
    tradingview_symbol_request_parts,
    tv_symbol_core,
    unique_strings,
)
from avanza_mcp.market_data import (
    STOCKHOLM_TIMEZONE,
    account_performance_summary_from_payload,
    broker_listing,
    currency_metadata_evidence,
    demote_stale_currency_metadata,
    display_symbol,
    infer_country_from_metadata,
    infer_currency_from_metadata,
    instrument_chart_summary_from_payload,
    map_account_performance_period,
    map_instrument_chart_resolution,
    market_quote_change_percent,
    market_quote_first_text,
    market_quote_last,
    merged_orderbook_metadata,
    normalize_symbol_candidate,
    orderbook_quote_row,
    payload_to_json_safe,
    trailing_parenthesized_symbol,
)
from avanza_mcp.models import AccountDataSnapshot, AvanzaTenantSession
from avanza_mcp.native_identity import native_account_id, native_book_id, native_id
from avanza_mcp.core.position_strategy import _native_orders, _validate_position_envelope, native_quantity
from avanza_mcp.performance_attribution import build_account_cost_attribution
from avanza_mcp.records import (
    flattened_search_hits,
    instrument_is_eth_like,
    instrument_listing_metadata,
    name_matches_filter,
    normalized_search_rows,
    open_order_matches_filters,
    parse_transaction_types,
    position_mcp_dict,
    position_volume,
    stop_loss_matches_filters,
    stop_loss_account_id,
    stop_loss_order_book_id,
    stop_loss_side,
    stop_loss_stock_name,
    stop_loss_trigger_percent,
    stop_loss_volume,
    summarize_sold_transactions,
    summarize_stop_protection,
    transaction_account_id,
    transaction_history_dict_row,
    transaction_in_date_range,
    transaction_matches_instrument_filters,
    transaction_order_book_id,
    transaction_stock_name,
    transaction_trade_day,
    transactions_items,
)
from avanza_mcp.rendering import (
    fund_order_items,
    account_id_for_item,
    account_rows_from_overview,
    first_known_realtime_status,
    lookup_realtime_status,
    matches_account,
    validated_open_order_items,
    open_order_mcp_dict,
    open_order_order_book_id,
    position_order_book_id,
)
from avanza_mcp.recovery_reachability import (
    audit_buy_reachability,
    govern_recovery_reachability,
)
from avanza_mcp.strategy_intent import SELL_STOPLOSS_STRATEGY_INTENTS
from avanza_mcp.utils import nested_value
from datetime import date, datetime, timedelta, timezone
from typing import Any


SOLD_SLICE_RECOVERY_INTENTS = frozenset(
    {"DEEP_RESIDUAL", "PARTIAL_PARTICIPATION", "TACTICAL_RECOVERY"}
)


def sold_slice_recovery_stop_attribution(
    row: dict[str, Any],
    *,
    target_date: date,
) -> tuple[bool, str]:
    """Fail closed unless a BUY stop is attributable to the reviewed sold slice."""

    if row.get("strategy_metadata_status") != "RECORDED":
        return False, "STRATEGY_METADATA_NOT_RECORDED"
    intent = str(row.get("strategy_intent") or "").strip().upper()
    if intent not in SOLD_SLICE_RECOVERY_INTENTS:
        return False, "STRATEGY_INTENT_NOT_SOLD_SLICE_RECOVERY"

    target_token = target_date.isoformat()
    reason = re.sub(r"\s+", " ", str(row.get("strategy_reason") or "")).strip()
    reason_lower = reason.lower()

    attributed_only_dates = set(
        re.findall(
            r"attribut(?:e|ed)\s+only\s+to(?:\s+the)?(?:\s+exact)?\s+"
            r"(\d{4}-\d{2}-\d{2})",
            reason_lower,
        )
    )
    later_sale_denied = bool(
        re.search(
            r"(?:no|zero)\s+(?:recovery\s+)?(?:credit|attribution)\s+for\s+"
            r"(?:any|all|every)\s+(?:newer|later|future)\s+sale",
            reason_lower,
        )
    )
    if (attributed_only_dates and target_token not in attributed_only_dates) or (
        later_sale_denied and target_token not in reason_lower
    ):
        return False, "RECOVERY_REASON_EXPLICITLY_DENIES_TRADE_DATE"

    target_specific_denial = any(
        re.search(
            rf"(?:this|current)\s+(?:buy\s+)?(?:stop|row).*?"
            rf"(?:no|zero|not|does\s+not).*?(?:credit|attribut).*?{re.escape(target_token)}"
            rf"|(?:no|zero)\s+(?:recovery\s+)?(?:credit|attribution).*?"
            rf"{re.escape(target_token)}\s+(?:sold\s+slice|sale\s+lot)",
            clause,
        )
        for clause in re.split(r"[.;]", reason_lower)
        if target_token in clause
    )
    if target_specific_denial:
        return False, "RECOVERY_REASON_EXPLICITLY_DENIES_TRADE_DATE"

    positive_patterns = (
        rf"{re.escape(target_token)}[^.;]{{0,120}}(?:sold[- ]slice|sale\s+lot)",
        rf"(?:sold[- ]slice|sale\s+lot)[^.;]{{0,120}}{re.escape(target_token)}",
    )
    if any(re.search(pattern, reason_lower) for pattern in positive_patterns):
        return True, "RECOVERY_REASON_NAMES_EXACT_SOLD_SLICE"
    return False, "RECOVERY_REASON_DOES_NOT_NAME_EXACT_SOLD_SLICE"


def tradingview_exchange_from_market(market: Any) -> str:
    market_name = re.sub(r"[^A-Z0-9]+", " ", str(market or "").upper()).strip()
    if not market_name:
        return ""
    if "STOCKHOLM" in market_name or "XSTO" in market_name:
        return "OMXSTO"
    if "NYSE ARCA" in market_name:
        return "NYSEARCA"
    if "NYSE AMERICAN" in market_name:
        return "NYSEAMERICAN"
    if "NEW YORK STOCK EXCHANGE" in market_name or "NYSE" in market_name:
        return "NYSE"
    if "NASDAQ" in market_name:
        return "NASDAQ"
    return ""


def normalize_sell_coverage_targets(value: Any) -> dict[str, dict[str, Any]]:
    """Normalize exact, strategy-classified SELL coverage targets."""

    if value in (None, []):
        return {}
    if not isinstance(value, list):
        raise ValueError("coverage_targets must be an array of exact per-instrument targets.")

    targets: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"coverage_targets[{index}] must be an object.")
        orderbook_id = str(item.get("orderbook_id") or "").strip()
        if not orderbook_id:
            raise ValueError(f"coverage_targets[{index}].orderbook_id is required.")
        if orderbook_id in targets:
            raise ValueError(f"Duplicate coverage target for orderbook_id {orderbook_id}.")
        try:
            target_volume = float(item.get("target_sell_volume"))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"coverage_targets[{index}].target_sell_volume must be a number."
            ) from exc
        if not math.isfinite(target_volume) or target_volume < 0:
            raise ValueError(
                f"coverage_targets[{index}].target_sell_volume must be finite and non-negative."
            )

        strategy_intent = (
            str(item.get("strategy_intent") or "")
            .strip()
            .upper()
            .replace("-", "_")
            .replace(" ", "_")
        )
        strategy_reason = str(item.get("strategy_reason") or "").strip()
        if target_volume > 0:
            if strategy_intent not in SELL_STOPLOSS_STRATEGY_INTENTS:
                choices = ", ".join(sorted(SELL_STOPLOSS_STRATEGY_INTENTS))
                raise ValueError(
                    f"coverage_targets[{index}].strategy_intent must classify the SELL target "
                    f"as one of: {choices}."
                )
            if not strategy_reason:
                raise ValueError(
                    f"coverage_targets[{index}].strategy_reason is required for a non-zero SELL target."
                )

        targets[orderbook_id] = {
            "orderbook_id": orderbook_id,
            "target_sell_volume": target_volume,
            "strategy_intent": strategy_intent or None,
            "strategy_reason": strategy_reason or None,
        }
    return targets


def resolve_sell_coverage_policy(
    coverage_target_percent: float | None,
    coverage_targets: dict[str, dict[str, Any]],
) -> tuple[str, float | None]:
    if coverage_target_percent is not None and coverage_targets:
        raise ValueError("Use either coverage_target_percent or coverage_targets, not both.")
    if coverage_targets:
        return "EXACT_STRATEGY_TARGETS", None
    if coverage_target_percent is None:
        return "CURRENT_ACTIVE_SELL_BASELINE", None
    target_percent = float(coverage_target_percent)
    if not math.isfinite(target_percent) or not 0 <= target_percent <= 100:
        raise ValueError("coverage_target_percent must be between 0 and 100.")
    return "EXPLICIT_MECHANICAL_PERCENTAGE", target_percent / 100.0


class CoreSnapshotsMixin:
    """Read-only MCP snapshot providers backing the data tools."""
    def account_scrambled_id(self, account: dict[str, Any]) -> str:
        return str(account.get("urlParameterId") or account.get("url_parameter_id") or account.get("id") or "")

    def resolve_account_for_performance(
        self,
        avanza: Any,
        requested_account_id: str,
    ) -> tuple[str, str]:
        account_id = requested_account_id or self.require_selected_account_id()
        account = self.account_by_id(account_id)
        if account is None:
            overview = avanza.get_overview()
            if isinstance(overview, dict):
                for candidate in account_rows_from_overview(overview):
                    candidate_id = str(candidate.get("id", ""))
                    candidate_scrambled = self.account_scrambled_id(candidate)
                    if candidate_id == account_id or candidate_scrambled == account_id:
                        account = candidate
                        account_id = candidate_id or account_id
                        break
        if account is None:
            raise RuntimeError(f"Unknown account id for performance: {account_id}")
        scrambled_account_id = self.account_scrambled_id(account) or account_id
        return account_id, scrambled_account_id

    def account_performance_snapshot(
        self,
        avanza: Any,
        requested_account_id: str,
        requested_period: Any,
    ) -> dict[str, Any]:
        period_label, period_enum = map_account_performance_period(requested_period)
        account_id, scrambled_account_id = self.resolve_account_for_performance(avanza, requested_account_id)
        payload = avanza.get_account_performance_chart_data([scrambled_account_id], period_enum)
        return account_performance_summary_from_payload(payload, account_id, period_label, period_enum.value)

    def instrument_chart_snapshot(
        self,
        avanza: Any,
        orderbook_id: Any,
        requested_period: Any,
        requested_resolution: Any,
    ) -> dict[str, Any]:
        normalized_orderbook_id = str(orderbook_id or "").strip()
        if not normalized_orderbook_id:
            raise ValueError("orderbook_id is required.")
        period_label, period_enum = map_account_performance_period(requested_period)
        resolution_label, resolution_enum = map_instrument_chart_resolution(requested_resolution)
        payload = avanza.get_chart_data(normalized_orderbook_id, period_enum, resolution_enum)
        return instrument_chart_summary_from_payload(
            payload,
            orderbook_id=normalized_orderbook_id,
            period=period_label,
            resolution=resolution_label,
        )

    def instrument_chart_bundle_snapshot(
        self,
        *,
        orderbook_id: Any = None,
        tv_symbol: str | None = None,
        period: Any = "ONE_MONTH",
        resolution: Any = "DAY",
        include_private_markers: bool = False,
        account_id: str | None = None,
        tenant_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Join public price/calendar data with explicitly scoped optional overlays."""
        orderbook_id = str(orderbook_id or "").strip() or None
        tv_symbol = str(tv_symbol or "").strip().upper() or None
        if not orderbook_id and not tv_symbol:
            raise ValueError("Supply orderbook_id or an exchange-qualified tv_symbol.")
        if orderbook_id and not orderbook_id.isdecimal():
            raise ValueError("orderbook_id must be a numeric Avanza order book ID.")
        if tv_symbol and not tradingview_links(tv_symbol).get("tradingview_chart_url"):
            raise ValueError("tv_symbol must be an exchange-qualified TradingView symbol.")
        period_label, _ = map_account_performance_period(period)
        resolution_label, _ = map_instrument_chart_resolution(resolution)
        if include_private_markers:
            if not tenant_session_id or not account_id or not orderbook_id:
                raise ValueError("Private markers require orderbook_id, account_id, and tenant_session_id.")
            context = self.tenant_session_by_id(tenant_session_id)
            if str(tenant_session_id) != str(self.active_session_id):
                raise ValueError("Private chart markers must execute in the requested tenant scope.")
            if not any(str(account.get("id")) == str(account_id) for account in context.accounts):
                raise ValueError("Account does not belong to the requested tenant session.")

        # Bounded short-lived cache; never reuse one tenant's private overlay elsewhere.
        cache = getattr(self, "_asset_chart_read_cache", None)
        if cache is None:
            cache = self._asset_chart_read_cache = {}

        def cached(key, ttl, fetch):
            now = time.monotonic()
            entry = cache.get(key)
            if entry and now - entry[0] < ttl:
                return deepcopy(entry[1])
            value = fetch()
            if len(cache) >= 64:
                cache.pop(next(iter(cache)))
            cache[key] = (now, deepcopy(value))
            return value

        warnings: list[str] = []
        chart_payload = {"period": period_label, "resolution": resolution_label, "points": []}
        metadata: dict[str, Any] = {}

        def fetch_prices():
            payload = self.instrument_chart_snapshot(self.avanza, orderbook_id, period_label, resolution_label)
            payload["as_of"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            return payload

        if orderbook_id and self.avanza is not None:
            try:
                metadata = self.orderbook_metadata_for_quote(orderbook_id, {}, allow_remote_lookup=True)
            except Exception:
                warnings.append("Instrument metadata unavailable; TradingView mapping may be incomplete.")
            metadata_ids = {str(metadata.get(key)) for key in ("orderbook_id", "order_book_id", "orderBookId", "orderbookId")
                            if metadata.get(key) is not None and metadata.get(key) != ""}
            for path in (("orderbook", "id"), ("instrument", "orderbook", "id")):
                value = nested_value(metadata, *path)
                if value is not None and value != "":
                    metadata_ids.add(str(value))
            identity_conflict = any(
                isinstance(conflict, dict) and conflict.get("type") == "ORDERBOOK_ID_MISMATCH"
                for conflict in metadata.get("currency_conflicts", [])
            )
            if identity_conflict or any(value != orderbook_id for value in metadata_ids):
                metadata = {}
                warnings.append("Instrument metadata identity mismatch; name and TradingView mapping omitted.")
            exchange = str(metadata.get("exchange") or tradingview_exchange_from_market(metadata.get("market")))
            ticker = str(metadata.get("ticker") or metadata.get("display_symbol") or "")
            tv_ticker = ticker.replace(" ", "_") if exchange == "OMXSTO" else ticker
            mapped_symbol = normalize_tv_symbol(tv_ticker, exchange) if ticker and exchange else None
            if mapped_symbol and tv_symbol and mapped_symbol != tv_symbol:
                raise ValueError("tv_symbol does not match the Avanza instrument metadata.")
            tv_symbol = tv_symbol or mapped_symbol
            metadata["exchange"] = exchange or None
            try:
                chart_payload = cached(
                    ("prices", id(self.avanza), orderbook_id, period_label, resolution_label),
                    8,
                    fetch_prices,
                )
            except Exception as exc:
                if utils.is_unauthorized_http_error(exc):
                    self.mark_tenant_session_auth_expired_if_confirmed(self.active_session_id, exc)
                warnings.append("Avanza price history unavailable; use the TradingView view or retry after reconnecting.")
        elif orderbook_id:
            warnings.append("Avanza price history requires a connected Avanza session.")

        def fetch_calendar():
            market = tv_data.tradingview_symbol_attempts(tv_symbol, exchange="", market="america")[0][1]
            scan, unsupported = tv_data.tradingview_scan_with_field_fallback(
                symbols=[tv_symbol],
                fields=["name", "description", "currency", "earnings_release_date",
                        "earnings_release_next_date", "earnings_release_next_time"],
                market=market,
            )
            rows = scan.get("rows", [])
            matching = [row for row in rows if isinstance(row, dict)
                        and (row.get("ticker") or row.get("symbol"))
                        and all(tradingview_links(row.get(key)).get("tradingview_symbol") == tv_symbol
                                for key in ("ticker", "symbol") if row.get(key))]
            return {"row": matching[0] if matching else {}, "unsupported": unsupported,
                    "available": bool(matching), "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds")}

        calendar_data: dict[str, Any] = {}
        if tv_symbol:
            try:
                calendar_data = cached(("calendar", tv_symbol), 300, fetch_calendar)
            except Exception:
                # Cache failures briefly too, so 10-second polling cannot hammer an unavailable provider.
                if len(cache) >= 64 and ("calendar", tv_symbol) not in cache:
                    cache.pop(next(iter(cache)))
                cache[("calendar", tv_symbol)] = (time.monotonic() - 240, {"row": {}, "available": False})
            if not calendar_data.get("available"):
                warnings.append("TradingView earnings calendar unavailable for this symbol.")
        analytics = calendar_data.get("row", {})
        metadata["name"] = metadata.get("name") or analytics.get("description")
        metadata["currency"] = metadata.get("currency") or analytics.get("currency")
        transactions = None
        stoploss_rows = None
        if include_private_markers:
            public_bundle = build_asset_chart_bundle(chart_payload=chart_payload)
            public_chart = public_bundle.get("chart", {})
            first_day = public_chart.get("from")
            if isinstance(first_day, (int, float)) and public_chart.get("points"):
                first_day = public_chart["points"][0]["date"]
            try:
                from_day = date.fromisoformat(str(first_day)[:10])
            except (ValueError, TypeError):
                from_day = date.today() - timedelta(days=31)
                warnings.append("Native range unavailable; private transaction markers are limited to the past 31 days.")
            try:
                snapshot = cached(
                    ("transactions", tenant_session_id, account_id, orderbook_id, from_day.isoformat()),
                    8,
                    lambda: self.transactions_snapshot(
                        self.require_connection(), str(account_id), orderbook_id=orderbook_id,
                        transactions_from=from_day, transactions_to=date.today(),
                        types=["BUY", "SELL", "DIVIDEND"], executed_only=False, include_raw=True,
                    ),
                )
                raw_payload = snapshot.get("raw_payload")
                if not isinstance(raw_payload, (dict, list)) or (isinstance(raw_payload, dict)
                        and not any(isinstance(raw_payload.get(key), list) for key in ("transactions", "items"))):
                    raise ValueError("Raw transaction history unavailable.")
                raw_items, _ = transactions_items(raw_payload)
                transactions = {"transactions": [dict(item, tenant_session_id=tenant_session_id) for item in raw_items
                                                 if transaction_account_id(item) == str(account_id)
                                                 and transaction_order_book_id(item) == orderbook_id],
                                "truncation_risk": snapshot.get("truncation_risk", False),
                                "complete": snapshot.get("complete", True)}
                if snapshot.get("truncation_risk"):
                    warnings.append("Trade marker history may be truncated at 1000 transactions.")
            except Exception:
                transactions = {"transactions": [], "complete": False}
                warnings.append("Account transaction markers unavailable; private coverage is incomplete.")
            try:
                snapshot = self.stoploss_snapshot(self.require_connection(), str(account_id),
                                                 orderbook_id=orderbook_id, status="ACTIVE", compact=True)
                stoploss_rows = [dict(row, tenant_session_id=tenant_session_id) for row in snapshot.get("stoplosses", [])]
            except Exception:
                stoploss_rows = {"stoplosses": [], "complete": False}
                warnings.append("Account stop levels unavailable; private coverage is incomplete.")
        bundle = build_asset_chart_bundle(
            chart_payload=chart_payload, metadata=metadata, orderbook_id=orderbook_id,
            tv_symbol=tv_symbol,
            tv_analytics={"symbol": tv_symbol, "analytics": analytics, "as_of": calendar_data.get("as_of")} if tv_symbol else None,
            transactions=transactions,
            stoploss_rows=stoploss_rows, account_id=account_id if include_private_markers else None,
            tenant_session_id=tenant_session_id if include_private_markers else None,
            warnings=warnings,
        )
        bundle["coverage"]["private_markers_requested"] = include_private_markers
        bundle["coverage"]["calendar_complete"] = False
        bundle["coverage"]["calendar_unsupported_fields"] = calendar_data.get("unsupported", [])
        bundle["coverage"]["calendar_note"] = "Provider earnings dates only; not a complete corporate-action calendar."
        return bundle

    def account_cost_attribution_snapshot(
        self,
        avanza: Any,
        requested_account_id: str,
        requested_period: Any,
        *,
        start_date: date | None,
        fx_fee_rate: float,
        include_daily: bool,
        top_cost_days: int,
    ) -> dict[str, Any]:
        from avanza_mcp.performance_attribution import native_cost_collection

        performance = self.account_performance_snapshot(
            avanza,
            requested_account_id,
            requested_period,
        )
        account_id = str(performance["account_id"])
        candidate_points = [
            point
            for point in performance.get("chart_points", [])
            if point.get("date")
            and point.get("development_relative", {}).get("value") is not None
            and point.get("account_value", {}).get("value") is not None
            and (start_date is None or str(point["date"]) >= start_date.isoformat())
        ]
        if requested_account_id and account_id != str(requested_account_id):
            raise ValueError("Cost attribution account does not match the requested account.")
        if len(candidate_points) < 2:
            raise ValueError("At least two account-performance points are required for attribution.")
        effective_start = date.fromisoformat(min(str(point["date"]) for point in candidate_points))
        effective_end = date.fromisoformat(max(str(point["date"]) for point in candidate_points))

        def fetch_native(types):
            limit = 20_000
            payload = avanza.get_transactions_details(
                transaction_details_types=types,
                transactions_from=effective_start,
                transactions_to=effective_end,
                max_elements=limit,
            )
            return native_cost_collection(
                payload_to_json_safe(payload), limit=limit, account_id=account_id,
                types=[kind.value for kind in types], start=effective_start, end=effective_end,
            )

        trades, first_date = fetch_native([TransactionsDetailsType.BUY, TransactionsDetailsType.SELL])
        cash, _ = fetch_native([
            TransactionsDetailsType.DIVIDEND, TransactionsDetailsType.WITHDRAW,
            TransactionsDetailsType.DEPOSIT, TransactionsDetailsType.UNKNOWN,
        ])

        result = build_account_cost_attribution(
            account_id=account_id,
            performance_points=performance.get("chart_points", []),
            transaction_rows=trades,
            cash_event_rows=cash,
            start_date=start_date,
            fx_fee_rate=fx_fee_rate,
            include_daily=include_daily,
            top_cost_days=top_cost_days,
        )
        result["period"] = performance["period"]
        result["lineage"] = {
            "performance_tool": "avanza_account_performance",
            "transaction_source": "AVANZA_TRANSACTIONS_DETAILS",
            "transaction_first_available_date": first_date,
            "transaction_truncation_risk": False,
            "cash_event_truncation_risk": False,
        }
        return result

    def frozen_holdings_attribution_snapshot(
        self,
        avanza: Any,
        requested_account_id: str,
        requested_period: Any,
        *,
        start_date: date,
        include_daily: bool,
    ) -> dict[str, Any]:
        performance = self.account_performance_snapshot(
            avanza,
            requested_account_id,
            requested_period,
        )
        account_id = str(performance["account_id"])
        candidate_points = [
            point
            for point in performance.get("chart_points", [])
            if point.get("date")
            and point.get("development_relative", {}).get("value") is not None
            and point.get("account_value", {}).get("value") is not None
            and str(point["date"]) >= start_date.isoformat()
        ]
        if len(candidate_points) < 2:
            raise ValueError("At least two account-performance points are required for frozen attribution.")
        if requested_account_id and account_id != str(requested_account_id):
            raise ValueError("Frozen attribution account scope does not match the requested account.")
        effective_start = date.fromisoformat(str(candidate_points[0]["date"]))
        inventory_as_of = datetime.now(STOCKHOLM_TIMEZONE).date()
        portfolio = self.portfolio_snapshot(avanza, account_id, compact=False, refresh=True)
        transactions = self.transactions_snapshot(
            avanza,
            account_id,
            transactions_from=effective_start,
            transactions_to=inventory_as_of,
            types=[TransactionsDetailsType.BUY, TransactionsDetailsType.SELL],
            max_elements=20_000,
            executed_only=True,
            compact=False,
            include_raw=True,
        )
        cash_events = self.transactions_snapshot(
            avanza,
            account_id,
            transactions_from=effective_start,
            transactions_to=inventory_as_of,
            types=[
                TransactionsDetailsType.DIVIDEND,
                TransactionsDetailsType.WITHDRAW,
                TransactionsDetailsType.DEPOSIT,
                TransactionsDetailsType.UNKNOWN,
            ],
            max_elements=20_000,
            executed_only=False,
            compact=False,
            include_raw=True,
        )
        if transactions.get("truncation_risk") or cash_events.get("truncation_risk"):
            raise RuntimeError("Transaction history reached the 20,000-row safety cap; frozen attribution is incomplete.")

        # Normalized history may match an account name; attribution requires
        # exact broker account IDs, retained by the include_raw scope contract.
        scoped_rows: list[list[dict[str, Any]]] = []
        scope_errors: list[dict[str, Any]] = []
        for history in (transactions, cash_events):
            scope = history.get("raw_scope", {})
            if scope.get("exact_account_scope") is not True or str(scope.get("account_id")) != account_id:
                scope_errors.append({"issue": "transaction_account_scope_not_verified"})
            if scope.get("unidentified_rows_filtered"):
                scope_errors.append({"issue": "unidentified_transaction_account"})
            raw_items, _ = transactions_items(history.get("raw_payload", {}))
            rows = []
            seen_ids: set[str] = set()
            for item in raw_items:
                if transaction_account_id(item) != account_id:
                    scope_errors.append({"issue": "transaction_account_mismatch"})
                    continue
                identifier = str(item.get("transactionId") or item.get("id") or "")
                if identifier and identifier in seen_ids:
                    scope_errors.append({"issue": "duplicate_transaction_id"})
                    continue
                if identifier:
                    seen_ids.add(identifier)
                row = transaction_history_dict_row(item)
                row["volumeFactor"] = utils.scalar_number(item.get("volumeFactor")) or 0
                rows.append(row)
            scoped_rows.append(rows)
        transaction_rows, cash_event_rows = scoped_rows

        orderbook_ids = {
            str(row.get("orderbook_id") or "").strip()
            for row in portfolio.get("positions", [])
            if str(row.get("orderbook_id") or "").strip()
        }
        orderbook_ids.update(
            str(row.get("Order Book ID") or row.get("orderbook_id") or "").strip()
            for row in transaction_rows
            if str(row.get("Order Book ID") or row.get("orderbook_id") or "").strip()
        )
        period_label, period_enum = map_account_performance_period(requested_period)
        resolution_label, resolution_enum = map_instrument_chart_resolution("DAY")
        chart_points_by_orderbook: dict[str, list[dict[str, Any]]] = {}
        price_currency_by_orderbook: dict[str, str] = {}
        chart_errors: list[dict[str, Any]] = scope_errors
        for history in (transactions, cash_events):
            if history.get("unparseable_date_rows_filtered"):
                chart_errors.append({"issue": "unparseable_transaction_dates"})
        for orderbook_id in sorted(orderbook_ids):
            try:
                payload = avanza.get_chart_data(orderbook_id, period_enum, resolution_enum)
                chart = instrument_chart_summary_from_payload(
                    payload,
                    orderbook_id=orderbook_id,
                    period=period_label,
                    resolution=resolution_label,
                )
                chart_points_by_orderbook[orderbook_id] = chart.get("points", [])
                quote = payload_to_json_safe(avanza.get_market_data(orderbook_id))
                currency = market_quote_first_text(
                    quote,
                    (("quote", "currency"), ("currency",), ("orderbook", "currency")),
                )
                if currency:
                    price_currency_by_orderbook[orderbook_id] = currency
            except Exception as exc:
                chart_errors.append({"orderbook_id": orderbook_id, "issue": "chart_or_currency_source_error", "error": str(exc)})

        # A fresh inventory with yesterday's transaction horizon is not a valid
        # opening inventory. Detect account movement during this multi-call read.
        final_portfolio = self.portfolio_snapshot(avanza, account_id, compact=False, refresh=True)

        def inventory_signature(snapshot: dict[str, Any]) -> list[tuple[str, float]]:
            return sorted(
                (str(row.get("orderbook_id") or ""), float(row.get("volume") or 0))
                for row in snapshot.get("positions", [])
            )

        if portfolio.get("account_id") != account_id or final_portfolio.get("account_id") != account_id:
            chart_errors.append({"issue": "portfolio_account_scope_mismatch"})
        if inventory_signature(final_portfolio) != inventory_signature(portfolio):
            chart_errors.append({"issue": "portfolio_changed_during_reconstruction"})
        if datetime.now(STOCKHOLM_TIMEZONE).date() != inventory_as_of:
            chart_errors.append({"issue": "inventory_date_changed_during_reconstruction"})

        result = build_frozen_holdings_attribution(
            account_id=account_id,
            start_date=effective_start,
            performance_points=performance.get("chart_points", []),
            portfolio_rows=portfolio.get("positions", []),
            transaction_rows=transaction_rows,
            cash_event_rows=cash_event_rows,
            chart_points_by_orderbook=chart_points_by_orderbook,
            include_daily=include_daily,
            portfolio_as_of=inventory_as_of,
            transaction_history_through=inventory_as_of,
            price_currency_by_orderbook=price_currency_by_orderbook,
        )
        if chart_errors:
            result.setdefault("issues", []).extend(chart_errors)
            suppress_frozen_benchmark(result)
        result["period"] = performance["period"]
        result["lineage"] = {
            "performance_tool": "avanza_account_performance",
            "portfolio_tool": "avanza_portfolio",
            "transaction_tool": "avanza_transactions",
            "chart_source": "authenticated_avanza_get_chart_data",
            "chart_resolution": "DAY",
            "currency_source": "authenticated_avanza_get_market_data_explicit_currency",
            "historical_fx_source": None,
            "inventory_history_through": inventory_as_of.isoformat(),
        }
        return result

    def data_source_status_snapshot(
        self,
        *,
        symbol: str,
        exchange: str = TRADINGVIEW_DEFAULT_EXCHANGE,
        market: str = TRADINGVIEW_DEFAULT_MARKET,
    ) -> dict[str, Any]:
        symbol_input = str(symbol or "").strip()
        normalized_symbol = normalize_tv_symbol(symbol_input, exchange)
        as_of = datetime.now(timezone.utc).isoformat(timespec="seconds")
        sources: list[dict[str, Any]] = []
        effective_symbol = normalized_symbol
        symbol_token = tv_symbol_core(normalized_symbol)

        try:
            tv = tv_data.tradingview_symbol_snapshot(
                symbol_input,
                market=market,
                exchange=exchange,
                cookie="",
            )
            effective_symbol = str(tv.get("symbol") or normalized_symbol)
            symbol_token = tv_symbol_core(effective_symbol) or symbol_token
            sources.append(
                {
                    "source": "tradingview",
                    "status": "ok",
                    "symbol": tv["symbol"],
                    "recommendation": tv["technicals"]["overall_label"],
                    "unsafe_for_execution": bool(tv.get("unsafe_for_execution")),
                }
            )
        except Exception as exc:
            sources.append(
                {
                    "source": "tradingview",
                    "status": "error",
                    "error": str(exc),
                    "unsafe_for_execution": True,
                }
            )

        try:
            zacks = zacks_feed.zacks_symbol_snapshot(symbol_token)
            status = "blocked" if zacks.get("blocked") else "ok"
            sources.append(
                {
                    "source": "zacks",
                    "status": status,
                    "rank": zacks.get("rank"),
                    "unsafe_for_execution": bool(zacks.get("blocked", True)),
                }
            )
        except Exception as exc:
            sources.append(
                {
                    "source": "zacks",
                    "status": "error",
                    "error": str(exc),
                    "unsafe_for_execution": True,
                }
            )

        fmp_key = os.getenv("FMP_API_KEY", "").strip()
        if fmp_key:
            try:
                fmp = feeds.fmp_analyst_recommendations_snapshot(symbol_token, limit=1, api_key=fmp_key)
                latest = fmp.get("latest") if isinstance(fmp.get("latest"), dict) else {}
                sources.append(
                    {
                        "source": "fmp",
                        "status": "ok",
                        "latest_date": latest.get("date"),
                        "strong_buy": latest.get("strong_buy"),
                        "buy": latest.get("buy"),
                        "hold": latest.get("hold"),
                        "sell": latest.get("sell"),
                        "strong_sell": latest.get("strong_sell"),
                        "unsafe_for_execution": False,
                    }
                )
            except Exception as exc:
                sources.append(
                    {
                        "source": "fmp",
                        "status": "error",
                        "error": str(exc),
                        "unsafe_for_execution": True,
                    }
                )
        else:
            sources.append(
                {
                    "source": "fmp",
                    "status": "not_configured",
                    "details": "Set FMP_API_KEY for analyst recommendation history.",
                    "unsafe_for_execution": True,
                }
            )

        polygon_key = os.getenv("POLYGON_API_KEY", "").strip()
        if polygon_key:
            try:
                polygon = feeds.polygon_analyst_insights_snapshot(symbol_token, limit=1, api_key=polygon_key)
                first = polygon.get("rows", [{}])[0] if polygon.get("rows") else {}
                sources.append(
                    {
                        "source": "polygon",
                        "status": "ok",
                        "latest_date": first.get("date"),
                        "rating": first.get("rating"),
                        "rating_action": first.get("rating_action"),
                        "price_target": first.get("price_target"),
                        "unsafe_for_execution": False,
                    }
                )
            except Exception as exc:
                sources.append(
                    {
                        "source": "polygon",
                        "status": "error",
                        "error": str(exc),
                        "unsafe_for_execution": True,
                    }
                )
        else:
            sources.append(
                {
                    "source": "polygon",
                    "status": "not_configured",
                    "details": "Set POLYGON_API_KEY for analyst insights.",
                    "unsafe_for_execution": True,
                }
            )

        try:
            sec = feeds.sec_recent_filings_snapshot(ticker=symbol_token, cik=None, limit=5)
            sources.append(
                {
                    "source": "sec",
                    "status": "ok",
                    "ticker": sec.get("ticker"),
                    "filings_loaded": len(sec.get("filings", [])),
                    "unsafe_for_execution": False,
                }
            )
        except Exception as exc:
            sources.append(
                {
                    "source": "sec",
                    "status": "error",
                    "error": str(exc),
                    "unsafe_for_execution": True,
                }
            )

        fred_key = os.getenv("FRED_API_KEY", "").strip()
        if fred_key:
            try:
                fred = feeds.fred_observations_snapshot("FEDFUNDS", api_key=fred_key, limit=1)
                last = fred.get("observations", [{}])[-1] if fred.get("observations") else {}
                sources.append(
                    {
                        "source": "fred",
                        "status": "ok",
                        "series_id": fred.get("series_id"),
                        "latest_value": last.get("value"),
                        "unsafe_for_execution": False,
                    }
                )
            except Exception as exc:
                sources.append(
                    {
                        "source": "fred",
                        "status": "error",
                        "error": str(exc),
                        "unsafe_for_execution": True,
                    }
                )
        else:
            sources.append(
                {
                    "source": "fred",
                    "status": "not_configured",
                    "details": "Set FRED_API_KEY for macro series access.",
                    "unsafe_for_execution": True,
                }
            )

        sources.append(
            {
                "source": "avanza",
                "status": "ok" if self.avanza is not None else "not_connected",
                "selected_account_id": self.selected_account_id,
                "read_write": self.mcp_write_enabled,
                "unsafe_for_execution": self.avanza is None,
            }
        )

        return {
            "as_of": as_of,
            "symbol": effective_symbol,
            "requested_symbol": normalized_symbol,
            "market": market,
            "sources": sources,
            "unsafe_for_execution": any(bool(item.get("unsafe_for_execution")) for item in sources),
        }

    def signal_context_bundle_snapshot(
        self,
        *,
        symbol: str,
        exchange: str = TRADINGVIEW_DEFAULT_EXCHANGE,
        market: str = TRADINGVIEW_DEFAULT_MARKET,
        include_tradingview: bool = True,
        include_zacks: bool = True,
        include_fmp: bool = False,
        include_polygon: bool = False,
        include_sec: bool = True,
        fred_series_id: str | None = None,
        fred_api_key: str | None = None,
        fmp_api_key: str | None = None,
        polygon_api_key: str | None = None,
    ) -> dict[str, Any]:
        symbol_input = str(symbol or "").strip()
        normalized_symbol = normalize_tv_symbol(symbol_input, exchange)
        symbol_token = tv_symbol_core(normalized_symbol)
        payload: dict[str, Any] = {
            "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "symbol": normalized_symbol,
            "requested_symbol": normalized_symbol,
            "market": market,
            "sources": [],
            "errors": [],
        }

        if include_tradingview:
            try:
                tv = tv_data.tradingview_symbol_snapshot(
                    symbol_input,
                    market=market,
                    exchange=exchange,
                    cookie="",
                )
                payload["tradingview"] = tv
                payload["symbol"] = str(tv.get("symbol") or normalized_symbol)
                symbol_token = tv_symbol_core(payload["symbol"]) or symbol_token
                payload["sources"].append("tradingview")
            except Exception as exc:
                payload["tradingview"] = {"error": str(exc), "unsafe_for_execution": True}
                payload["errors"].append({"source": "tradingview", "symbol": symbol_input, "error": str(exc)})
                payload["sources"].append("tradingview")

        if include_zacks:
            try:
                zacks = zacks_feed.zacks_symbol_snapshot(symbol_token)
                payload["zacks"] = zacks
                payload["sources"].append("zacks")
            except Exception as exc:
                payload["zacks"] = {"error": str(exc), "unsafe_for_execution": True}
                payload["errors"].append({"source": "zacks", "symbol": symbol_token, "error": str(exc)})
                payload["sources"].append("zacks")

        if include_fmp:
            try:
                fmp = feeds.fmp_analyst_recommendations_snapshot(
                    symbol_token,
                    limit=52,
                    api_key=fmp_api_key,
                )
                payload["fmp"] = fmp
                payload["sources"].append("fmp")
            except Exception as exc:
                payload["fmp"] = {"error": str(exc), "unsafe_for_execution": True}
                payload["errors"].append({"source": "fmp", "symbol": symbol_token, "error": str(exc)})
                payload["sources"].append("fmp")

        if include_polygon:
            try:
                polygon = feeds.polygon_analyst_insights_snapshot(
                    symbol_token,
                    limit=50,
                    api_key=polygon_api_key,
                )
                payload["polygon"] = polygon
                payload["sources"].append("polygon")
            except Exception as exc:
                payload["polygon"] = {"error": str(exc), "unsafe_for_execution": True}
                payload["errors"].append({"source": "polygon", "symbol": symbol_token, "error": str(exc)})
                payload["sources"].append("polygon")

        if include_sec:
            try:
                sec = feeds.sec_recent_filings_snapshot(ticker=symbol_token, cik=None, limit=10)
                payload["sec"] = sec
                payload["sources"].append("sec")
            except Exception as exc:
                payload["sec"] = {"error": str(exc), "unsafe_for_execution": True}
                payload["errors"].append({"source": "sec", "symbol": symbol_token, "error": str(exc)})
                payload["sources"].append("sec")

        if fred_series_id:
            try:
                fred = feeds.fred_observations_snapshot(
                    fred_series_id,
                    api_key=fred_api_key,
                    limit=30,
                    sort_order="desc",
                )
                payload["fred"] = fred
                payload["sources"].append("fred")
            except Exception as exc:
                payload["fred"] = {"error": str(exc), "unsafe_for_execution": True}
                payload["errors"].append({"source": "fred", "series_id": fred_series_id, "error": str(exc)})
                payload["sources"].append("fred")

        unsafe_flags: list[bool] = []
        for key in ("tradingview", "zacks", "fmp", "polygon", "sec", "fred"):
            item = payload.get(key)
            if isinstance(item, dict):
                unsafe_flags.append(bool(item.get("unsafe_for_execution")))
                if "error" in item:
                    unsafe_flags.append(True)
        payload["unsafe_for_execution"] = any(unsafe_flags)
        payload["mode"] = "experimental_scrape_mode"
        return payload

    def signal_context_bundle_batch_snapshot(
        self,
        *,
        symbols: list[Any],
        exchange: str = TRADINGVIEW_DEFAULT_EXCHANGE,
        market: str = TRADINGVIEW_DEFAULT_MARKET,
        include_tradingview: bool = True,
        include_zacks: bool = True,
        include_fmp: bool = False,
        include_polygon: bool = False,
        include_sec: bool = True,
        fred_series_id: str | None = None,
        fred_api_key: str | None = None,
        fmp_api_key: str | None = None,
        polygon_api_key: str | None = None,
        compact: bool = False,
    ) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for index, item in enumerate(symbols):
            symbol, item_exchange = tradingview_symbol_request_parts(item, exchange)
            if not symbol:
                error = {"index": index, "error": "symbol is required"}
                rows.append(error)
                errors.append(error)
                continue
            try:
                snapshot = self.signal_context_bundle_snapshot(
                    symbol=symbol,
                    exchange=item_exchange,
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
                if compact:
                    rows.append(
                        {
                            "index": index,
                            "symbol": snapshot.get("symbol"),
                            "requested_symbol": symbol,
                            "tradingview": snapshot.get("tradingview", {}),
                            "zacks": snapshot.get("zacks", {}),
                            "errors": snapshot.get("errors", []),
                            "unsafe_for_execution": snapshot.get("unsafe_for_execution"),
                        }
                    )
                else:
                    snapshot["index"] = index
                    rows.append(snapshot)
            except Exception as exc:
                error = {"index": index, "symbol": symbol, "exchange": item_exchange, "error": str(exc)}
                rows.append(error)
                errors.append(error)
        return {
            "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "market": market,
            "compact": compact,
            "rows": rows,
            "errors": errors,
            "unsafe_for_execution": any(bool(row.get("unsafe_for_execution")) or bool(row.get("error")) for row in rows),
        }

    def tradingview_symbol_for_position(self, position: dict[str, Any]) -> tuple[str, str, list[str]]:
        warnings: list[str] = []
        orderbook_id = position_order_book_id(position)
        quote_payload = self.quote_payload_for_order_book(orderbook_id, refresh=False)
        metadata = self.orderbook_metadata_for_quote(
            orderbook_id,
            quote_payload,
            allow_remote_lookup=True,
        )
        ticker = str(metadata.get("ticker") or metadata.get("display_symbol") or "").strip()
        exchange = str(metadata.get("exchange") or "").strip().upper()
        if not exchange:
            exchange = tradingview_exchange_from_market(metadata.get("market"))
        instrument = position.get("instrument") if isinstance(position.get("instrument"), dict) else {}
        orderbook = instrument.get("orderbook") if isinstance(instrument.get("orderbook"), dict) else {}
        ticker = ticker or str(
            instrument.get("tickerSymbol")
            or instrument.get("symbol")
            or orderbook.get("tickerSymbol")
            or orderbook.get("symbol")
            or ""
        ).strip()
        stock_name = str(nested_value(position, "instrument", "name") or "")
        if not ticker:
            parsed = trailing_parenthesized_symbol(stock_name)
            if parsed:
                ticker = parsed
        if not ticker:
            warnings.append("TradingView ticker metadata is unresolved; no company-name fallback was used.")
        if not exchange:
            warnings.append("TradingView exchange metadata is unresolved; no default venue was assumed.")
        return ticker, exchange, warnings

    def avanza_tv_preopen_portfolio_bundle_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        include_symbols: list[Any] | None = None,
        market: str = TRADINGVIEW_DEFAULT_MARKET,
        authenticated: bool = True,
        compact: bool = True,
        cookie: str = "",
        coverage_target_percent: float | None = None,
        coverage_targets: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        account_id = account_id or self.require_selected_account_id()
        normalized_targets = normalize_sell_coverage_targets(coverage_targets)
        coverage_policy, target_fraction = resolve_sell_coverage_policy(
            coverage_target_percent,
            normalized_targets,
        )
        _portfolio_data, positions = self.filtered_portfolio_items(avanza, account_id)
        stoploss_items = self.filtered_stoploss_items(avanza, account_id)
        _orders_payload, open_orders = self.filtered_open_order_items(avanza, account_id)
        stops_by_orderbook: dict[str, list[dict[str, Any]]] = {}
        orders_by_orderbook: dict[str, list[dict[str, Any]]] = {}
        for item in stoploss_items:
            stops_by_orderbook.setdefault(stop_loss_order_book_id(item), []).append(item)
        for item in open_orders:
            orders_by_orderbook.setdefault(open_order_order_book_id(item), []).append(item)

        include_symbol_tokens = {
            tv_symbol_core(tradingview_symbol_request_parts(item, TRADINGVIEW_DEFAULT_EXCHANGE)[0])
            for item in (include_symbols or [])
            if tradingview_symbol_request_parts(item, TRADINGVIEW_DEFAULT_EXCHANGE)[0]
        }
        rows: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        seen_symbols: set[str] = set()
        for position in positions:
            orderbook_id = position_order_book_id(position)
            ticker, exchange, symbol_warnings = self.tradingview_symbol_for_position(position)
            token = tv_symbol_core(ticker)
            if include_symbol_tokens and token not in include_symbol_tokens:
                continue
            if token:
                seen_symbols.add(token)
            tv_snapshot: dict[str, Any] | None = None
            tv_error = ""
            if not ticker or not exchange:
                missing = []
                if not ticker:
                    missing.append("ticker")
                if not exchange:
                    missing.append("exchange")
                tv_error = f"TradingView mapping unavailable: {', '.join(missing)} metadata unresolved."
                errors.append(
                    {
                        "stock": str(nested_value(position, "instrument", "name") or ""),
                        "orderbook_id": orderbook_id,
                        "symbol": ticker or None,
                        "error": tv_error,
                    }
                )
            else:
                try:
                    tv_snapshot = tv_data.tradingview_preopen_symbol_snapshot(
                        ticker,
                        market=market,
                        exchange=exchange,
                        authenticated=authenticated,
                        cookie=cookie,
                    )
                except Exception as exc:
                    tv_error = str(exc)
                    errors.append(
                        {
                            "stock": str(nested_value(position, "instrument", "name") or ""),
                            "orderbook_id": orderbook_id,
                            "symbol": ticker,
                            "exchange": exchange,
                            "error": tv_error,
                        }
                    )
            position_row = position_mcp_dict(position, self.realtime_status_for_position(position))
            protection = summarize_stop_protection(position, stops_by_orderbook.get(orderbook_id, []))
            instrument_orders = [open_order_mcp_dict(item) for item in orders_by_orderbook.get(orderbook_id, [])]
            failed_orders = [
                row
                for row in instrument_orders
                if str(row.get("Status", "")).upper() in {"ERROR", "FAILED", "REJECTED", "FAULTY", "FELAKTIG"}
            ]
            stock_name = str(position_row.get("stock") or "")
            target_spec = normalized_targets.get(orderbook_id)
            if target_spec is not None:
                requested_target_volume = float(target_spec["target_sell_volume"])
            elif target_fraction is not None:
                requested_target_volume = protection["holding_volume"] * target_fraction
            else:
                requested_target_volume = protection["active_sell_stop_volume"]
            effective_target_volume = min(
                requested_target_volume,
                protection["holding_volume"],
            )
            strategy_gap = max(
                effective_target_volume - protection["active_sell_stop_volume"],
                0.0,
            )
            protection.update(
                {
                    "coverage_policy": coverage_policy,
                    "strategy_target_supplied": target_spec is not None,
                    "target_sell_stop_volume": requested_target_volume,
                    "effective_target_sell_stop_volume": effective_target_volume,
                    "adjusted_protection_gap": strategy_gap,
                }
            )
            quote = tv_snapshot.get("quote", {}) if isinstance(tv_snapshot, dict) else {}
            liquidity = tv_snapshot.get("liquidity", {}) if isinstance(tv_snapshot, dict) else {}
            flags = {
                "stale_avanza_quote": str(position_row.get("Real-time") or "").strip().lower() not in {"yes", "real-time", "realtime", "true"},
                "tradingview_extended_hours_move": abs(float(quote.get("premarket_change_pct") or 0.0)) >= 1.0,
                "sell_protection_gap": strategy_gap > 0 and not instrument_is_eth_like(stock_name, orderbook_id),
                "mechanical_full_holding_sell_gap": protection["mechanical_full_holding_sell_gap"] > 0,
                "strategy_target_supplied": target_spec is not None,
                "failed_sell_stop": protection["failed_sell_stop_volume"] > 0,
                "eth_approved_exception": instrument_is_eth_like(stock_name, orderbook_id),
                "raw_failed_orders": bool(failed_orders),
                "high_volatility": abs(float(liquidity.get("volatility_week") or 0.0)) >= 5.0,
                "oversized_exposure": False,
                "technical_mapping_unavailable": not ticker or not exchange,
            }
            row = {
                "account_id": account_id,
                "stock": stock_name,
                "orderbook_id": orderbook_id,
                "tradingview_symbol": (
                    tv_snapshot.get("symbol")
                    if isinstance(tv_snapshot, dict)
                    else normalize_tv_symbol(ticker, exchange)
                    if ticker and exchange
                    else None
                ),
                "mapping_warnings": symbol_warnings,
                "position": position_row,
                "protection": protection,
                "open_orders": instrument_orders,
                "failed_orders": failed_orders,
                "flags": flags,
                "tradingview": tradingview_compact_preopen_row(tv_snapshot) if compact and isinstance(tv_snapshot, dict) else tv_snapshot,
                "tradingview_error": tv_error or None,
            }
            rows.append(row)

        for item in include_symbols or []:
            symbol, exchange = tradingview_symbol_request_parts(item, TRADINGVIEW_DEFAULT_EXCHANGE)
            token = tv_symbol_core(symbol)
            if not symbol or token in seen_symbols:
                continue
            try:
                tv_snapshot = tv_data.tradingview_preopen_symbol_snapshot(
                    symbol,
                    market=market,
                    exchange=exchange,
                    authenticated=authenticated,
                    cookie=cookie,
                )
                rows.append(
                    {
                        "account_id": account_id,
                        "stock": None,
                        "orderbook_id": None,
                        "tradingview_symbol": tv_snapshot.get("symbol"),
                        "position": None,
                        "protection": None,
                        "open_orders": [],
                        "failed_orders": [],
                        "flags": {"not_in_portfolio": True},
                        "tradingview": tradingview_compact_preopen_row(tv_snapshot) if compact else tv_snapshot,
                        "tradingview_error": None,
                    }
                )
            except Exception as exc:
                errors.append({"symbol": symbol, "exchange": exchange, "error": str(exc)})
        return {
            "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "account_id": account_id,
            "tenant_session_id": self.active_session_id,
            "market": market,
            "authenticated": authenticated,
            "compact": compact,
            "coverage_policy": coverage_policy,
            "coverage_target_percent": coverage_target_percent,
            "coverage_targets": list(normalized_targets.values()),
            "rows": rows,
            "errors": errors,
            "unsafe_for_execution": bool(errors),
            "note": (
                "Read-only pre-open review bundle. Avanza remains source of truth for "
                "account/orders/stops; TradingView supplies market context. No full-holding "
                "SELL target is inferred without an explicit percentage or exact strategy targets."
            ),
        }

    def account_snapshot_for_cache(self, account_id: str) -> tuple[AccountDataSnapshot, AvanzaTenantSession | None]:
        token = str(account_id or "").strip()
        context = self.active_tenant_session()
        if context is not None:
            snapshot = context.account_snapshots.get(token)
            if snapshot is None:
                snapshot = AccountDataSnapshot(account_id=token)
                context.account_snapshots[token] = snapshot
            return snapshot, context
        snapshot = self.account_snapshot_cache.get(token)
        if snapshot is None:
            snapshot = AccountDataSnapshot(account_id=token)
            self.account_snapshot_cache[token] = snapshot
        return snapshot, None

    def cached_at_is_fresh(self, refreshed_at: datetime | None) -> bool:
        if refreshed_at is None:
            return False
        if refreshed_at.tzinfo is None:
            return datetime.now() - refreshed_at < timedelta(seconds=ACCOUNT_READ_CACHE_SECONDS)
        return datetime.now(timezone.utc) - refreshed_at < timedelta(seconds=ACCOUNT_READ_CACHE_SECONDS)

    def cached_portfolio_data(self, avanza: Any, account_id: str, *, refresh: bool = False) -> dict[str, Any]:
        snapshot, context = self.account_snapshot_for_cache(account_id)
        if (
            not refresh
            and isinstance(snapshot.portfolio_data, dict)
            and any(isinstance(snapshot.portfolio_data.get(section), list)
                    for section in ("withOrderbook", "withoutOrderbook"))
            and all(section not in snapshot.portfolio_data
                    or isinstance(snapshot.portfolio_data[section], list)
                    and all(isinstance(row, dict) and account_id_for_item(row)
                            and (section != "withOrderbook" or nested_value(row, "instrument", "orderbook", "id"))
                            for row in snapshot.portfolio_data[section])
                    for section in ("withOrderbook", "withoutOrderbook"))
            and not (snapshot.portfolio_data.get("error") or snapshot.portfolio_data.get("errors"))
            and self.cached_at_is_fresh(snapshot.portfolio_refreshed_at)
        ):
            return snapshot.portfolio_data
        try:
            data = avanza.get_accounts_positions()
            if not isinstance(data, dict):
                raise RuntimeError(f"Unexpected portfolio response type: {type(data).__name__}")
            sections = ("withOrderbook", "withoutOrderbook")
            if data.get("error") or data.get("errors") or not any(key in data for key in sections):
                raise RuntimeError("Portfolio response has no valid position collections.")
            for key in sections:
                if key in data and (not isinstance(data[key], list)
                                    or any(not isinstance(row, dict) for row in data[key])):
                    raise RuntimeError("Portfolio collections must be lists of objects.")
                for row in data.get(key, []):
                    if not account_id_for_item(row) or key == "withOrderbook" and not nested_value(row, "instrument", "orderbook", "id"):
                        raise RuntimeError("Portfolio row is missing its account or orderbook identity.")
        except Exception:
            snapshot.portfolio_refreshed_at = None
            raise
        if context is not None:
            self.update_tenant_account_snapshot(context, account_id, portfolio_data=data)
        else:
            snapshot.portfolio_data = data
            snapshot.portfolio_refreshed_at = datetime.now(timezone.utc)
            snapshot.refreshed_at = snapshot.portfolio_refreshed_at
        if str(account_id or "") == str(self.selected_account_id or ""):
            self.latest_portfolio_data = data
        return data

    def cached_stoploss_items(self, avanza: Any, account_id: str, *, refresh: bool = False) -> list[dict[str, Any]]:
        snapshot, context = self.account_snapshot_for_cache(account_id)
        if (not refresh and self.cached_at_is_fresh(snapshot.stoploss_refreshed_at)
                and all(isinstance(item, dict) and stop_loss_account_id(item)
                        and stop_loss_order_book_id(item) and str(item.get("status") or "").strip()
                        for item in snapshot.stoploss_items)):
            return list(snapshot.stoploss_items)
        try:
            data = avanza.get_all_stop_losses()
            if not isinstance(data, list):
                raise RuntimeError(f"Unexpected stop-loss response type: {type(data).__name__}")
            if any(not isinstance(item, dict) for item in data):
                raise RuntimeError("Stop-loss rows must be objects.")
            if any(not stop_loss_account_id(item) or not stop_loss_order_book_id(item)
                   or not str(item.get("status") or "").strip() for item in data):
                raise RuntimeError("Stop-loss row is missing account, orderbook or status identity.")
            # Validate aliases before selecting one account; contradictory rows
            # cannot silently vanish from its fresh inventory.
            for row in data:
                native_account_id(row)
                native_book_id(row)
        except Exception:
            snapshot.stoploss_refreshed_at = None
            raise
        items = data
        if context is not None:
            self.update_tenant_account_snapshot(context, account_id, stoploss_items=items)
            snapshot = context.account_snapshots.get(str(account_id or "").strip(), snapshot)
        else:
            snapshot.stoploss_items = [
                item for item in items if stop_loss_matches_filters(item, account_id=account_id or None)
            ]
            snapshot.stoploss_refreshed_at = datetime.now(timezone.utc)
            snapshot.orders_refreshed_at = snapshot.stoploss_refreshed_at
            snapshot.refreshed_at = snapshot.stoploss_refreshed_at
        if str(account_id or "") == str(self.selected_account_id or ""):
            self.latest_stoploss_items = list(snapshot.stoploss_items)
        return list(snapshot.stoploss_items)

    def cached_open_order_items(
        self,
        avanza: Any,
        account_id: str,
        *,
        refresh: bool = False,
        require_raw: bool = False,
    ) -> tuple[Any, list[dict[str, Any]]]:
        snapshot, context = self.account_snapshot_for_cache(account_id)
        if (
            not refresh
            and self.cached_at_is_fresh(snapshot.open_orders_refreshed_at)
            and snapshot.open_orders_payload is not None
        ):
            return snapshot.open_orders_payload if require_raw else None, list(snapshot.open_order_items)
        try:
            data = avanza.get_orders()
            items = validated_open_order_items(data)
        except Exception:
            # An unavailable read is not evidence of zero exposure, even if a
            # previous response is still inside the monitoring cache window.
            if context is not None:
                context.invalidate_open_orders()
            else:
                for cached in self.account_snapshot_cache.values():
                    cached.invalidate_open_orders()
            self.latest_open_order_items = []
            self.on_state_changed("orders")
            raise
        snapshot.record_open_orders(data, [
            item for item in items if open_order_matches_filters(item, account_id=account_id or None)
        ], datetime.now(timezone.utc))
        if str(account_id or "") == str(self.selected_account_id or ""):
            self.latest_open_order_items = list(snapshot.open_order_items)
        return data if require_raw else None, list(snapshot.open_order_items)

    def filtered_portfolio_items(
        self,
        avanza: Any,
        account_id: str,
        *,
        orderbook_id: str | None = None,
        instrument_name: str | None = None,
        refresh: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        data = self.cached_portfolio_data(avanza, account_id, refresh=refresh)
        items: list[dict[str, Any]] = []
        for section in ("withOrderbook", "withoutOrderbook"):
            for item in data.get(section, []):
                if not isinstance(item, dict) or not matches_account(item, account_id or None):
                    continue
                if orderbook_id and position_order_book_id(item) != str(orderbook_id):
                    continue
                if not name_matches_filter(nested_value(item, "instrument", "name"), instrument_name):
                    continue
                items.append(item)
        return data, items

    def portfolio_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        orderbook_id: str | None = None,
        instrument_name: str | None = None,
        compact: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        _data, items = self.filtered_portfolio_items(
            avanza,
            account_id,
            orderbook_id=orderbook_id,
            instrument_name=instrument_name,
            refresh=refresh,
        )
        return self.portfolio_from_items(account_id, items, compact=compact)

    def portfolio_from_items(self, account_id: str, items: list[dict], *, compact: bool) -> dict[str, Any]:
        positions = [position_mcp_dict(item, self.realtime_status_for_position(item)) for item in items]
        if compact:
            positions = [
                {
                    "stock": row["stock"],
                    "orderbook_id": row["orderbook_id"],
                    "volume": row["volume"],
                    "value": row["Value"],
                    "avg_price": row["Avg Price"],
                    "day_percent": row["Day %"],
                    "day_sek": row["Day SEK"],
                    "profit_percent": row["Profit %"],
                    "profit": row["Profit"],
                    "realtime": row["Real-time"],
                }
                for row in positions
            ]
        return {
            "account_id": account_id or None,
            "positions": positions,
        }

    def filtered_stoploss_items(
        self,
        avanza: Any,
        account_id: str,
        *,
        orderbook_id: str | None = None,
        instrument_name: str | None = None,
        side: str | None = None,
        status: str | None = None,
        refresh: bool = False,
    ) -> list[dict[str, Any]]:
        data = self.cached_stoploss_items(avanza, account_id, refresh=refresh)
        return [
            item
            for item in data
            if isinstance(item, dict)
            and stop_loss_matches_filters(
                item,
                account_id=account_id or None,
                orderbook_id=orderbook_id,
                instrument_name=instrument_name,
                side=side,
                status=status,
            )
        ]

    def stoploss_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        orderbook_id: str | None = None,
        instrument_name: str | None = None,
        side: str | None = None,
        status: str | None = None,
        compact: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        items = self.filtered_stoploss_items(
            avanza,
            account_id,
            orderbook_id=orderbook_id,
            instrument_name=instrument_name,
            side=side,
            status=status,
            refresh=refresh,
        )
        rows = [self.stoploss_mcp_row(item) for item in items]
        strategy_metadata = self.stoploss_strategy_summary(account_id, rows)
        if compact:
            rows = [
                {
                    "stop_loss_id": row["stop_loss_id"],
                    "status": row["status"],
                    "account_id": row["account_id"],
                    "stock": row["stock"],
                    "orderbook_id": row["orderbook_id"],
                    "side": row["side"],
                    "volume": row["volume"],
                    "trigger_type": row["trigger_type"],
                    "trigger_value": row["trigger_value"],
                    "trigger_value_type": row["trigger_value_type"],
                    "order_price": row["order_price"],
                    "order_price_type": row["order_price_type"],
                    "valid_until": row["valid_until"],
                    "strategy_intent": row["strategy_intent"],
                    "strategy_reason": row["strategy_reason"],
                    "strategy_source": row["strategy_source"],
                    "strategy_metadata_status": row["strategy_metadata_status"],
                    "strategy_metadata_mismatches": row[
                        "strategy_metadata_mismatches"
                    ],
                }
                for row in rows
            ]
        return {
            "account_id": account_id or None,
            "stoplosses": rows,
            "strategy_metadata": strategy_metadata,
        }

    def filtered_open_order_items(
        self,
        avanza: Any,
        account_id: str,
        *,
        orderbook_id: str | None = None,
        instrument_name: str | None = None,
        side: str | None = None,
        status: str | None = None,
        refresh: bool = False,
        require_raw: bool = False,
    ) -> tuple[Any, list[dict[str, Any]]]:
        if side and side.strip().upper() not in {"BUY", "SELL"}:
            raise ValueError("Open-order side filter must be BUY or SELL.")
        data, items = self.cached_open_order_items(avanza, account_id, refresh=refresh, require_raw=require_raw)
        filtered_items = [
            item
            for item in items
            if isinstance(item, dict)
            and open_order_matches_filters(
                item,
                account_id=account_id or None,
                orderbook_id=orderbook_id,
                instrument_name=instrument_name,
                side=side,
                status=status,
            )
        ]
        return data, filtered_items

    def open_orders_snapshot(
        self,
        avanza: Any,
        account_id: str,
        include_raw: bool = False,
        *,
        orderbook_id: str | None = None,
        instrument_name: str | None = None,
        side: str | None = None,
        status: str | None = None,
        compact: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        data, filtered_items = self.filtered_open_order_items(
            avanza,
            account_id,
            orderbook_id=orderbook_id,
            instrument_name=instrument_name,
            side=side,
            status=status,
            refresh=refresh,
            require_raw=True,
        )
        orders = [open_order_mcp_dict(item) for item in filtered_items]
        fund_orders = fund_order_items(
            data, account_id=account_id, orderbook_id=orderbook_id,
            instrument_name=instrument_name, side=side, status=status,
        )
        if compact:
            orders = [
                {
                    "order_id": row["order_id"],
                    "account_id": row["account_id"],
                    "orderbook_id": row["order_book_id"],
                    "stock": row["Stock"],
                    "side": row["side"],
                    "volume": row["Volume"],
                    "ordered_volume": row["ordered_volume"],
                    "remaining_volume": row["remaining_volume"],
                    "filled_volume": row["filled_volume"],
                    "price": row["Price"],
                    "valid_until": row["Valid Until"],
                    "status": row["Status"],
                }
                for row in orders
            ]
        snapshot: dict[str, Any] = {
            "account_id": account_id or None,
            "orders": orders,
            "fund_orders": payload_to_json_safe(fund_orders),
            "fund_order_count": len(fund_orders) if fund_orders is not None else None,
            "fund_orders_available": fund_orders is not None,
        }
        if include_raw:
            snapshot["raw"] = payload_to_json_safe(data)
            snapshot["raw_scope"] = "TENANT_LOGIN"
        return snapshot

    def transactions_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        orderbook_id: str | None = None,
        instrument_name: str | None = None,
        side: str | None = None,
        status: str | None = None,
        transactions_from: date | None = None,
        transactions_to: date | None = None,
        types: Any = None,
        isin: str | None = None,
        max_elements: int = 1000,
        executed_only: bool = True,
        compact: bool = False,
        include_raw: bool = False,
        include_rows: bool = True,
    ) -> dict[str, Any]:
        transaction_types = parse_transaction_types(types)
        account = self.account_by_id(account_id) if account_id else None
        account_name = str((account or {}).get("name") or "")
        payload = avanza.get_transactions_details(
            transaction_details_types=transaction_types,
            transactions_from=transactions_from,
            transactions_to=transactions_to,
            isin=isin,
            max_elements=max_elements,
        )
        items, first_date = transactions_items(payload)
        local_date_filter_applied = transactions_from is not None or transactions_to is not None
        out_of_range_rows_filtered = sum(
            1
            for item in items
            if local_date_filter_applied
            and transaction_trade_day(item) is not None
            and not transaction_in_date_range(item, transactions_from, transactions_to)
        )
        unparseable_date_rows_filtered = sum(
            1
            for item in items
            if local_date_filter_applied and transaction_trade_day(item) is None
        )
        matching = (
            item for item in items
            if transaction_in_date_range(item, transactions_from, transactions_to)
            and transaction_matches_instrument_filters(
                item,
                account_id=account_id or None,
                account_name=account_name or None,
                orderbook_id=orderbook_id,
                instrument_name=instrument_name,
                side=side,
                status=status,
                executed_only=executed_only,
            )
        )
        rows = [transaction_history_dict_row(item) for item in matching] if include_rows else []
        if compact and include_rows:
            rows = [
                {
                    "date": row["Trade Date"],
                    "stock": row["Stock"],
                    "type": row["Type"],
                    "volume": row["Volume"],
                    "price": row["Price"],
                    "amount": row["Amount"],
                    "result": row["Result"],
                }
                for row in rows
            ]
        truncation_risk = len(items) >= max_elements
        response = {
            "account_id": account_id or None,
            "executed_only": executed_only,
            "types": [item.value for item in transaction_types],
            "transactions_from": transactions_from.isoformat() if transactions_from else None,
            "transactions_to": transactions_to.isoformat() if transactions_to else None,
            "first_available_date": first_date,
            "max_elements": max_elements,
            "fetched_count": len(items),
            "returned_count": len(rows),
            "local_date_filter_applied": local_date_filter_applied,
            "out_of_range_rows_filtered": out_of_range_rows_filtered,
            "unparseable_date_rows_filtered": unparseable_date_rows_filtered,
            "truncation_risk": truncation_risk,
        }
        if include_rows:
            response["transactions"] = rows
        else:
            response["omitted_row_count"] = sum(1 for _ in matching)
        if include_raw:
            safe_payload = payload_to_json_safe(payload)
            safe_items, _safe_first_date = transactions_items(safe_payload)
            raw_items = [
                item
                for item in safe_items
                if transaction_in_date_range(item, transactions_from, transactions_to)
                and (not account_id or transaction_account_id(item) == str(account_id))
                and transaction_matches_instrument_filters(
                    item,
                    account_id=account_id or None,
                    account_name=account_name or None,
                    orderbook_id=orderbook_id,
                    instrument_name=instrument_name,
                    side=side,
                    status=status,
                    executed_only=executed_only,
                )
            ]
            foreign_rows = 0
            unidentified_rows = 0
            if account_id:
                for item in safe_items:
                    item_account_id = transaction_account_id(item)
                    if item_account_id and item_account_id != str(account_id):
                        foreign_rows += 1
                    elif not item_account_id:
                        unidentified_rows += 1

            if isinstance(safe_payload, dict):
                raw_payload = dict(safe_payload)
                raw_key = "transactions" if "transactions" in raw_payload else "items"
                if raw_key in raw_payload:
                    raw_payload[raw_key] = raw_items
            elif isinstance(safe_payload, list):
                raw_payload = raw_items
            else:
                raw_payload = safe_payload
            response["raw_payload"] = raw_payload
            response["raw_scope"] = {
                "account_id": account_id or None,
                "exact_account_scope": bool(account_id),
                "source_rows": len(safe_items),
                "returned_rows": len(raw_items),
                "foreign_rows_filtered": foreign_rows,
                "unidentified_rows_filtered": unidentified_rows,
                "out_of_range_rows_filtered": out_of_range_rows_filtered,
                "unparseable_date_rows_filtered": unparseable_date_rows_filtered,
            }
        if truncation_risk:
            response["warning"] = (
                f"Fetched count reached max_elements={max_elements}; older transactions may be "
                "missing. Re-run with a higher max_elements or a narrower date range."
            )
        return response

    def instrument_state_snapshot(
        self,
        avanza: Any,
        account_id: str,
        orderbook_id: str,
        *,
        transactions_from: date | None = None,
        transactions_to: date | None = None,
        include_raw_orders: bool = True,
    ) -> dict[str, Any]:
        account_id = account_id or self.require_selected_account_id()
        orderbook_id = str(orderbook_id)
        _portfolio_data, positions = self.filtered_portfolio_items(avanza, account_id, orderbook_id=orderbook_id)
        stoploss_items = self.filtered_stoploss_items(avanza, account_id, orderbook_id=orderbook_id)
        _orders_payload, open_order_items_for_instrument = self.filtered_open_order_items(
            avanza,
            account_id,
            orderbook_id=orderbook_id,
        )
        transaction_snapshot = self.transactions_snapshot(
            avanza,
            account_id,
            orderbook_id=orderbook_id,
            transactions_from=transactions_from,
            transactions_to=transactions_to,
            max_elements=1000,
            executed_only=False,
            compact=True,
        )
        quote = self.orderbook_quotes_snapshot([orderbook_id], refresh=True)["quotes"][0]
        active_buy_stops = [
            self.stoploss_mcp_row(item)
            for item in stoploss_items
            if str(item.get("status", "")).upper() == "ACTIVE" and stop_loss_side(item) == "BUY"
        ]
        active_sell_stops = [
            self.stoploss_mcp_row(item)
            for item in stoploss_items
            if str(item.get("status", "")).upper() == "ACTIVE" and stop_loss_side(item) == "SELL"
        ]
        non_active_stops = [
            self.stoploss_mcp_row(item)
            for item in stoploss_items
            if str(item.get("status", "")).upper() != "ACTIVE"
        ]
        open_orders = [open_order_mcp_dict(item) for item in open_order_items_for_instrument]
        failed_orders = [
            row
            for row in open_orders
            if str(row.get("Status", "")).upper() in {"ERROR", "FAILED", "REJECTED", "FAULTY", "FELAKTIG"}
        ]
        position = positions[0] if positions else None
        snapshot = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "account_id": account_id,
            "orderbook_id": orderbook_id,
            "quote": quote,
            "position": position_mcp_dict(position, self.realtime_status_for_position(position)) if position else None,
            "active_buy_stops": active_buy_stops,
            "active_sell_stops": active_sell_stops,
            "non_active_or_error_stops": non_active_stops,
            "open_orders": open_orders,
            "raw_open_orders_included": include_raw_orders,
            "failed_orders": failed_orders,
            "recent_transactions": transaction_snapshot["transactions"],
            "protection": summarize_stop_protection(position, stoploss_items),
            "strategy_metadata": self.stoploss_strategy_summary(
                account_id,
                [*active_buy_stops, *active_sell_stops, *non_active_stops],
            ),
        }
        if include_raw_orders:
            snapshot["open_orders_raw"] = payload_to_json_safe(open_order_items_for_instrument)
        return snapshot

    def protection_gaps_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        exclude_orderbook_ids: list[str] | None = None,
        exclude_eth: bool = False,
        coverage_target_percent: float | None = None,
        coverage_targets: list[dict[str, Any]] | None = None,
        exclude_non_stop_eligible: bool = True,
    ) -> dict[str, Any]:
        account_id = account_id or self.require_selected_account_id()
        excludes = {str(item) for item in (exclude_orderbook_ids or [])}
        normalized_targets = normalize_sell_coverage_targets(coverage_targets)
        coverage_policy, target_fraction = resolve_sell_coverage_policy(
            coverage_target_percent,
            normalized_targets,
        )
        _portfolio_data, positions = self.filtered_portfolio_items(avanza, account_id)
        stoploss_items = self.filtered_stoploss_items(avanza, account_id)
        positions_by_orderbook = {
            position_order_book_id(position): position
            for position in positions
            if position_order_book_id(position)
        }
        stoplosses_by_orderbook: dict[str, list[dict[str, Any]]] = {}
        for item in stoploss_items:
            stoplosses_by_orderbook.setdefault(stop_loss_order_book_id(item), []).append(item)

        orderbook_ids = list(positions_by_orderbook)
        orderbook_ids.extend(
            orderbook_id
            for orderbook_id in stoplosses_by_orderbook
            if orderbook_id and orderbook_id not in positions_by_orderbook
        )
        orderbook_ids.extend(
            orderbook_id
            for orderbook_id in normalized_targets
            if orderbook_id not in positions_by_orderbook
            and orderbook_id not in stoplosses_by_orderbook
        )

        rows: list[dict[str, Any]] = []
        skipped_non_eligible: list[dict[str, str]] = []
        for orderbook_id in orderbook_ids:
            position = positions_by_orderbook.get(orderbook_id)
            instrument_stops = stoplosses_by_orderbook.get(orderbook_id, [])
            stock = (
                str(nested_value(position, "instrument", "name") or "")
                if isinstance(position, dict)
                else next(
                    (stop_loss_stock_name(item) for item in instrument_stops if stop_loss_stock_name(item)),
                    "",
                )
            )
            if orderbook_id in excludes:
                continue
            if exclude_eth and instrument_is_eth_like(stock, orderbook_id):
                continue
            if exclude_non_stop_eligible and isinstance(position, dict):
                instrument_type = str(nested_value(position, "instrument", "type") or "").upper()
                if not orderbook_id or instrument_type in {"FUND", "MUTUAL_FUND", "EXCHANGE_TRADED_FUND"}:
                    skipped_non_eligible.append({"stock": stock, "orderbook_id": orderbook_id, "instrument_type": instrument_type})
                    continue

            summary = summarize_stop_protection(position, instrument_stops)
            target_spec = normalized_targets.get(orderbook_id)
            if target_spec is not None:
                requested_target_volume = float(target_spec["target_sell_volume"])
                target_source = "EXACT_STRATEGY_TARGET"
            elif target_fraction is not None:
                requested_target_volume = summary["holding_volume"] * target_fraction
                target_source = "EXPLICIT_MECHANICAL_PERCENTAGE"
            else:
                requested_target_volume = summary["active_sell_stop_volume"]
                target_source = "CURRENT_ACTIVE_SELL_BASELINE"

            effective_target_volume = min(requested_target_volume, summary["holding_volume"])
            adjusted_gap = max(
                effective_target_volume - summary["active_sell_stop_volume"],
                0.0,
            )
            issue_types: list[str] = []
            if requested_target_volume > summary["holding_volume"]:
                issue_types.append("TARGET_EXCEEDS_HOLDING")
            if adjusted_gap > 0:
                issue_types.append("MISSING_TARGET_SELL_VOLUME")
            if summary["failed_sell_stop_volume"] > 0:
                issue_types.append("FAILED_SELL_STOP")
            if summary["sell_overcoverage"] > 0:
                issue_types.append("SELL_OVERCOVERAGE")
            if not issue_types:
                continue
            rows.append(
                {
                    "stock": stock,
                    "orderbook_id": orderbook_id,
                    **summary,
                    "coverage_policy": coverage_policy,
                    "coverage_target_percent": coverage_target_percent,
                    "target_source": target_source,
                    "strategy_target_supplied": target_spec is not None,
                    "target_strategy_intent": (
                        target_spec.get("strategy_intent") if target_spec else None
                    ),
                    "target_strategy_reason": (
                        target_spec.get("strategy_reason") if target_spec else None
                    ),
                    "target_sell_stop_volume": requested_target_volume,
                    "effective_target_sell_stop_volume": effective_target_volume,
                    "adjusted_protection_gap": adjusted_gap,
                    "issue_types": issue_types,
                }
            )

        failed_statuses = {"ERROR", "FAILED", "REJECTED", "FAULTY", "FELAKTIG"}
        failed_buy_stops = [
            self.stoploss_mcp_row(item)
            for item in stoploss_items
            if str(item.get("status", "")).upper() in failed_statuses
            and stop_loss_side(item) == "BUY"
            and stop_loss_order_book_id(item) not in excludes
            and not (
                exclude_eth
                and instrument_is_eth_like(
                    stop_loss_stock_name(item),
                    stop_loss_order_book_id(item),
                )
            )
        ]
        failed_sell_stops = [
            self.stoploss_mcp_row(item)
            for item in stoploss_items
            if str(item.get("status", "")).upper() in failed_statuses
            and stop_loss_side(item) == "SELL"
            and stop_loss_order_book_id(item) not in excludes
            and not (
                exclude_eth
                and instrument_is_eth_like(
                    stop_loss_stock_name(item),
                    stop_loss_order_book_id(item),
                )
            )
        ]
        strategy_rows = [self.stoploss_mcp_row(item) for item in stoploss_items]
        strategy_metadata = self.stoploss_strategy_summary(account_id, strategy_rows)
        strategy_metadata_issues = [
            row
            for row in strategy_rows
            if row.get("strategy_metadata_status") != "RECORDED"
        ]
        return {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "account_id": account_id,
            "count": len(rows),
            "coverage_policy": coverage_policy,
            "coverage_target_percent": coverage_target_percent,
            "coverage_targets": list(normalized_targets.values()),
            "strategy_aware": coverage_policy == "EXACT_STRATEGY_TARGETS",
            "default_policy_note": (
                "No full-holding SELL target is inferred. Exact strategy targets are required "
                "to detect missing tactical SELL volume."
                if coverage_policy == "CURRENT_ACTIVE_SELL_BASELINE"
                else None
            ),
            "gaps": rows,
            "failed_buy_stops": failed_buy_stops,
            "failed_sell_stops": failed_sell_stops,
            "strategy_metadata": strategy_metadata,
            "strategy_metadata_issues": strategy_metadata_issues,
            "skipped_non_stop_eligible": skipped_non_eligible,
        }

    def sold_today_buyback_state_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        trade_date: date | None = None,
        tight_trigger_percent_max: float = 8.0,
    ) -> dict[str, Any]:
        account_id = account_id or self.require_selected_account_id()
        target_date = trade_date or datetime.now(STOCKHOLM_TIMEZONE).date()
        transaction_types = [TransactionsDetailsType.BUY, TransactionsDetailsType.SELL]
        cap = 5000
        payload = avanza.get_transactions_details(
            transaction_details_types=transaction_types,
            transactions_from=target_date,
            transactions_to=target_date,
            max_elements=cap,
        )
        sold_rows = summarize_sold_transactions(payload, account_id=account_id, day=target_date, cap=cap)
        books = {row["orderbook_id"] for row in sold_rows}
        holdings: dict[str, float] = {}
        stops_by_book: dict[str, list] = {}
        failed_buy_stops_by_book: dict[str, list] = {}
        orders_by_book: dict[str, list] = {}
        if books:
            # Work from the full native collections: display deduplication and
            # account-name fallbacks are not proof that no other exposure exists.
            portfolio = self.cached_portfolio_data(avanza, account_id, refresh=True)
            _validate_position_envelope(portfolio)
            for section in ("withOrderbook", "withoutOrderbook"):
                for item in portfolio[section]:
                    if native_account_id(item) != account_id:
                        continue
                    book = native_book_id(item)
                    if book not in books:
                        continue
                    volume = native_quantity(item.get("volume"))
                    if volume < 0 or book in holdings:
                        raise ValueError("Ambiguous native sale-book holding.")
                    holdings[book] = volume

            stop_items = avanza.get_all_stop_losses()
            if not isinstance(stop_items, list) or not all(isinstance(item, dict) for item in stop_items):
                raise ValueError("Sale recovery requires the complete native stop collection.")
            seen_stops = set()
            for item in stop_items:
                if native_account_id(item) != account_id:
                    continue
                book = native_book_id(item)
                sid = native_id("stop ID", item.get("id"), item.get("stopLossId"))
                if sid in seen_stops:
                    raise ValueError("Duplicate native stop ID in sale recovery inventory.")
                seen_stops.add(sid)
                if book not in books:
                    continue
                status = native_id("stop status", item.get("status"), item.get("state")).upper()
                if status in {"CANCELLED", "CANCELED", "DELETED", "EXPIRED", "TRIGGERED", "FILLED"}:
                    continue
                side = native_id("stop side", nested_value(item, "order", "type"), item.get("side"), item.get("orderType")).upper()
                if side not in ("BUY", "SELL"):
                    raise ValueError("Unknown sale-book stop side.")
                if status in {"ERROR", "FAILED", "REJECTED", "FAULTY", "FELAKTIG"}:
                    if side == "BUY":
                        failed_buy_stops_by_book.setdefault(book, []).append({"stop_loss_id": sid, "status": status})
                    continue
                if (status != "ACTIVE" or item.get("error") or item.get("errors")
                        or any(k in item and item[k] is not False for k in ("cancelled", "canceled"))
                        or item.get("cancelDate") not in (None, "")):
                    raise ValueError("Unresolved sale-book stop status.")
                if side == "BUY":
                    volume = native_quantity(nested_value(item, "order", "volume"))
                    if volume <= 0 or item.get("volume") is not None and native_quantity(item["volume"]) != volume:
                        raise ValueError("Unresolved sale-book BUY stop quantity.")
                    stops_by_book.setdefault(book, []).append(item)

            orders, _ = self.cached_open_order_items(avanza, account_id, refresh=True, require_raw=True)
            seen_orders = set()
            for bucket, item, group in _native_orders(orders, account_id, require_funds=False, include_cancelled=True):
                if native_account_id(item, group) != account_id or bucket in ("fundOrders", "fund_orders"):
                    continue
                book = native_book_id(item)
                oid = native_id("order ID", item.get("id"), item.get("orderId"), item.get("order_id"))
                if oid in seen_orders:
                    raise ValueError("Duplicate native order ID in sale recovery inventory.")
                seen_orders.add(oid)
                if book not in books:
                    continue
                side = native_id("order side", item.get("side"), item.get("type"), item.get("orderType"),
                                 item.get("order_type"), {"buyOrders": "BUY", "sellOrders": "SELL"}.get(bucket)).upper()
                if side not in ("BUY", "SELL"):
                    raise ValueError("Unknown sale-book order side.")
                order = open_order_mcp_dict(item)
                order.update({"order_id": oid, "Order ID": oid, "Account ID": account_id, "account_id": account_id,
                              "Side": side, "side": side, "Order Book ID": book, "order_book_id": book})
                orders_by_book.setdefault(book, []).append(order)
        rows: list[dict[str, Any]] = []
        for sold in sold_rows:
            orderbook_id = sold["orderbook_id"]
            buy_stops = stops_by_book.get(orderbook_id, ())
            sale_lots = sold["sale_lots"]
            sale_clock = sale_lots[0]["executed_at_utc"] if len(sale_lots) == 1 else None
            tight_volume = 0.0
            deep_volume = 0.0
            unclassified_volume = 0.0
            attributed_active_buyback_volume = 0.0
            active_buy_stop_attribution: list[dict[str, Any]] = []
            for item in buy_stops:
                volume = stop_loss_volume(item)
                trigger_percent = stop_loss_trigger_percent(item)
                trigger_bucket = "UNCLASSIFIED"
                if trigger_percent is None:
                    unclassified_volume += volume
                elif trigger_percent <= tight_trigger_percent_max:
                    tight_volume += volume
                    trigger_bucket = "TIGHT"
                else:
                    deep_volume += volume
                    trigger_bucket = "DEEP"
                strategy_row = self.stoploss_mcp_row(item)
                counts_as_recovery, attribution_reason = sold_slice_recovery_stop_attribution(
                    strategy_row,
                    target_date=target_date,
                )
                if counts_as_recovery:
                    recorded = strategy_row.get("strategy_updated_at") or strategy_row.get("strategy_recorded_at")
                    try:
                        review = datetime.fromisoformat(str(recorded))
                    except ValueError:
                        review = None
                    if not sale_clock or review is None or review.tzinfo is None or review <= datetime.fromisoformat(sale_clock):
                        counts_as_recovery = False
                        attribution_reason = "NO_UNIQUE_VERIFIED_POST_SALE_REVIEW"
                    else:
                        attributed_active_buyback_volume += volume
                active_buy_stop_attribution.append(
                    {
                        "stop_loss_id": strategy_row.get("stop_loss_id"),
                        "volume": volume,
                        "trigger_bucket": trigger_bucket,
                        "strategy_intent": strategy_row.get("strategy_intent"),
                        "strategy_metadata_status": strategy_row.get("strategy_metadata_status"),
                        "strategy_recorded_at": strategy_row.get("strategy_recorded_at"),
                        "strategy_updated_at": strategy_row.get("strategy_updated_at"),
                        "counts_as_sold_slice_recovery": counts_as_recovery,
                        "attribution_reason": attribution_reason,
                    }
                )
            observed_orders = orders_by_book.get(orderbook_id, [])
            generated_orders = [o for o in observed_orders if o["remaining_volume"] is not None and o["remaining_volume"] > 0]
            unknown_orders = [o for o in observed_orders if o["remaining_volume"] is None]
            failed_orders = [o for o in observed_orders if o["Status"].upper() in {"ERROR", "FAILED", "REJECTED", "FAULTY", "FELAKTIG"}]
            failed_buys = [o for o in failed_orders if o["side"] == "BUY"]
            failed_buy_order_volume = (sum(o["ordered_volume"] for o in failed_buys)
                                       if all(o["ordered_volume"] is not None for o in failed_buys) else None)
            open_buy_order_volume = (None if any(o["side"] == "BUY" for o in unknown_orders) else
                                     sum(o["remaining_volume"] for o in generated_orders if o["side"] == "BUY"))
            sold_volume = sold["sold_volume"]
            active_buy_stop_volume = tight_volume + deep_volume + unclassified_volume
            attributed_active_buyback_volume = min(attributed_active_buyback_volume, sold_volume)
            # Native bookings do not carry a durable source-sale allocation.
            # Even a sole strictly earlier sale is only a potential link.
            raw_buy_volume = sum(fill["volume"] for fill in sold["same_day_buy_fills"])
            for lot in sale_lots:
                lot["disposition_status"] = "NOT_VERIFIED"
                lot["economically_unrestored_volume"] = lot["volume"]
                lot["reserved_volume"] = attributed_active_buyback_volume if len(sale_lots) == 1 else 0
            missing = sold_volume - attributed_active_buyback_volume
            rows.append(
                {
                    **sold,
                    "current_holding": holdings.get(orderbook_id, 0),
                    "same_day_buy_fill_volume": raw_buy_volume,
                    "attributed_buy_fill_volume": 0,
                    "economically_unrestored_volume": sold_volume,
                    "active_tight_buyback_volume": tight_volume,
                    "active_deep_buyback_volume": deep_volume,
                    "active_unclassified_buyback_volume": unclassified_volume,
                    "active_buy_stop_volume": active_buy_stop_volume,
                    "attributed_active_buyback_volume": attributed_active_buyback_volume,
                    "unattributed_active_buy_volume": max(
                        active_buy_stop_volume - attributed_active_buyback_volume,
                        0.0,
                    ),
                    "active_buy_stop_attribution": active_buy_stop_attribution,
                    "open_buy_order_volume": open_buy_order_volume,
                    "attributed_open_buyback_volume": 0,
                    "unattributed_open_buy_order_volume": open_buy_order_volume,
                    "failed_buy_order_volume": failed_buy_order_volume,
                    "generated_open_orders": generated_orders,
                    "observed_regular_orders": observed_orders,
                    "unknown_regular_orders": unknown_orders,
                    "order_exposure_complete": not unknown_orders and orderbook_id not in failed_buy_stops_by_book,
                    "failed_buy_stops": failed_buy_stops_by_book.get(orderbook_id, []),
                    "failed_raw_orders": failed_orders,
                    "missing_buyback_volume": missing,
                    "tight_trigger_percent_max": tight_trigger_percent_max,
                    "coverage_semantics": "POST_SALE_ATTRIBUTED_RECOVERY_ONLY",
                    "coverage_note": (
                        "Same-day BUY fills are observations, not proof of repair. A dated, reviewed active "
                        "BUY stop may reserve a unique sold lot but cannot restore inventory. Missing volume "
                        "is unreserved exposure, not a buy instruction. No regular order implies a parent link."
                    ),
                }
            )
        return {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "account_id": account_id,
            "date": target_date.isoformat(),
            "transaction_window_complete": True,
            "order_exposure_complete": all(row["order_exposure_complete"] for row in rows),
            "items": rows,
        }

    def recovery_reachability_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        max_fixed_distance_percent: float = 15.0,
        max_practical_fixed_distance_percent: float = 8.0,
        max_reversal_trigger_percent: float = 4.0,
    ) -> dict[str, Any]:
        """Audit whether active BUY rows are plausible recovery paths."""

        account_id = account_id or self.require_selected_account_id()
        stoploss_items = self.filtered_stoploss_items(avanza, account_id, refresh=True)
        buy_rows = [
            self.stoploss_mcp_row(item)
            for item in stoploss_items
            if stop_loss_side(item) == "BUY"
            and str(item.get("status", "")).upper() == "ACTIVE"
        ]
        orderbook_ids = sorted(
            {
                str(row.get("orderbook_id") or "").strip()
                for row in buy_rows
                if str(row.get("orderbook_id") or "").strip()
            }
        )
        quotes = self.orderbook_quotes_snapshot(orderbook_ids, refresh=True) if orderbook_ids else {}
        quote_map = {
            str(row.get("orderbook_id") or ""): row.get("last")
            for row in quotes.get("quotes", [])
        }
        audit = audit_buy_reachability(
            buy_rows,
            quotes_by_orderbook=quote_map,
            max_fixed_distance_percent=max_fixed_distance_percent,
            max_practical_fixed_distance_percent=max_practical_fixed_distance_percent,
            max_reversal_trigger_percent=max_reversal_trigger_percent,
        )
        # A stored plan can only explain a live order while its position,
        # protection and stop terms still match. An empty BUY set needs no quotes.
        plans_by_orderbook = {}
        if orderbook_ids:
            evidence = self.position_strategy_live_snapshot(
                avanza, account_id, orderbook_ids=orderbook_ids, refresh=True,
            )
            for row in evidence["position_strategy"]["positions"]:
                book = row["orderbook_id"]
                plan = row.get("position_strategy")
                if not plan:
                    continue
                matching_stops = [
                    stop for stop in buy_rows if stop["orderbook_id"] == book
                ]
                plans_by_orderbook[book] = {
                    **(row.get("recorded_live_state") or {}),
                    **plan,
                    "live_evidence_current": (
                        row["position_strategy_status"] == "RECORDED"
                        and row["position_protection_status"] == "VALID"
                        and row["active_buy_count"] == len(matching_stops)
                        and all(stop.get("strategy_metadata_status") == "RECORDED" for stop in matching_stops)
                        and evidence["stoploss_strategy"]["complete"]
                        and not evidence["stop_error_count"] and not evidence["order_error_count"]
                    ),
                }
        audit = govern_recovery_reachability(
            audit,
            plans_by_orderbook=plans_by_orderbook,
        )
        return {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "account_id": account_id,
            "quote_timestamp": quotes.get("timestamp"),
            **audit,
        }

    def recent_fills_needing_protection_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        since: date | None = None,
        exclude_eth: bool = True,
        coverage_target_percent: float | None = None,
        coverage_targets: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        account_id = account_id or self.require_selected_account_id()
        since_date = since or date.today()
        payload = avanza.get_transactions_details(
            transaction_details_types=[TransactionsDetailsType.BUY, TransactionsDetailsType.SELL],
            transactions_from=since_date,
            transactions_to=None,
            max_elements=5000,
        )
        items, _first_date = transactions_items(payload)
        items = [
            item
            for item in items
            if transaction_in_date_range(item, since_date, None)
        ]
        bought_transactions = [
            item
            for item in items
            if transaction_matches_instrument_filters(
                item,
                account_id=account_id,
                side="BUY",
                executed_only=True,
            )
            and transaction_order_book_id(item)
        ]
        bought_orderbooks = {
            transaction_order_book_id(item)
            for item in bought_transactions
        }
        bought_names = {
            transaction_order_book_id(item): transaction_stock_name(item)
            for item in bought_transactions
        }
        protection = self.protection_gaps_snapshot(
            avanza,
            account_id,
            exclude_eth=exclude_eth,
            coverage_target_percent=coverage_target_percent,
            coverage_targets=coverage_targets,
        )
        rows = [
            item
            for item in protection["gaps"]
            if str(item.get("orderbook_id") or "") in bought_orderbooks
        ]
        gap_by_orderbook = {
            str(item.get("orderbook_id") or ""): item
            for item in rows
        }
        target_by_orderbook = {
            str(item.get("orderbook_id") or ""): item
            for item in protection.get("coverage_targets", [])
        }

        _portfolio_data, positions = self.filtered_portfolio_items(avanza, account_id)
        positions_by_orderbook = {
            position_order_book_id(position): position
            for position in positions
            if position_order_book_id(position)
        }
        stops_by_orderbook: dict[str, list[dict[str, Any]]] = {}
        for item in self.filtered_stoploss_items(avanza, account_id):
            stops_by_orderbook.setdefault(stop_loss_order_book_id(item), []).append(item)

        review_items: list[dict[str, Any]] = []
        for orderbook_id in sorted(bought_orderbooks):
            position = positions_by_orderbook.get(orderbook_id)
            stock = (
                str(nested_value(position, "instrument", "name") or "")
                if isinstance(position, dict)
                else bought_names.get(orderbook_id, "")
            )
            if exclude_eth and instrument_is_eth_like(stock, orderbook_id):
                continue
            summary = summarize_stop_protection(
                position,
                stops_by_orderbook.get(orderbook_id, []),
            )
            target = target_by_orderbook.get(orderbook_id)
            percentage_target_supplied = (
                protection["coverage_policy"] == "EXPLICIT_MECHANICAL_PERCENTAGE"
            )
            gap = gap_by_orderbook.get(orderbook_id)
            review_items.append(
                {
                    "stock": stock,
                    "orderbook_id": orderbook_id,
                    **summary,
                    "coverage_policy": protection["coverage_policy"],
                    "sell_target_is_explicit": bool(target) or percentage_target_supplied,
                    "strategy_classification_required": (
                        not target and not percentage_target_supplied
                    ),
                    "target_sell_stop_volume": (
                        target.get("target_sell_volume")
                        if target
                        else summary["holding_volume"] * float(coverage_target_percent) / 100.0
                        if percentage_target_supplied
                        else None
                    ),
                    "needs_sell_action": bool(
                        gap
                        and "MISSING_TARGET_SELL_VOLUME" in gap.get("issue_types", [])
                    ),
                    "issue_types": gap.get("issue_types", []) if gap else [],
                }
            )
        return {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "account_id": account_id,
            "since": since_date.isoformat(),
            "exclude_eth": exclude_eth,
            "coverage_policy": protection["coverage_policy"],
            "coverage_target_percent": coverage_target_percent,
            "coverage_targets": protection.get("coverage_targets", []),
            "count": len(rows),
            "items": rows,
            "review_count": len(review_items),
            "review_items": review_items,
            "default_policy_note": (
                "A BUY fill does not automatically authorize a SELL stop. Classify the "
                "position intent and pass an exact SELL target before treating it as a gap."
                if protection["coverage_policy"] == "CURRENT_ACTIVE_SELL_BASELINE"
                else None
            ),
        }

    def verify_no_raw_failed_orders_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        orderbook_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        account_id = account_id or self.require_selected_account_id()
        ids = {str(item) for item in (orderbook_ids or []) if str(item)}
        _payload, items = self.filtered_open_order_items(avanza, account_id)
        rows = [
            open_order_mcp_dict(item)
            for item in items
            if (not ids or open_order_order_book_id(item) in ids)
            and str(item.get("status", "")).upper() in {"ERROR", "FAILED", "REJECTED", "FAULTY", "FELAKTIG"}
        ]
        return {
            "ok": not rows,
            "account_id": account_id,
            "orderbook_ids": sorted(ids),
            "failed_orders": rows,
        }

    def verify_protection_snapshot(
        self,
        avanza: Any,
        account_id: str,
        *,
        orderbook_ids: list[str] | None = None,
        full_holding: bool = True,
        exclude_eth: bool = True,
        coverage_target_percent: float | None = None,
        coverage_targets: list[dict[str, Any]] | None = None,
        exclude_orderbook_ids: list[str] | None = None,
        exclude_non_stop_eligible: bool = True,
    ) -> dict[str, Any]:
        account_id = account_id or self.require_selected_account_id()
        ids = {str(item) for item in (orderbook_ids or []) if str(item)}
        gaps_payload = self.protection_gaps_snapshot(
            avanza,
            account_id,
            exclude_orderbook_ids=list(exclude_orderbook_ids or []),
            exclude_eth=exclude_eth,
            coverage_target_percent=coverage_target_percent,
            coverage_targets=coverage_targets,
            exclude_non_stop_eligible=exclude_non_stop_eligible,
        )
        gaps = gaps_payload["gaps"]
        if ids:
            gaps = [item for item in gaps if str(item.get("orderbook_id") or "") in ids]
        if not full_holding:
            gaps = [item for item in gaps if float(item.get("active_sell_stop_volume") or 0.0) <= 0.0]
        return {
            "ok": not gaps,
            "account_id": account_id,
            "orderbook_ids": sorted(ids),
            "full_holding": full_holding,
            "exclude_eth": exclude_eth,
            "coverage_policy": gaps_payload["coverage_policy"],
            "coverage_target_percent": coverage_target_percent,
            "coverage_targets": gaps_payload.get("coverage_targets", []),
            "excluded_orderbook_ids": sorted({str(i) for i in (exclude_orderbook_ids or [])}),
            "exclude_non_stop_eligible": exclude_non_stop_eligible,
            "skipped_non_stop_eligible": gaps_payload.get("skipped_non_stop_eligible", []),
            "failed_buy_stops": gaps_payload.get("failed_buy_stops", []),
            "failed_sell_stops": gaps_payload.get("failed_sell_stops", []),
            "default_policy_note": gaps_payload.get("default_policy_note"),
            "gaps": gaps,
        }

    def quote_payload_for_order_book(self, order_book_id: str, refresh: bool = True) -> dict[str, Any] | None:
        if not order_book_id:
            return None
        cached = self.quote_payload_by_order_book.get(order_book_id)
        cached_at = self.quote_payload_checked_at.get(order_book_id)
        now = datetime.now()
        if (
            cached is not None
            and cached_at is not None
            and now - cached_at < timedelta(seconds=QUOTE_REFRESH_COALESCE_SECONDS)
        ):
            return cached
        if (
            not refresh
            and cached is not None
            and cached_at is not None
            and now - cached_at < timedelta(seconds=QUOTE_CACHE_SECONDS)
        ):
            return cached
        avanza = self.require_connection()
        try:
            payload = avanza.get_market_data(order_book_id)
        except Exception:
            return None
        if isinstance(payload, dict):
            self.quote_payload_by_order_book[order_book_id] = payload
            self.quote_payload_checked_at[order_book_id] = datetime.now()
            return payload
        if hasattr(payload, "model_dump"):
            try:
                dumped = payload.model_dump()
            except Exception:
                dumped = None
            if isinstance(dumped, dict):
                self.quote_payload_by_order_book[order_book_id] = dumped
                self.quote_payload_checked_at[order_book_id] = datetime.now()
                return dumped
        if hasattr(payload, "dict"):
            try:
                dumped = payload.dict()
            except Exception:
                dumped = None
            if isinstance(dumped, dict):
                self.quote_payload_by_order_book[order_book_id] = dumped
                self.quote_payload_checked_at[order_book_id] = datetime.now()
                return dumped
        return None

    def orderbook_quotes_snapshot(
        self,
        orderbook_ids: list[str],
        *,
        fields: list[str] | None = None,
        refresh: bool = True,
    ) -> dict[str, Any]:
        requested_ids = [str(item).strip() for item in orderbook_ids if str(item).strip()]
        ids = unique_strings(requested_ids)
        if not ids:
            raise ValueError("No valid orderbook IDs supplied.")
        if len(ids) > 100:
            raise ValueError("Limit orderbook_ids to <= 100 per request.")
        started = time.monotonic()
        rows: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        normalized_fields = [str(field).strip() for field in fields if str(field).strip()] if isinstance(fields, list) else []
        metadata_fields = {
            "name",
            "ticker",
            "market",
            "currency",
            "currency_source",
            "currency_verified",
            "currency_orderbook_id",
            "currency_conflicts",
            "country",
            "instrument_type",
            "display_symbol",
        }
        needs_metadata = not normalized_fields or bool(metadata_fields.intersection(normalized_fields))
        for orderbook_id in ids:
            payload = None
            err = ""
            try:
                payload = self.quote_payload_for_order_book(orderbook_id, refresh=refresh)
            except Exception as exc:
                err = str(exc)
            if payload is None and not err:
                err = "quote_unavailable"
            row = orderbook_quote_row(
                orderbook_id,
                payload,
                fallback_name=self.holding_labels_by_order_book.get(orderbook_id, ""),
                error=err,
            )
            if needs_metadata:
                metadata = self.orderbook_metadata_for_quote(
                    orderbook_id,
                    payload if isinstance(payload, dict) else None,
                    allow_remote_lookup=refresh,
                )
                row["name"] = row.get("name") or metadata.get("name")
                row["ticker"] = row.get("ticker") or metadata.get("ticker") or None
                row["market"] = row.get("market") or metadata.get("market")
                currency, currency_source, currency_verified = currency_metadata_evidence(metadata)
                row["currency"] = currency
                row["currency_source"] = currency_source
                row["currency_verified"] = currency_verified
                row["currency_orderbook_id"] = metadata.get("currency_orderbook_id")
                row["currency_conflicts"] = metadata.get("currency_conflicts", [])
                row["country"] = metadata.get("country") or metadata.get("country_code") or infer_country_from_metadata(metadata)
                row["instrument_type"] = metadata.get("instrument_type")
                row["display_symbol"] = metadata.get("display_symbol") or display_symbol(row.get("ticker"), row.get("name"))
                if not row.get("currency"):
                    row["metadata_warnings"] = ["Currency unresolved from quote/search/index/mover metadata."]
            rows.append(row)
            if err:
                errors.append({"orderbook_id": orderbook_id, "error": err})
        if normalized_fields:
            keep = {"orderbook_id", "error"}
            keep.update(normalized_fields)
            filtered_rows: list[dict[str, Any]] = []
            for row in rows:
                filtered_rows.append({key: row.get(key) for key in row.keys() if key in keep})
            rows = filtered_rows
        elapsed_ms = int((time.monotonic() - started) * 1000.0)
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "count": len(rows),
            "requested_count": len(requested_ids),
            "deduplicated_count": len(ids),
            "poll_interval_seconds": LIVE_REFRESH_SECONDS,
            "quotes": rows,
            "errors": errors,
            "error_count": len(errors),
            "rate_limit": {
                "recommended_max_ids_per_call": 50,
                "recommended_poll_interval_seconds": LIVE_REFRESH_SECONDS,
                "elapsed_ms": elapsed_ms,
            },
        }

    def _cache_orderbook_metadata(
        self,
        orderbook_id: str,
        updates: dict[str, Any] | None = None,
        *,
        remote_attempted: bool = False,
        remote_succeeded: bool = False,
    ) -> dict[str, Any]:
        current = self.orderbook_metadata_by_id.get(orderbook_id, {})
        merged = merged_orderbook_metadata(current, updates or {})
        if not merged.get("name"):
            cached_name = self.holding_labels_by_order_book.get(orderbook_id, "")
            if cached_name:
                merged["name"] = cached_name
        merged["orderbook_id"] = orderbook_id
        self.orderbook_metadata_by_id[orderbook_id] = merged
        if remote_attempted:
            self.orderbook_metadata_checked_at[orderbook_id] = datetime.now()
            self.orderbook_metadata_refresh_succeeded[orderbook_id] = bool(remote_succeeded)
        return merged

    def _search_metadata_for_orderbook(self, orderbook_id: str) -> dict[str, Any]:
        avanza = self.require_connection()
        match: dict[str, Any] | None = None
        stock_name = self.stock_name_for_order_book(orderbook_id)
        for query in unique_strings([stock_name, orderbook_id]):
            try:
                results = avanza.search_for_stock(query, 15)
            except Exception:
                continue
            hits = flattened_search_hits(results)
            rows = normalized_search_rows(hits, query=query)
            match = next(
                (row for row in rows if str(row.get("orderbook_id") or "") == orderbook_id),
                None,
            )
            if match is not None:
                break
        if not isinstance(match, dict):
            return {}
        return {
            "orderbook_id": orderbook_id,
            "name": str(match.get("name") or "").strip() or None,
            "ticker": normalize_symbol_candidate(str(match.get("ticker") or match.get("symbol") or "").strip()) or None,
            "market": str(match.get("market_place") or "").strip() or None,
            "currency": str(match.get("currency") or "").strip() or None,
            "currency_source": str(match.get("currency_source") or "").strip() or None,
            "currency_verified": match.get("currency_verified") is True,
            "currency_orderbook_id": str(match.get("currency_orderbook_id") or "").strip() or None,
            "_currency_evidence_token": match.get("_currency_evidence_token"),
            "_currency_evidence_payload_sha256": match.get("_currency_evidence_payload_sha256"),
            "country_code": str(match.get("country") or "").strip() or None,
            "country": str(match.get("country") or "").strip() or None,
            "instrument_type": str(match.get("instrument_type") or "STOCK").strip() or None,
            "display_symbol": str(match.get("display_symbol") or "").strip()
            or display_symbol(str(match.get("ticker") or match.get("symbol") or ""), str(match.get("name") or "")),
        }

    def orderbook_metadata_for_quote(
        self,
        orderbook_id: str,
        quote_payload: dict[str, Any] | None = None,
        allow_remote_lookup: bool = True,
    ) -> dict[str, Any]:
        now = datetime.now()
        cached = self.orderbook_metadata_by_id.get(orderbook_id, {})
        known = dict(KNOWN_ORDERBOOK_METADATA.get(orderbook_id, {}))
        if known.get("currency"):
            known["currency_source"] = "KNOWN_ORDERBOOK_METADATA"
            # Static convenience metadata is useful for display and modeled
            # estimates, but it is not a current broker readback. Keep it
            # explicitly review-only so it cannot authorize a live monetary
            # stop when remote guide/search enrichment is unavailable.
            known["currency_verified"] = False
        checked_at = self.orderbook_metadata_checked_at.get(orderbook_id)
        merged = merged_orderbook_metadata(
            known,
            {"orderbook_id": orderbook_id, "name": self.holding_labels_by_order_book.get(orderbook_id, "")},
        )
        merged = merged_orderbook_metadata(merged, cached)
        cached_unit, cached_source, cached_currency_was_verified = currency_metadata_evidence(merged)

        if isinstance(quote_payload, dict):
            explicit_quote_currency = market_quote_first_text(
                quote_payload,
                (("quote", "currency"), ("currency",)),
            )
            quote_payload_orderbook_id = market_quote_first_text(
                quote_payload,
                (("orderbookId",), ("id",), ("orderbook", "id"), ("orderbook", "orderbookId")),
            )
            merged = merged_orderbook_metadata(
                merged,
                {
                    "name": market_quote_first_text(quote_payload, (("name",), ("orderbook", "name"), ("instrument", "name"))),
                    "ticker": market_quote_first_text(quote_payload, (("ticker",), ("symbol",), ("orderbook", "symbol"))),
                    "market": market_quote_first_text(quote_payload, (("market",), ("marketPlace",), ("marketPlaceName",))),
                    "currency": explicit_quote_currency,
                    "currency_source": "MARKET_DATA_EXPLICIT_CURRENCY" if explicit_quote_currency else None,
                    "currency_verified": False if explicit_quote_currency else None,
                    "currency_orderbook_id": quote_payload_orderbook_id or None,
                    "country_code": market_quote_first_text(quote_payload, (("countryCode",), ("country",), ("flagCode",), ("orderbook", "countryCode"))),
                    "instrument_type": market_quote_first_text(quote_payload, (("instrumentType",), ("orderbook", "instrumentType"), ("instrument", "instrumentType"))),
                },
            )

        prior_refresh_succeeded = self.orderbook_metadata_refresh_succeeded.get(orderbook_id, False)
        refresh_ttl_seconds = (
            ORDERBOOK_METADATA_REFRESH_SECONDS
            if prior_refresh_succeeded
            else ORDERBOOK_METADATA_FAILURE_RETRY_SECONDS
        )
        stale = checked_at is None or (now - checked_at) > timedelta(seconds=refresh_ttl_seconds)
        remote_attempted = False
        remote_succeeded = False
        if allow_remote_lookup and stale:
            remote_attempted = True
            listing = instrument_listing_metadata(self.require_connection(), orderbook_id, quote_payload)
            required_core_fields = ("name", "ticker", "market", "country_code", "instrument_type", "currency")
            if currency_metadata_evidence(listing)[2] and all(listing.get(key) for key in required_core_fields):
                remote_metadata = listing
            else:
                remote_metadata = merged_orderbook_metadata(self._search_metadata_for_orderbook(orderbook_id), listing)
            currency_revalidated = currency_metadata_evidence(remote_metadata)[2]
            if any(item.get("type") == "BROKER_LISTING_CONFLICT" for item in cached.get("currency_conflicts", [])):
                # A search result alone cannot resolve conflicting listing evidence.
                currency_revalidated = (
                    currency_revalidated and currency_metadata_evidence(listing)[2]
                    and bool(listing.get("ticker") and listing.get("market"))
                )
            if currency_revalidated:
                # Replace expired evidence as a unit: an older guide or a
                # resolved mismatch cannot override the fresh broker response.
                self.orderbook_metadata_by_id.pop(orderbook_id, None)
                merged["currency_verified"] = False
                merged.pop("currency_conflicts", None)
            elif cached_currency_was_verified:
                self.orderbook_metadata_by_id.pop(orderbook_id, None)
                merged = demote_stale_currency_metadata(
                    merged, reason="CURRENT_GUIDE_AND_SEARCH_REVALIDATION_FAILED",
                )
            merged = merged_orderbook_metadata(merged, remote_metadata)
            remote_succeeded = currency_revalidated and all(remote_metadata.get(key) for key in required_core_fields)
        elif cached_source == "AVANZA_ORDERBOOK_EXPLICIT_CURRENCY" and isinstance(quote_payload, dict):
            # A new quote can disagree with a still-warm native listing.
            current = broker_listing(orderbook_id, quote_payload)
            if (
                current.identity == "CONFLICT"
                or (current.symbol and cached.get("ticker") and current.symbol != cached["ticker"])
                or (current.market and cached.get("market") and current.market != cached["market"])
                or (explicit_quote_currency and explicit_quote_currency.upper() != cached_unit)
            ):
                # Invalidate the stored proof too. A subsequent price-only
                # quote cannot undo the conflict or renew the success TTL.
                self.orderbook_metadata_refresh_succeeded[orderbook_id] = False
                merged = merged_orderbook_metadata(merged, {"currency_conflicts": [{"type": "BROKER_LISTING_CONFLICT"}]})

        # Only an actual remote-enrichment attempt starts a TTL.
        return self._cache_orderbook_metadata(
            orderbook_id,
            merged,
            remote_attempted=remote_attempted,
            remote_succeeded=remote_succeeded,
        )

    def stoploss_metadata_for_orderbook(self, order_book_id: str) -> dict[str, Any]:
        quote_payload = self.quote_payload_for_order_book(order_book_id, refresh=False)
        return self.orderbook_metadata_for_quote(order_book_id, quote_payload, allow_remote_lookup=True)

    def realtime_quotes_snapshot(self, account_id: str) -> list[dict[str, Any]]:
        avanza = self.require_connection()
        positions_data = self.latest_portfolio_data
        if not isinstance(positions_data, dict):
            positions_data = avanza.get_accounts_positions()
            if isinstance(positions_data, dict):
                self.latest_portfolio_data = positions_data
        if not isinstance(positions_data, dict):
            return []

        return self.realtime_quotes_from_items(
            item for section in ("withOrderbook", "withoutOrderbook")
            for item in positions_data.get(section, [])
            if isinstance(item, dict) and matches_account(item, account_id or None)
        )

    def realtime_quotes_from_items(self, items: Iterable[dict]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in items:
            order_book_id = position_order_book_id(item)
            if not order_book_id or order_book_id in seen:
                continue
            seen.add(order_book_id)
            quote_payload = self.quote_payload_for_order_book(order_book_id) or {}
            rows.append({
                "stock": str(nested_value(item, "instrument", "name")),
                "order_book_id": order_book_id,
                "last": market_quote_last(quote_payload),
                "change_percent": market_quote_change_percent(quote_payload),
                "realtime_status": self.realtime_status_for_position(item, quote_payload),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            })
        return rows

    def realtime_status_for_position(
        self,
        item: dict[str, Any],
        quote_payload: dict[str, Any] | None = None,
        allow_lookup: bool = True,
    ) -> str:
        direct_status = first_known_realtime_status(item, quote_payload or {})
        order_book_id = position_order_book_id(item)
        if not order_book_id:
            return direct_status

        if direct_status != "Unknown":
            self.realtime_status_by_order_book[order_book_id] = direct_status
            self.realtime_status_checked_at[order_book_id] = datetime.now()
            return direct_status

        checked_at = self.realtime_status_checked_at.get(order_book_id)
        cached_status = self.realtime_status_by_order_book.get(order_book_id)
        if cached_status and checked_at and datetime.now() - checked_at < timedelta(seconds=REALTIME_STATUS_REFRESH_SECONDS):
            return cached_status

        if not allow_lookup:
            return cached_status or "Unknown"

        try:
            status = lookup_realtime_status(self.require_connection(), item)
        except Exception:
            status = "Unknown"
        self.realtime_status_by_order_book[order_book_id] = status
        self.realtime_status_checked_at[order_book_id] = datetime.now()
        return status

    def prefetch_quote_and_status_by_order_book(
        self,
        data: dict[str, Any],
        account_id: str | None,
        allow_status_lookup: bool = False,
    ) -> tuple[dict[str, dict[str, Any] | None], dict[str, str]]:
        quote_payloads: dict[str, dict[str, Any] | None] = {}
        realtime_statuses: dict[str, str] = {}
        seen: set[str] = set()
        for section in ("withOrderbook", "withoutOrderbook"):
            for item in data.get(section, []):
                if not isinstance(item, dict) or not matches_account(item, account_id):
                    continue
                order_book_id = position_order_book_id(item)
                if not order_book_id or order_book_id in seen:
                    continue
                seen.add(order_book_id)
                quote_payload = self.quote_payload_for_order_book(order_book_id, refresh=True)
                quote_payloads[order_book_id] = quote_payload
                realtime_statuses[order_book_id] = self.realtime_status_for_position(
                    item,
                    quote_payload,
                    allow_lookup=allow_status_lookup,
                )
        return quote_payloads, realtime_statuses
