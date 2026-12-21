"""Payload normalization: search hits, transactions, orders, stop-losses, movers."""

from bisect import bisect_left
from datetime import date, datetime, timezone
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

from avanza.constants import TransactionsDetailsType

from avanza_mcp import avanza_ext, utils
from avanza_mcp.market_data import (
    broker_listing,
    broker_listings_conflict,
    broker_payload_json_error,
    broker_payload_orderbook_ids,
    broker_verified_currency_metadata,
    currency_metadata_evidence,
    display_symbol,
    infer_currency_from_metadata,
    iso_from_any_timestamp,
    market_quote_first_text,
    metadata_from_market_guide_payload,
    merged_orderbook_metadata,
    normalize_symbol_candidate,
    orderbook_quote_row,
    payload_to_json_safe,
    trailing_parenthesized_symbol,
)
from avanza_mcp.native_identity import native_account_id, native_book_id, native_id
from avanza_mcp.rendering import (
    amount,
    enum_value,
    formatted_typed_value,
    normalize_order_side,
    open_order_account_id,
    open_order_items,
    open_order_order_book_id,
    open_order_row,
    open_order_side_value,
    open_order_stock_name,
    position_state_row,
    quantity_text,
    render_message,
    render_table,
    side_badge,
    stop_loss_monetary_currency,
    stop_loss_row,
)
from avanza_mcp.utils import nested_value, value_number

_INVALID_SEARCH_PAYLOAD_KEY = "_avanza_mcp_invalid_search_payload"


def _invalid_payload_currency_metadata(
    payload: Any,
    source: str,
    *,
    error: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    error = error or broker_payload_json_error(payload)
    if error is None:
        return None
    return {
        "currency": None,
        "currency_source": source,
        "currency_verified": False,
        "currency_orderbook_id": None,
        "currency_conflicts": [{
            "type": "CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
            **error,
            "source": source,
        }],
    }


def _invalid_payload_record(
    payload: Any,
    source: str,
    *,
    error: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    failure = _invalid_payload_currency_metadata(payload, source, error=error)
    if failure is None:
        return None
    return {
        "name": None,
        "ticker": None,
        "symbol": None,
        "display_symbol": None,
        "orderbook_id": "",
        **failure,
    }


def read_broker_orderbook(avanza: Any, orderbook_id: str) -> dict[str, Any]:
    """Fetch native listing details without attaching the requested ID to the reply."""
    get_book = getattr(avanza, "get_order_book", None)
    if get_book is None:
        return {}
    try:
        payload = payload_to_json_safe(get_book(orderbook_id))
    except (OSError, RuntimeError, ValueError):
        return {}
    return payload if type(payload) is dict else {}


def read_market_guide(avanza: Any, orderbook_id: str) -> Any:
    try:
        return avanza_ext.avanza_private_get(avanza, f"/_api/market-guide/stock/{orderbook_id}", options={})
    except (OSError, RuntimeError, ValueError):
        return None


def instrument_listing_metadata(avanza: Any, orderbook_id: str, quote_payload: Any) -> dict[str, Any]:
    """Prefer verified guide units; a missing guide may be filled by the exact native book."""
    guide_payload = read_market_guide(avanza, orderbook_id)
    failure = _invalid_payload_currency_metadata(guide_payload, "MARKET_GUIDE_EXPLICIT_CURRENCY")
    if failure:
        return failure
    guide = metadata_from_market_guide_payload(orderbook_id, guide_payload) if guide_payload else {}
    guide_listing = broker_listing(orderbook_id, guide_payload)
    quote_listing = broker_listing(orderbook_id, quote_payload)
    data = {} if currency_metadata_evidence(guide)[2] else read_broker_orderbook(avanza, orderbook_id)
    book = broker_listing(orderbook_id, data, require_root=True)
    if broker_listings_conflict(book, guide_listing, quote_listing):
        return merged_orderbook_metadata(guide, {"currency_conflicts": [{"type": "BROKER_LISTING_CONFLICT"}]})
    if book.identity != "EXACT":
        return guide

    unit = data.get("currency")
    currency = broker_verified_currency_metadata(
        currency=unit,
        source="AVANZA_ORDERBOOK_EXPLICIT_CURRENCY",
        orderbook_id=orderbook_id,
        raw_payload=data,
        observed_orderbook_ids=book.ids,
        currency_path=(),
    )
    if currency["currency_verified"]:
        quote = quote_payload or {}
        units = (nested_value(quote, "quote", "currency"), quote.get("currency"), guide.get("currency"))
        if any(code and str(code).strip().upper() != currency["currency"] for code in units):
            currency["currency_conflicts"] = [{"type": "CURRENCY_CROSS_BRANCH_CONFLICT"}]
        elif not guide_listing.ids:
            # Do not backfill an unbound guide's ID. Use the book on its own.
            guide = {}
    metadata = {
        "orderbook_id": orderbook_id,
        "ticker": book.symbol,
        "market": book.market,
        "name": data.get("name"),
        "country_code": data.get("countryCode"),
        "instrument_type": data.get("instrumentType"),
        **currency,
    }
    return merged_orderbook_metadata(guide, metadata)


def stoploss_instrument_metadata(
    avanza: Any,
    order_book_id: str,
    base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    order_book_id = str(order_book_id or "").strip()
    metadata = merged_orderbook_metadata(base or {}, {"orderbook_id": order_book_id})
    if not order_book_id:
        return metadata

    try:
        market_payload = avanza.get_market_data(order_book_id)
    except Exception:
        market_payload = {}
    market_failure = _invalid_payload_currency_metadata(
        market_payload,
        "MARKET_DATA_EXPLICIT_CURRENCY",
    )
    if market_failure is not None:
        metadata = merged_orderbook_metadata(metadata, market_failure)
    elif type(market_payload) is dict:
        explicit_market_currency = market_quote_first_text(
            market_payload,
            (("quote", "currency"), ("currency",)),
        )
        market_payload_orderbook_ids = broker_payload_orderbook_ids(market_payload)
        quote = orderbook_quote_row(
            order_book_id,
            market_payload,
            fallback_name=str(metadata.get("name") or ""),
            fallback_ticker=str(metadata.get("ticker") or ""),
            fallback_market=str(metadata.get("market") or ""),
            fallback_currency=str(metadata.get("currency") or ""),
        )
        quote_currency_metadata = broker_verified_currency_metadata(
            currency=explicit_market_currency,
            source="MARKET_DATA_EXPLICIT_CURRENCY",
            orderbook_id=order_book_id,
            raw_payload=market_payload,
            observed_orderbook_ids=market_payload_orderbook_ids,
            currency_path=("quote",) if nested_value(market_payload, "quote", "currency") else (),
        )
        metadata = merged_orderbook_metadata(
            metadata,
            {
                "name": quote.get("name"),
                "ticker": quote.get("ticker"),
                "market": quote.get("market"),
                **quote_currency_metadata,
                "country_code": market_quote_first_text(
                    market_payload,
                    (("countryCode",), ("country",), ("flagCode",), ("orderbook", "countryCode")),
                ),
                "instrument_type": market_quote_first_text(
                    market_payload,
                    (("instrumentType",), ("orderbook", "instrumentType"), ("instrument", "instrumentType")),
                ),
            },
        )

    listing = instrument_listing_metadata(avanza, order_book_id, market_payload)
    required_core_fields = ("name", "ticker", "market", "country_code", "instrument_type", "currency")
    if not currency_metadata_evidence(listing)[2] or not all(listing.get(key) for key in required_core_fields):
        try:
            hits = flattened_search_hits(avanza.search_for_stock(order_book_id, 15))
            rows = normalized_search_rows(hits, query=order_book_id)
            invalid_search = next(
                (
                    row
                    for row in rows
                    if any(
                        type(conflict) is dict
                        and conflict.get("type") == "CURRENCY_EVIDENCE_NON_JSON_PAYLOAD"
                        for conflict in (row.get("currency_conflicts") or [])
                    )
                ),
                None,
            )
            if type(invalid_search) is dict:
                metadata = merged_orderbook_metadata(metadata, invalid_search)
            match = next((row for row in rows if str(row.get("orderbook_id") or "") == order_book_id), None)
            if isinstance(match, dict):
                metadata = merged_orderbook_metadata(
                    metadata,
                    {
                        "name": match.get("name"),
                        "ticker": match.get("ticker"),
                        "display_symbol": match.get("display_symbol"),
                        "market": match.get("market_place"),
                        "currency": match.get("currency"),
                        "currency_source": match.get("currency_source"),
                        "currency_verified": match.get("currency_verified"),
                        "currency_orderbook_id": match.get("currency_orderbook_id"),
                        "_currency_evidence_token": match.get("_currency_evidence_token"),
                        "_currency_evidence_payload_sha256": match.get("_currency_evidence_payload_sha256"),
                        "country_code": match.get("country"),
                        "instrument_type": match.get("instrument_type"),
                    },
                )
        except Exception:
            pass
    return merged_orderbook_metadata(metadata, listing)


def to_plain_dict(value: Any) -> dict[str, Any]:
    if type(value) is dict:
        return value
    return {}


def normalize_search_results_payload(results: Any) -> Any:
    if type(results) is list:
        normalized: list[Any] = []
        for item in results:
            if type(item) is dict:
                normalized.append(item)
                continue
            as_dict = to_plain_dict(item)
            if as_dict:
                normalized.append(as_dict)
        return normalized
    if type(results) is dict:
        return results
    as_dict = to_plain_dict(results)
    if as_dict:
        return as_dict
    return []


def flattened_search_hits(results: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    payload_error = broker_payload_json_error(results)
    if payload_error is None and type(results) not in {dict, list}:
        payload_error = {
            "reason": "INVALID_ROOT_TYPE",
            "expected": "object_or_array",
        }
    if payload_error is not None:
        failure = _invalid_payload_record(
            results,
            "AVANZA_SEARCH_EXPLICIT_CURRENCY",
            error=payload_error,
        )
        return [{_INVALID_SEARCH_PAYLOAD_KEY: failure}]
    normalized = normalize_search_results_payload(results)

    if type(normalized) is list:
        source = normalized
    elif type(normalized) is dict:
        if "hits" in normalized:
            source = normalized.get("hits") or []
        elif "topHits" in normalized:
            source = normalized.get("topHits") or []
        elif "results" in normalized:
            source = normalized.get("results") or []
        elif any(type(value) is list for value in normalized.values()):
            source = []
            for group_name, group_items in normalized.items():
                if type(group_items) is not list:
                    continue
                for raw_item in group_items:
                    item = to_plain_dict(raw_item)
                    if not item:
                        continue
                    if group_name and not item.get("instrumentType"):
                        item["instrumentType"] = str(group_name).rstrip("s").upper()
                    source.append(item)
        else:
            source = [normalized]
    else:
        return []

    for raw_group in source:
        hit_group = to_plain_dict(raw_group)
        if not hit_group:
            continue
        group_type = hit_group.get("instrumentType", "")
        top_hits = hit_group.get("topHits") or []
        if isinstance(top_hits, list) and top_hits:
            for raw_hit in top_hits:
                hit = to_plain_dict(raw_hit)
                if not hit:
                    continue
                row = dict(hit)
                if group_type:
                    row.setdefault("instrumentType", group_type)
                rows.append(row)
            continue

        if {"title", "urlSlugName", "marketPlaceName"} & set(hit_group.keys()):
            row = dict(hit_group)
            row.setdefault("name", row.get("title") or row.get("name") or "")
            if not row.get("tickerSymbol"):
                slug = str(row.get("urlSlugName", ""))
                if slug:
                    row["tickerSymbol"] = slug.split("-")[-1].upper()
            price = row.get("price")
            if type(price) is dict:
                row.setdefault("lastPrice", price.get("last"))
                row.setdefault("buy", price.get("buy"))
                row.setdefault("sell", price.get("sell"))
            rows.append(row)
            continue

        row = dict(hit_group)
        if group_type:
            row.setdefault("instrumentType", group_type)
        rows.append(row)
    return rows


def search_hit_order_book_id(hit: dict[str, Any]) -> str:
    identities = broker_payload_orderbook_ids(hit)
    return identities[0] if identities else ""


def search_hit_name(hit: dict[str, Any]) -> str:
    return str(hit.get("name") or hit.get("title") or hit.get("shortName") or hit.get("description") or "").strip()


def search_hit_ticker(hit: dict[str, Any]) -> str:
    name = search_hit_name(hit)
    paren_symbol = trailing_parenthesized_symbol(name)
    if paren_symbol:
        return paren_symbol
    for key in ("tickerSymbol", "symbol"):
        ticker = normalize_symbol_candidate(str(hit.get(key) or "").strip())
        if ticker:
            return ticker
    slug = str(hit.get("urlSlugName") or hit.get("slug") or "").strip()
    if slug:
        tail = normalize_symbol_candidate(slug.split("-")[-1])
        if tail:
            return tail
    return ""


def search_hit_country(hit: dict[str, Any]) -> str:
    return str(hit.get("country") or hit.get("countryCode") or hit.get("flagCode") or "").strip().upper()


def search_hit_tradeable_flags(hit: dict[str, Any]) -> tuple[bool | None, bool | None, bool | None]:
    tradeable = hit.get("tradeable")
    if tradeable is None:
        tradeable = hit.get("tradable")
    buyable = hit.get("buyable")
    sellable = hit.get("sellable")
    return (
        bool(tradeable) if isinstance(tradeable, bool) else None,
        bool(buyable) if isinstance(buyable, bool) else None,
        bool(sellable) if isinstance(sellable, bool) else None,
    )


def search_hit_price(hit: dict[str, Any], key: str) -> float | None:
    direct = utils.scalar_number(hit.get(key))
    if direct is not None:
        return direct
    price = hit.get("price")
    if isinstance(price, dict):
        return utils.scalar_number(price.get(key))
    return None


def normalized_search_rows(hits: list[dict[str, Any]], query: str = "") -> list[dict[str, Any]]:
    invalid_record = _invalid_payload_record(hits, "AVANZA_SEARCH_EXPLICIT_CURRENCY")
    if invalid_record is not None:
        return [invalid_record]
    if (
        len(hits) == 1
        and type(hits[0]) is dict
        and type(hits[0].get(_INVALID_SEARCH_PAYLOAD_KEY)) is dict
    ):
        return [dict(hits[0][_INVALID_SEARCH_PAYLOAD_KEY])]
    query_upper = str(query or "").strip().upper()
    rows: list[dict[str, Any]] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        order_book_id = search_hit_order_book_id(hit)
        observed_orderbook_ids = broker_payload_orderbook_ids(hit)
        name = search_hit_name(hit)
        ticker = search_hit_ticker(hit)
        market_place = str(hit.get("marketPlaceName") or hit.get("market_place") or "").strip()
        country = search_hit_country(hit)
        explicit_currency = str(hit.get("currency") or "").strip().upper()
        currency = explicit_currency or (infer_currency_from_metadata({"country": country, "market": market_place}) or "")
        instrument_type = str(hit.get("instrumentType") or hit.get("subType") or "").strip().upper()
        tradeable, buyable, sellable = search_hit_tradeable_flags(hit)
        last_price = search_hit_price(hit, "lastPrice") or search_hit_price(hit, "last")
        bid = search_hit_price(hit, "buy")
        ask = search_hit_price(hit, "sell")
        if last_price is not None and bid is not None and ask is not None:
            reference = (bid + ask) / 2.0
            if reference > 0:
                ratio = last_price / reference
                if 90.0 <= ratio <= 110.0:
                    last_price = last_price / 100.0
        spread_absolute = (ask - bid) if ask is not None and bid is not None else None
        spread_percent = ((spread_absolute / bid) * 100.0) if spread_absolute is not None and bid not in (None, 0) else None
        ticker_or_none = ticker or None
        rows.append(
            {
                "name": name or order_book_id,
                "ticker": ticker_or_none,
                "symbol": ticker_or_none,
                "display_symbol": display_symbol(ticker_or_none, name),
                "orderbook_id": order_book_id,
                "market_place": market_place or None,
                "country": country or None,
                "currency": currency or None,
                "currency_source": "AVANZA_SEARCH_EXPLICIT_CURRENCY" if explicit_currency else "MARKET_COUNTRY_INFERENCE" if currency else "UNRESOLVED",
                "currency_verified": bool(explicit_currency),
                "currency_orderbook_id": order_book_id if explicit_currency else None,
                **(
                    broker_verified_currency_metadata(
                        currency=explicit_currency,
                        source="AVANZA_SEARCH_EXPLICIT_CURRENCY",
                        orderbook_id=order_book_id,
                        raw_payload=hit,
                        observed_orderbook_ids=observed_orderbook_ids,
                        currency_path=(),
                    )
                    if explicit_currency
                    else {}
                ),
                "instrument_type": instrument_type or None,
                "tradeable": tradeable,
                "buyable": buyable,
                "sellable": sellable,
                "last_price": last_price,
                "bid": bid,
                "ask": ask,
                "spread_absolute": spread_absolute,
                "spread_percent": spread_percent,
                "isin": str(hit.get("isin") or ""),
                "_source": hit,
            }
        )

    def sort_key(row: dict[str, Any]) -> tuple[int, int, int, str, str]:
        ticker = str(row.get("ticker") or "").upper()
        name = str(row.get("name") or "").upper()
        exact = 0
        starts = 1
        contains = 2
        if query_upper:
            if ticker == query_upper or name == query_upper:
                exact = 0
                starts = 0
                contains = 0
            elif ticker.startswith(query_upper) or name.startswith(query_upper):
                exact = 1
                starts = 0
                contains = 0
            elif query_upper in ticker or query_upper in name:
                exact = 2
                starts = 1
                contains = 0
            else:
                exact = 3
                starts = 1
                contains = 1
        tradeable = row.get("tradeable")
        tradeable_rank = 0 if tradeable is True else 1 if tradeable is None else 2
        return (exact, starts, contains, f"{tradeable_rank}", f"{name}|{ticker}")

    rows.sort(key=sort_key)
    return rows


def search_rows_with_market_data(
    avanza: Any,
    rows: list[dict[str, Any]],
    include_market_data: bool = True,
) -> list[dict[str, Any]]:
    if not include_market_data:
        return rows
    for row in rows:
        if row.get("last_price") is not None and row.get("bid") is not None and row.get("ask") is not None:
            continue
        order_book_id = str(row.get("orderbook_id") or "")
        if not order_book_id:
            continue
        try:
            market_data = payload_to_json_safe(avanza.get_market_data(order_book_id))
        except Exception:
            continue
        if not isinstance(market_data, dict):
            continue
        quote = market_data.get("quote")
        if not isinstance(quote, dict):
            quote = market_data
        if row.get("last_price") is None:
            row["last_price"] = utils.scalar_number(quote.get("last"))
        if row.get("bid") is None:
            row["bid"] = utils.scalar_number(quote.get("buy"))
        if row.get("ask") is None:
            row["ask"] = utils.scalar_number(quote.get("sell"))
        bid = row.get("bid")
        ask = row.get("ask")
        last_price = utils.scalar_number(row.get("last_price"))
        if last_price is not None and bid is not None and ask is not None:
            reference = (bid + ask) / 2.0
            if reference > 0:
                ratio = last_price / reference
                # Some Avanza search payloads return last in minor units (100x).
                if 90.0 <= ratio <= 110.0:
                    row["last_price"] = last_price / 100.0
        if ask is not None and bid is not None:
            row["spread_absolute"] = ask - bid
            row["spread_percent"] = ((ask - bid) / bid * 100.0) if bid not in (None, 0) else None
    return rows


def search_hit_label(hit: dict[str, Any]) -> str:
    name = str(hit.get("name") or hit.get("shortName") or "").strip()
    ticker = str(hit.get("tickerSymbol") or hit.get("symbol") or "").strip()
    instrument_type = str(hit.get("instrumentType") or "").strip()
    currency = str(hit.get("currency") or "").strip()
    order_book_id = search_hit_order_book_id(hit)

    parts = [name or order_book_id]
    meta = [value for value in (ticker, instrument_type, currency) if value]
    if meta:
        parts.append(f"({' / '.join(meta)})")
    return " ".join(parts)


def render_search_results(results: Any) -> None:
    hits = flattened_search_hits(results)
    if not hits:
        render_message("Search Results", ["No matching stocks found."])
        return

    rows = []
    for hit in hits:
        rows.append(
            (
                hit.get("name", ""),
                hit.get("tickerSymbol", ""),
                hit.get("instrumentType", ""),
                hit.get("isin", ""),
                hit.get("currency", ""),
            )
        )

    render_table(
        "Search Results",
        ["Name", "Ticker", "Type", "ISIN", "Currency"],
        rows,
    )


def render_stoplosses(stoplosses: Any) -> None:
    if not isinstance(stoplosses, list):
        render_message("Stop-Loss Orders", ["Unexpected response shape from Avanza."])
        return

    rows = [stop_loss_row(item) for item in stoplosses if isinstance(item, dict)]
    if not rows:
        render_message("Stop-Loss Orders", ["No open stop-loss orders found."])
        return

    render_table(
        "Stop-Loss Orders",
        [
            "Status",
            "Account",
            "Stock",
            "Trigger",
            "Order",
            "Valid Until",
        ],
        rows,
    )


def render_orders(orders: Any) -> None:
    items = open_order_items(orders)
    rows = [open_order_row(item) for item in items if isinstance(item, dict)]
    if not rows:
        render_message("Open Orders", ["No open orders found."])
        return
    render_table(
        "Open Orders",
        ["Kind", "Status", "Stock", "Side", "Volume", "Price", "Valid Until"],
        rows,
    )


def parse_transaction_types(values: Any) -> list[TransactionsDetailsType]:
    if values in (None, "", []):
        return [TransactionsDetailsType.BUY, TransactionsDetailsType.SELL]

    raw_values: list[Any]
    if isinstance(values, str):
        raw_values = [chunk.strip() for chunk in values.split(",") if chunk.strip()]
    elif isinstance(values, (list, tuple, set)):
        raw_values = [value for value in values if str(value).strip()]
    else:
        raise ValueError("transaction types must be a comma-separated string or a list.")

    if not raw_values:
        return [TransactionsDetailsType.BUY, TransactionsDetailsType.SELL]

    parsed: list[TransactionsDetailsType] = []
    for value in raw_values:
        if isinstance(value, TransactionsDetailsType):
            parsed.append(value)
        else:
            parsed.append(enum_value(TransactionsDetailsType, str(value).strip()))
    return parsed


def transactions_items(payload: Any) -> tuple[list[dict[str, Any]], str | None]:
    if hasattr(payload, "model_dump"):
        try:
            payload = payload.model_dump()
        except Exception:
            pass
    if isinstance(payload, dict):
        raw_items = payload.get("transactions") or payload.get("items") or []
        first_date = str(payload.get("firstTransactionDate") or "") or None
    elif isinstance(payload, list):
        raw_items = payload
        first_date = None
    else:
        raw_items = []
        first_date = None
    return [item for item in raw_items if isinstance(item, dict)], first_date


def transaction_account_id(item: dict[str, Any]) -> str:
    try:
        return native_account_id(item, item.get("accountNumber"))
    except ValueError:
        return ""


def transaction_account_name(item: dict[str, Any]) -> str:
    account = item.get("account")
    if isinstance(account, dict):
        return str(account.get("name") or account.get("accountName") or "")
    if isinstance(account, str):
        return account
    return str(item.get("accountName") or item.get("account_name") or "")


def transaction_matches_filters(
    item: dict[str, Any],
    account_id: str | None,
    executed_only: bool,
    account_name: str | None = None,
) -> bool:
    side = str(item.get("type") or "").upper()
    if account_id and transaction_account_id(item) != account_id:
        # Legacy cash/activity display can carry only an account name. This
        # exception is never execution evidence and cannot override native IDs.
        if (executed_only or side in {"BUY", "SELL"} or not account_name
                or any(item.get(k) is not None for k in ("accountId", "account_id", "accountNumber"))
                or any(nested_value(item, "account", k) not in ("", None)
                       for k in ("id", "accountId", "account_id"))
                or compact_filter_text(transaction_account_name(item)) != compact_filter_text(account_name)):
            return False
    if not executed_only:
        return True
    states = _transaction_states(item)
    return (side in {"BUY", "SELL"} and all(item.get(k) in ("", None, side) for k in ("side", "transactionType"))
            and not any(key in item and item[key] is not False for key in ("cancelled", "canceled"))
            and item.get("cancelDate") in (None, "") and len(states) <= 1 and states <= _BOOKED_TRANSACTION_STATES)


def transaction_history_row(item: dict[str, Any]) -> tuple[Any, ...]:
    orderbook = item.get("orderbook") if isinstance(item.get("orderbook"), dict) else {}
    side = str(item.get("type", "")).upper()
    side_cell = side_badge(side.lower()) if side in {"BUY", "SELL"} else side
    return (
        str(item.get("tradeDate") or item.get("date") or ""),
        str(nested_value(item, "account", "name") or ""),
        str(item.get("instrumentName") or orderbook.get("name") or item.get("description") or ""),
        side_cell,
        amount(item, "volume"),
        amount(item, "priceInTransactionCurrency") or amount(item, "priceInTradedCurrency"),
        amount(item, "amount"),
        amount(item, "commission"),
        amount(item, "result"),
    )


def transaction_order_history_row(item: dict[str, Any]) -> tuple[Any, ...]:
    orderbook = item.get("orderbook") if isinstance(item.get("orderbook"), dict) else {}
    account = item.get("account") if isinstance(item.get("account"), dict) else {}
    return (
        str(item.get("tradeDate", "")),
        side_badge(str(item.get("type", "")).lower()),
        str(item.get("instrumentName", "") or orderbook.get("name", "")),
        quantity_text(nested_value(item, "volume", "value")),
        amount(item, "priceInTransactionCurrency"),
        amount(item, "amount"),
        amount(item, "result"),
        str(account.get("name", "")),
    )


def transaction_activity_row(item: dict[str, Any]) -> tuple[Any, ...]:
    account = item.get("account") if isinstance(item.get("account"), dict) else {}
    return (
        str(item.get("tradeDate", "")),
        str(account.get("name", "")),
        str(item.get("type", "")),
        str(item.get("instrumentName", "") or item.get("description", "")),
        quantity_text(nested_value(item, "volume", "value")),
        amount(item, "priceInTransactionCurrency"),
        amount(item, "amount"),
        amount(item, "result"),
        str(item.get("isin", "")),
    )


def transaction_history_dict_row(item: dict[str, Any]) -> dict[str, Any]:
    orderbook = item.get("orderbook") if isinstance(item.get("orderbook"), dict) else {}
    result = amount(item, "result")
    return {
        "Trade Date": str(item.get("tradeDate") or item.get("date") or ""),
        "Account": transaction_account_name(item),
        "Stock": str(item.get("instrumentName") or orderbook.get("name") or item.get("description") or ""),
        "Type": str(item.get("type", "")).upper(),
        "Volume": amount(item, "volume"),
        "Price": amount(item, "priceInTransactionCurrency") or amount(item, "priceInTradedCurrency"),
        "Amount": amount(item, "amount"),
        "Commission": amount(item, "commission"),
        "Result": result,
        "P/L SEK": result,
        "ISIN": str(item.get("isin") or orderbook.get("isin") or ""),
        "Description": str(item.get("description") or ""),
        "Order Book ID": transaction_order_book_id(item),
        "orderbook_id": transaction_order_book_id(item),
    }


def compact_filter_text(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def name_matches_filter(value: Any, expected: Any) -> bool:
    expected_text = compact_filter_text(expected)
    if not expected_text:
        return True
    return expected_text in compact_filter_text(value)


def status_matches_filter(value: Any, expected: Any) -> bool:
    expected_text = str(expected or "").strip().upper()
    if not expected_text:
        return True
    return str(value or "").strip().upper() == expected_text


def side_matches_filter(value: Any, expected: Any) -> bool:
    expected_side = normalize_order_side(expected)
    if not expected_side:
        return True
    return normalize_order_side(value) == expected_side


def stop_loss_account_id(item: dict[str, Any]) -> str:
    return str(nested_value(item, "account", "id") or item.get("accountId") or item.get("account_id") or "")


def stop_loss_account_name(item: dict[str, Any]) -> str:
    return str(nested_value(item, "account", "name") or item.get("accountName") or "")


def stop_loss_order_book_id(item: dict[str, Any]) -> str:
    return str(nested_value(item, "orderbook", "id") or item.get("orderBookId") or item.get("order_book_id") or "")


def stop_loss_stock_name(item: dict[str, Any]) -> str:
    return str(nested_value(item, "orderbook", "name") or item.get("instrumentName") or item.get("name") or "")


def stop_loss_side(item: dict[str, Any]) -> str:
    return normalize_order_side(nested_value(item, "order", "type") or item.get("side") or item.get("orderType"))


def stop_loss_volume(item: dict[str, Any]) -> float:
    value = nested_value(item, "order", "volume") or item.get("volume")
    parsed = utils.scalar_number(value)
    return float(parsed or 0.0)


def position_volume(item: dict[str, Any]) -> float:
    parsed = value_number(item, "volume")
    return float(parsed or 0.0)


def stop_loss_trigger_percent(item: dict[str, Any]) -> float | None:
    value_type = str(nested_value(item, "trigger", "valueType") or "").strip().lower()
    if value_type not in {"percentage", "percent", "%"}:
        return None
    return utils.scalar_number(nested_value(item, "trigger", "value"))


def transaction_order_book_id(item: dict[str, Any]) -> str:
    try:
        return native_book_id(item, required=False)
    except ValueError:
        return ""


def transaction_stock_name(item: dict[str, Any]) -> str:
    orderbook = item.get("orderbook") if isinstance(item.get("orderbook"), dict) else {}
    return str(item.get("instrumentName") or orderbook.get("name") or item.get("description") or "")


def transaction_trade_date(item: dict[str, Any]) -> str:
    return str(item.get("tradeDate") or item.get("date") or item.get("transactionDate")
               or item.get("transactionTime") or item.get("time") or "")


def transaction_trade_day(item: dict[str, Any]) -> date | None:
    """Return the broker transaction's calendar day without shifting ISO dates."""

    value = item.get("tradeDate") or item.get("date") or item.get("transactionDate") or item.get("transactionTime") or item.get("time")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        normalized = iso_from_any_timestamp(value)
        if not normalized:
            return None
        try:
            return date.fromisoformat(normalized[:10])
        except ValueError:
            return None


def transaction_in_date_range(
    item: dict[str, Any],
    transactions_from: date | None,
    transactions_to: date | None,
) -> bool:
    """Fail closed on missing, invalid, or out-of-range broker transaction dates."""

    if transactions_from is None and transactions_to is None:
        return True
    trade_day = transaction_trade_day(item)
    if trade_day is None:
        return False
    if transactions_from is not None and trade_day < transactions_from:
        return False
    if transactions_to is not None and trade_day > transactions_to:
        return False
    return True


def transaction_side(item: dict[str, Any]) -> str:
    return normalize_order_side(item.get("type"))


def transaction_volume(item: dict[str, Any]) -> float:
    parsed = value_number(item, "volume")
    return float(parsed or 0.0)


def transaction_price(item: dict[str, Any]) -> float | None:
    return value_number(item, "priceInTransactionCurrency") or value_number(item, "priceInTradedCurrency")


def transaction_amount(item: dict[str, Any]) -> float | None:
    return value_number(item, "amount")


def instrument_is_eth_like(name: Any, orderbook_id: Any = "") -> bool:
    if str(orderbook_id or "").strip() == "791709":
        return True
    text = compact_filter_text(f"{name} {orderbook_id}")
    return any(token in text for token in ("ethereum", "ether", "ethusd", "etheur", "eth xbt"))


def position_mcp_dict(item: dict[str, Any], realtime_status_value: str = "") -> dict[str, Any]:
    row = list(position_state_row(item, realtime_status_value or None))
    if realtime_status_value:
        row[-1] = realtime_status_value
    account = item.get("account") if isinstance(item.get("account"), dict) else {}
    return {
        "Stock": row[0],
        "Order Book ID": row[1],
        "Volume": row[2],
        "Value": row[3],
        "Avg Price": row[4],
        "Day %": row[5],
        "Day SEK": row[6],
        "Profit %": row[7],
        "Profit": row[8],
        "Real-time": row[9],
        "account_id": str(account.get("id") or ""),
        "account_name": str(account.get("name") or ""),
        "orderbook_id": row[1],
        "stock": row[0],
        "volume": position_volume(item),
    }


def stop_loss_mcp_dict(item: dict[str, Any]) -> dict[str, Any]:
    trigger = item.get("trigger") if isinstance(item.get("trigger"), dict) else {}
    order = item.get("order") if isinstance(item.get("order"), dict) else {}
    account_id = stop_loss_account_id(item)
    account_name = stop_loss_account_name(item)
    stock = stop_loss_stock_name(item)
    orderbook_id = stop_loss_order_book_id(item)
    side = stop_loss_side(item)
    trigger_type = str(trigger.get("type", "") or "")
    trigger_value = trigger.get("value", "")
    trigger_value_type = str(trigger.get("valueType", "") or "")
    order_price = order.get("price", "")
    order_price_type = str(order.get("priceType", "") or "")
    valid_until = str(trigger.get("validUntil", "") or "")
    currency = stop_loss_monetary_currency(item)
    return {
        "Stop Loss ID": str(item.get("id", "") or ""),
        "Status": str(item.get("status", "") or ""),
        "Account": account_name,
        "Account ID": account_id,
        "Stock": stock,
        "Order Book ID": orderbook_id,
        "Trigger": f"{trigger_type} {formatted_typed_value(trigger_value, trigger_value_type, currency or 'UNKNOWN')}".strip(),
        "Order": f"{str(order.get('type', '') or '')} {order.get('volume', '')} @ {formatted_typed_value(order_price, order_price_type, currency or 'UNKNOWN')}".strip(),
        "Valid Until": valid_until,
        "stop_loss_id": str(item.get("id", "") or ""),
        "status": str(item.get("status", "") or ""),
        "account_id": account_id,
        "account_name": account_name,
        "stock": stock,
        "orderbook_id": orderbook_id,
        "currency": currency,
        "currency_status": "EXPLICIT_NATIVE_UNIT" if currency else "UNKNOWN_OR_CONFLICTING",
        "side": side,
        "volume": stop_loss_volume(item),
        "trigger_type": trigger_type,
        "trigger_value": utils.scalar_number(trigger_value),
        "trigger_value_type": trigger_value_type,
        "order_price": utils.scalar_number(order_price),
        "order_price_type": order_price_type,
        "valid_until": valid_until,
        "order_valid_days": order.get("validDays") or order.get("valid_days"),
    }


def stop_loss_matches_filters(
    item: dict[str, Any],
    *,
    account_id: str | None = None,
    orderbook_id: str | None = None,
    instrument_name: str | None = None,
    side: str | None = None,
    status: str | None = None,
) -> bool:
    if account_id and stop_loss_account_id(item) != account_id:
        return False
    if orderbook_id and stop_loss_order_book_id(item) != str(orderbook_id):
        return False
    if not name_matches_filter(stop_loss_stock_name(item), instrument_name):
        return False
    if not side_matches_filter(stop_loss_side(item), side):
        return False
    if not status_matches_filter(item.get("status"), status):
        return False
    return True


def open_order_matches_filters(
    item: dict[str, Any],
    *,
    account_id: str | None = None,
    orderbook_id: str | None = None,
    instrument_name: str | None = None,
    side: str | None = None,
    status: str | None = None,
) -> bool:
    if account_id and open_order_account_id(item) != account_id:
        return False
    if orderbook_id and open_order_order_book_id(item) != str(orderbook_id):
        return False
    if not name_matches_filter(open_order_stock_name(item), instrument_name):
        return False
    if not side_matches_filter(open_order_side_value(item), side):
        return False
    if not status_matches_filter(item.get("status"), status):
        return False
    return True


def transaction_matches_instrument_filters(
    item: dict[str, Any],
    *,
    account_id: str | None = None,
    account_name: str | None = None,
    orderbook_id: str | None = None,
    instrument_name: str | None = None,
    side: str | None = None,
    status: str | None = None,
    executed_only: bool = True,
) -> bool:
    if not transaction_matches_filters(item, account_id, executed_only, account_name=account_name):
        return False
    try:
        book = native_book_id(item, required=False)
    except ValueError:
        return False
    if orderbook_id and book != str(orderbook_id):
        return False
    if not name_matches_filter(transaction_stock_name(item), instrument_name):
        return False
    if not side_matches_filter(transaction_side(item), side):
        return False
    if status:
        candidate_status = str(item.get("status") or item.get("orderStatus") or "").strip().upper()
        if candidate_status != str(status).strip().upper():
            return False
    return True


def summarize_stop_protection(position: dict[str, Any] | None, stoplosses: list[dict[str, Any]]) -> dict[str, Any]:
    holding_volume = position_volume(position) if isinstance(position, dict) else 0.0
    active_sell_volume = sum(
        stop_loss_volume(item)
        for item in stoplosses
        if str(item.get("status", "")).upper() == "ACTIVE" and stop_loss_side(item) == "SELL"
    )
    active_buy_volume = sum(
        stop_loss_volume(item)
        for item in stoplosses
        if str(item.get("status", "")).upper() == "ACTIVE" and stop_loss_side(item) == "BUY"
    )
    failed_statuses = {"ERROR", "FAILED", "REJECTED", "FAULTY", "FELAKTIG"}
    failed_sell_volume = sum(
        stop_loss_volume(item)
        for item in stoplosses
        if str(item.get("status", "")).upper() in failed_statuses and stop_loss_side(item) == "SELL"
    )
    failed_buy_volume = sum(
        stop_loss_volume(item)
        for item in stoplosses
        if str(item.get("status", "")).upper() in failed_statuses and stop_loss_side(item) == "BUY"
    )
    failed_volume = failed_sell_volume + failed_buy_volume
    gap = max(holding_volume - active_sell_volume, 0.0)
    overcoverage = max(active_sell_volume - holding_volume, 0.0)
    return {
        "holding_volume": holding_volume,
        "active_sell_stop_volume": active_sell_volume,
        "active_buy_stop_volume": active_buy_volume,
        "failed_stop_volume": failed_volume,
        "failed_sell_stop_volume": failed_sell_volume,
        "failed_buy_stop_volume": failed_buy_volume,
        "sell_protection_gap": gap,
        "mechanical_full_holding_sell_gap": gap,
        "sell_overcoverage": overcoverage,
        "is_fully_sell_protected": holding_volume <= active_sell_volume if holding_volume > 0 else True,
        "coverage_semantics": "MECHANICAL_FULL_HOLDING_ONLY",
    }


_BOOKED_TRANSACTION_STATES = frozenset({"BOOKED", "FILLED", "EXECUTED", "COMPLETED", "SETTLED"})
_STOCKHOLM = ZoneInfo("Europe/Stockholm")


def _transaction_states(item: dict[str, Any]) -> set[str]:
    return {str(item[k]).strip().upper() for k in ("status", "orderStatus", "state")
            if item.get(k) not in ("", None)}


def native_trade_datetime(stamp: str) -> datetime:
    """Parse a dated native execution clock, never a booking date at assumed midnight."""
    if len(stamp) < 13 or stamp[10] not in ("T", " ") or not stamp[11:13].isdigit():
        raise ValueError("Native execution timestamp requires a dated clock, not an implied midnight.")
    parsed = datetime.fromisoformat(stamp)
    if parsed.tzinfo is not None:
        return parsed
    local = parsed.replace(tzinfo=_STOCKHOLM)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("Nonexistent or ambiguous Stockholm execution time; a native UTC offset is required.")
    return local


def _sale_window(payload: Any, account_id: str, start: date, end: date, cap: int) -> list:
    """Validate before scoping: a login-wide cut page can omit this account's rows."""
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump()
    allowed = {"transactions", "firstTransactionDate", "transactionsFilter", "transactionsAfterFiltering",
               "totalCount", "totalElements", "hasMore", "nextPage", "nextCursor", "error", "errors"}
    if (not account_id or not isinstance(payload, dict) or set(payload) - allowed
            or payload.get("error") or payload.get("errors") or not isinstance(payload.get("transactions"), list)):
        raise ValueError("Missing or ambiguous native sale transaction collection.")
    rows = payload["transactions"]
    if (len(rows) >= cap or payload.get("hasMore", False) is not False
            or any(payload.get(k) not in (None, "") for k in ("nextPage", "nextCursor"))
            or any(type(payload.get(k)) is not int or payload[k] != len(rows)
                   for k in ("transactionsAfterFiltering", "totalElements", "totalCount")
                   if k == "transactionsAfterFiltering" or k in payload)):
        raise ValueError("Native sale transaction window is truncated or its count is unverified.")
    filters = payload.get("transactionsFilter")
    expected = {"accountIds": None, "transactionTypes": ["BUY", "SELL"], "isin": None,
                "dateRange": {"from": start.isoformat(), "to": end.isoformat()},
                "includeCancelled": False, "includeClosedAccounts": False}
    if (not isinstance(filters, dict) or set(filters) != set(expected)
            or not isinstance(filters["transactionTypes"], list)
            or filters["transactionTypes"] not in (["BUY", "SELL"], ["SELL", "BUY"])
            or any(filters[k] != v for k, v in expected.items() if k != "transactionTypes")
            or filters["includeCancelled"] is not False or filters["includeClosedAccounts"] is not False):
        raise ValueError("Native sale transaction filter does not prove the requested window.")
    return rows


def confirmed_trade_window(payload: Any, *, account_id: str, start: date, end: date, cap: int):
    """Yield distinct native observations, explicitly separating provisional trades."""
    if start > end:
        raise ValueError("Invalid native transaction window.")
    seen: dict[str, dict] = {}
    for raw in _sale_window(payload, account_id, start, end, cap):
        if not isinstance(raw, dict):
            raise ValueError("Invalid native sale transaction row.")
        if native_account_id(raw, raw.get("accountNumber")) != account_id:
            continue
        book = native_book_id(raw)
        ident = native_id("transaction ID", raw.get("id"), raw.get("transactionId"), raw.get("transaction_id"))
        side = raw.get("type")
        if side not in ("SELL", "BUY") or any(raw.get(k) not in ("", None, side) for k in ("side", "transactionType")):
            raise ValueError("Missing or conflicting native transaction side.")
        states = _transaction_states(raw)
        provisional = ident.lower().startswith("intra-day-")
        if (len(states) > 1 or states - _BOOKED_TRANSACTION_STATES or raw.get("error") or raw.get("errors")
                or raw.get("cancelDate") not in ("", None)
                or any(k in raw and raw[k] is not False for k in ("cancelled", "canceled", "isCancelled", "isCanceled"))
                or "intraday" in raw and type(raw["intraday"]) is not bool):
            raise ValueError("Sale transaction is cancelled or lacks valid posting evidence.")
        if provisional:
            if (ident.lower() == "intra-day-" or states or raw.get("intraday") is not True
                    or raw.get("cancelled") is not False):
                raise ValueError("Missing or contradictory provisional transaction evidence.")
        elif raw.get("intraday") is True or not states and not (
                raw.get("intraday") is False and raw.get("cancelled") is False):
            raise ValueError("Sale transaction lacks confirmed posting evidence.")
        stamp = raw.get("tradeDate")
        if provisional and stamp is None:
            # Intraday rows can have only a reporting date, not an execution clock.
            stamp = raw.get("date")
        if not isinstance(stamp, str):
            raise ValueError("Missing native trade date.")
        clock = None if len(stamp) == 10 else native_trade_datetime(stamp).astimezone(timezone.utc)
        trade_day = clock.astimezone(_STOCKHOLM).date() if clock is not None else date.fromisoformat(stamp)
        if not start <= trade_day <= end:
            raise ValueError("Native sale transaction is outside the requested trading day.")
        quantity = raw.get("volume")
        if isinstance(quantity, dict):
            if quantity.get("unitType") not in (None, "UNITLESS") or quantity.get("unit") not in ("", None, "st"):
                raise ValueError("Native transaction volume is not a share quantity.")
            quantity = quantity.get("value")
        if type(quantity) not in (int, float) or not isfinite(quantity) or quantity == 0 or side == "BUY" and quantity < 0:
            raise ValueError("Missing or invalid native transaction volume.")
        quantity = abs(quantity)
        if ident in seen:
            if seen[ident] != raw:
                raise ValueError("Conflicting rows for the same native transaction ID.")
            continue
        seen[ident] = raw
        yield raw, ident, book, side, quantity, stamp, clock, provisional


def summarize_sold_transactions(payload: Any, *, account_id: str, day: date, cap: int) -> list[dict[str, Any]]:
    """One immutable observation per native booking; later is necessary, not sufficient, for recovery."""
    books: dict[str, dict] = {}
    for raw, ident, book, side, quantity, stamp, clock, provisional in confirmed_trade_window(
        payload, account_id=account_id, start=day, end=day, cap=cap,
    ):
        bucket = books.get(book)
        if bucket is None:
            bucket = books[book] = {"orderbook_id": book, "sale_lots": [], "same_day_buy_fills": [],
                                    "provisional_fills": [], "transactions": [], "sold_notional": 0.0}
        if provisional:
            bucket["provisional_fills"].append({
                "transaction_id": ident, "side": side, "volume": quantity, "reported_at": stamp,
                "booking_status": "UNBOOKED", "recovery_credit": False,
            })
            if side == "SELL":
                bucket["stock"] = transaction_stock_name(raw)
            continue
        fill = {"transaction_id": ident, "trade_date": stamp, "volume": quantity,
                "executed_at_utc": clock.isoformat() if clock is not None else None}
        if side == "BUY":
            bucket["same_day_buy_fills"].append(fill)
            continue
        bucket["sale_lots"].append(fill)
        bucket["stock"] = transaction_stock_name(raw)
        bucket["transactions"].append(transaction_history_dict_row(raw))
        price = transaction_price(raw)
        if price is None:
            bucket["sold_notional"] = None
        elif bucket["sold_notional"] is not None:
            bucket["sold_notional"] += quantity * price

    rows = []
    for bucket in books.values():
        sales = bucket["sale_lots"]
        if not sales and not any(fill["side"] == "SELL" for fill in bucket["provisional_fills"]):
            continue
        bucket["sell_count"] = len(sales)
        bucket["sold_volume"] = sum(sale["volume"] for sale in sales)
        notional = bucket["sold_notional"]
        bucket["avg_sell_price"] = notional / bucket["sold_volume"] if sales and notional is not None else None
        # A fill can be a candidate for more than one lot; report it once,
        # without an arbitrary FIFO allocation or multiplying potential volume.
        timed = sorted((s["executed_at_utc"], s["transaction_id"]) for s in sales if s["executed_at_utc"])
        for fill in bucket["same_day_buy_fills"]:
            clock = fill["executed_at_utc"]
            count = bisect_left(timed, (clock,)) if clock else 0
            fill["strictly_earlier_sale_count"] = count
            fill["sole_chronological_candidate_sale_id"] = timed[0][1] if count == 1 and len(timed) == len(sales) else None
            fill["attribution"] = "NO_DURABLE_SALE_LINK"
        rows.append(bucket)
    return sorted(rows, key=lambda row: (row["stock"], row["orderbook_id"]))


def first_nested_text_for_keys(data: Any, keys: set[str]) -> str:
    if isinstance(data, dict):
        for key, value in data.items():
            if key in keys and value not in (None, ""):
                return str(value)
        for value in data.values():
            found = first_nested_text_for_keys(value, keys)
            if found:
                return found
    elif isinstance(data, list):
        for value in data:
            found = first_nested_text_for_keys(value, keys)
            if found:
                return found
    return ""


def parse_optional_iso_date(value: Any, *, label: str = "date") -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO date string.") from exc


def mcp_orderbook_filter(arguments: dict[str, Any]) -> str | None:
    value = arguments.get("orderbook_id", arguments.get("order_book_id"))
    text = str(value or "").strip()
    return text or None


def render_transactions_history(
    payload: Any,
    account_id: str | None = None,
    executed_only: bool = True,
) -> None:
    items, first_date = transactions_items(payload)
    rows = [
        transaction_history_row(item)
        for item in items
        if transaction_matches_filters(item, account_id, executed_only)
    ]
    if not rows:
        render_message("Transaction History", ["No matching transactions found."])
        return

    heading = "Executed Orders History" if executed_only else "Transaction History"
    if first_date:
        heading = f"{heading} (first available: {first_date})"

    render_table(
        heading,
        ["Trade Date", "Account", "Stock", "Type", "Volume", "Price", "Amount", "Commission", "Result"],
        rows,
    )


def movers_rows_from_payload(items: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    invalid_record = _invalid_payload_record(items, "AVANZA_MOVERS_EXPLICIT_CURRENCY")
    if invalid_record is not None:
        return [invalid_record]
    if type(items) is not list:
        return rows
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("title") or nested_value(item, "orderbook", "name") or "")
        market = str(item.get("marketPlaceName") or item.get("market") or nested_value(item, "orderbook", "marketPlaceName") or "")
        country = str(item.get("countryCode") or item.get("country") or item.get("flagCode") or "").upper() or None
        raw_currency = str(item.get("currency") or nested_value(item, "orderbook", "currency") or "").strip().upper()
        currency = raw_currency or infer_currency_from_metadata({"country": country, "market": market})
        ticker = normalize_symbol_candidate(str(item.get("tickerSymbol") or item.get("symbol") or nested_value(item, "orderbook", "symbol") or ""))
        observed_orderbook_ids = broker_payload_orderbook_ids(item)
        orderbook_id = observed_orderbook_ids[0] if observed_orderbook_ids else ""
        currency_metadata = (
            broker_verified_currency_metadata(
                currency=raw_currency,
                source="AVANZA_MOVERS_EXPLICIT_CURRENCY",
                orderbook_id=orderbook_id,
                raw_payload=item,
                observed_orderbook_ids=observed_orderbook_ids,
                currency_path=() if item.get("currency") else ("orderbook",),
            )
            if raw_currency
            else {}
        )
        rows.append(
            {
                "orderbook_id": orderbook_id,
                "name": name,
                "ticker": ticker or None,
                "display_symbol": display_symbol(ticker or None, name),
                "market": market or None,
                "country": country,
                "country_code": country,
                "currency": currency,
                "currency_source": (
                    "AVANZA_MOVERS_EXPLICIT_CURRENCY"
                    if raw_currency
                    else "MARKET_COUNTRY_INFERENCE" if currency else "UNRESOLVED"
                ),
                "currency_verified": bool(raw_currency),
                "currency_orderbook_id": orderbook_id if raw_currency else None,
                **currency_metadata,
                "instrument_type": str(item.get("instrumentType") or nested_value(item, "orderbook", "instrumentType") or "") or None,
                "last_price": utils.scalar_number(item.get("lastPrice")) or utils.scalar_number(item.get("last")),
                "one_day_change_percent": (
                    utils.scalar_number(item.get("oneDayChangePercent"))
                    or utils.scalar_number(item.get("changePercent"))
                    or utils.scalar_number(item.get("change"))
                ),
                "total_value_traded": (
                    utils.scalar_number(item.get("totalValueTraded"))
                    or utils.scalar_number(item.get("turnover"))
                    or utils.scalar_number(item.get("valueTraded"))
                ),
                "last_price_updated": (
                    iso_from_any_timestamp(item.get("lastPriceUpdated"))
                    or iso_from_any_timestamp(item.get("updated"))
                    or iso_from_any_timestamp(item.get("timestamp"))
                ),
            }
        )
    return rows


def filter_mover_rows(
    rows: list[dict[str, Any]],
    *,
    min_price: float | None = None,
    min_total_value_traded: float | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    for row in rows:
        last_price = utils.scalar_number(row.get("last_price"))
        total_value_traded = utils.scalar_number(row.get("total_value_traded"))
        if min_price is not None and (last_price is None or last_price < min_price):
            continue
        if min_total_value_traded is not None and (total_value_traded is None or total_value_traded < min_total_value_traded):
            continue
        filtered.append(row)
    filtered.sort(key=lambda item: utils.scalar_number(item.get("one_day_change_percent")) or 0.0, reverse=True)
    return filtered[: max(1, min(int(limit), 200))]


def index_constituent_row(item: dict[str, Any]) -> dict[str, Any]:
    invalid_record = _invalid_payload_record(item, "AVANZA_INDEX_EXPLICIT_CURRENCY")
    if invalid_record is not None:
        return invalid_record
    observed_orderbook_ids = broker_payload_orderbook_ids(item)
    orderbook_id = observed_orderbook_ids[0] if observed_orderbook_ids else ""
    name = str(item.get("name") or item.get("title") or nested_value(item, "orderbook", "name") or "").strip()
    ticker = normalize_symbol_candidate(str(item.get("tickerSymbol") or item.get("symbol") or "").strip())
    if not ticker:
        slug = str(item.get("urlSlugName") or "").strip()
        if slug:
            ticker = normalize_symbol_candidate(slug.split("-")[-1])
    market = str(item.get("marketPlaceName") or item.get("market") or nested_value(item, "orderbook", "marketPlaceName") or "").strip()
    country = str(item.get("countryCode") or item.get("flagCode") or item.get("country") or "").strip().upper() or None
    raw_currency = str(item.get("currency") or nested_value(item, "orderbook", "currency") or "").strip().upper()
    currency = raw_currency or infer_currency_from_metadata({"country": country, "market": market})
    currency_metadata = (
        broker_verified_currency_metadata(
            currency=raw_currency,
            source="AVANZA_INDEX_EXPLICIT_CURRENCY",
            orderbook_id=orderbook_id,
            raw_payload=item,
            observed_orderbook_ids=observed_orderbook_ids,
            currency_path=() if item.get("currency") else ("orderbook",),
        )
        if raw_currency
        else {}
    )
    return {
        "name": name,
        "orderbook_id": orderbook_id,
        "country_code": country,
        "country": country,
        "change_percent": (
            utils.scalar_number(item.get("changePercent"))
            or utils.scalar_number(item.get("oneDayChangePercent"))
            or utils.scalar_number(item.get("change"))
        ),
        "ticker": ticker or None,
        "symbol": ticker or None,
        "display_symbol": display_symbol(ticker, name),
        "market": market or None,
        "currency": currency,
        "currency_source": (
            "AVANZA_INDEX_EXPLICIT_CURRENCY"
            if raw_currency
            else "MARKET_COUNTRY_INFERENCE" if currency else "UNRESOLVED"
        ),
        "currency_verified": bool(raw_currency),
        "currency_orderbook_id": orderbook_id if raw_currency else None,
        **currency_metadata,
        "instrument_type": str(item.get("instrumentType") or nested_value(item, "orderbook", "instrumentType") or "").strip().upper() or None,
    }
