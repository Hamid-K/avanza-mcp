"""Pure, best-effort chart and date-marker normalization for asset previews."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
import re
from typing import Any
from urllib.parse import quote, urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


__all__ = ["build_asset_chart_bundle", "tradingview_links"]

_UTC = timezone.utc
_TV_SYMBOL = re.compile(r"([A-Za-z0-9_]{1,32}):([A-Za-z0-9][A-Za-z0-9_.!^-]{0,127})\Z")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_ACCOUNT_KEYS = ("account_id", "accountId", "accountNumber", "Account ID")
_BOOK_KEYS = ("orderbook_id", "order_book_id", "orderBookId", "Order Book ID")
_TENANT_KEYS = ("tenant_session_id", "tenantSessionId")
_EVENT_DATE_KEYS = ("event_date", "date", "tradeDate", "Trade Date", "transactionDate", "transaction_date")


def _text(value: Any) -> str | None:
    if hasattr(value, "value"):
        value = value.value
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value).strip() or None
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, Mapping):
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _resolution_name(value: Any) -> str | None:
    if hasattr(value, "value"):
        value = value.value
    if not isinstance(value, str):
        return None
    text = value.strip().upper().replace("-", "_").replace(" ", "_")
    if text in {"D", "1D", "DAILY"}:
        return "DAY"
    return text or None


def _safe(value: Any, depth: int = 0) -> Any:
    if depth > 12:
        return None
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, (float, Decimal)):
        return _number(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _safe(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(item, depth + 1) for item in value]
    return None


def _first(row: Mapping[str, Any], *keys: str) -> Any:
    return next((row[key] for key in keys if row.get(key) is not None), None)


def _instant(value: Any) -> datetime | None:
    """Read seconds, milliseconds or ISO values; naive chart times use UTC."""
    if isinstance(value, datetime):
        try:
            return value.replace(tzinfo=_UTC) if value.tzinfo is None else value.astimezone(_UTC)
        except (ValueError, OverflowError):
            return None
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time(), _UTC)
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)) or (
        isinstance(value, str) and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value.strip())
    ):
        number = _number(value)
        if number is None:
            return None
        if abs(number) >= 100_000_000_000:
            number /= 1000
        try:
            return datetime.fromtimestamp(number, _UTC)
        except (ValueError, OverflowError, OSError):
            return None
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=_UTC) if parsed.tzinfo is None else parsed.astimezone(_UTC)
    except (ValueError, OverflowError):
        return None


def _iso(value: datetime) -> str:
    return value.astimezone(_UTC).isoformat().replace("+00:00", "Z")


def _day(value: Any) -> str | None:
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    text = _text(value)
    if text and len(text) >= 10 and _DATE.fullmatch(text[:10]):
        try:
            return date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            return None
    parsed = _instant(value)
    return parsed.date().isoformat() if parsed else None


def _url(value: Any) -> str | None:
    text = _text(value)
    if not text or any(ord(char) < 32 for char in text):
        return None
    try:
        parts = urlsplit(text)
        return text if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password else None
    except ValueError:
        return None


def tradingview_links(tv_symbol: Any) -> dict[str, str | None]:
    """Build fixed-host URLs only for an unambiguous exchange-qualified symbol."""
    links: dict[str, str | None] = dict.fromkeys(
        ("tradingview_symbol", "tradingview_symbol_url", "tradingview_chart_url")
    )
    text = _text(tv_symbol)
    match = _TV_SYMBOL.fullmatch(text) if text else None
    if match:
        exchange, symbol = (part.upper() for part in match.groups())
        qualified = f"{exchange}:{symbol}"
        links.update(
            tradingview_symbol=qualified,
            tradingview_symbol_url=f"https://www.tradingview.com/symbols/{quote(exchange + '-' + symbol, safe='')}/",
            tradingview_chart_url=f"https://www.tradingview.com/chart/?{urlencode({'symbol': qualified}, quote_via=quote)}",
        )
    return links


def _warn(out: list[str], message: str) -> None:
    if message not in out:
        out.append(message)


def _source_notes(payload: Any, source: str, warnings: list[str]) -> bool:
    if not isinstance(payload, Mapping):
        return False
    incomplete = payload.get("complete") is False or payload.get("truncation_risk") is True
    if incomplete:
        _warn(warnings, f"{source}: supplied coverage is incomplete or truncated.")
    for key in ("warning", "warnings", "error", "errors"):
        value = payload.get(key)
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            message = _text(item)
            if isinstance(item, Mapping):
                message = _text(_first(item, "message", "error", "code"))
            if message:
                _warn(warnings, f"{source}: {message}")
                incomplete = True
    return incomplete or payload.get("ok") is False


def _identities(row: Mapping[str, Any], kind: str) -> set[str]:
    keys = {"account": _ACCOUNT_KEYS, "book": _BOOK_KEYS, "tenant": _TENANT_KEYS}[kind]
    values = {_text(row.get(key)) for key in keys}
    nested_keys = {"account": ("account",), "book": ("orderbook", "order_book"), "tenant": ()}[kind]
    for key in nested_keys:
        nested = row.get(key)
        if isinstance(nested, Mapping):
            values.update(_text(nested.get(field)) for field in ("id", *keys))
    if kind == "book" and isinstance(row.get("instrument"), Mapping):
        values.update(_identities(row["instrument"], "book"))
    return {value for value in values if value is not None}


def _scoped(row: Mapping[str, Any], envelope: Mapping[str, Any], book: str, account: str, tenant: str) -> bool:
    for kind, expected in (("book", book), ("account", account), ("tenant", tenant)):
        row_ids, envelope_ids = _identities(row, kind), _identities(envelope, kind)
        if any(value != expected for value in row_ids | envelope_ids):
            return False
        if kind != "tenant" and not (row_ids or envelope_ids):
            return False
    return True


def _rows(payload: Any, *keys: str) -> tuple[list[Any], Mapping[str, Any], bool]:
    if payload is None:
        return [], {}, True
    if isinstance(payload, (list, tuple)):
        return list(payload), {}, True
    if isinstance(payload, Mapping):
        value = _first(payload, *keys)
        if isinstance(value, (list, tuple)):
            return list(value), payload, True
        if value is None and not payload:
            return [], payload, True
        return [], payload, False
    return [], {}, False


def _chart(payload: Any, book: str | None, currency: str | None, as_of: str, warnings: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    data = payload if isinstance(payload, Mapping) else {}
    requested_resolution = _resolution_name(data.get("requested_resolution"))
    resolution = _resolution_name(data.get("resolution")) or requested_resolution or "DAY"
    available_resolutions: list[str] = []
    raw_available = data.get("available_resolutions")
    if isinstance(raw_available, (list, tuple)):
        for value in raw_available:
            canonical = _resolution_name(value)
            if canonical and canonical not in available_resolutions:
                available_resolutions.append(canonical)
    daily = resolution == "DAY"
    calendar_bar = daily or resolution in {"WEEK", "MONTH", "QUARTER"}
    raw_points, _, valid_shape = _rows(payload, "points")
    source_partial = _source_notes(payload, "AVANZA_CHART", warnings)
    if requested_resolution and resolution != requested_resolution:
        _warn(warnings, f"AVANZA_CHART: provider returned {resolution} for requested {requested_resolution} resolution.")
    if book and any(value != book for value in _identities(data, "book")):
        raw_points = []
        valid_shape = False
        _warn(warnings, "AVANZA_CHART: instrument identity mismatch; points omitted.")
    if payload is not None and not valid_shape:
        _warn(warnings, "AVANZA_CHART: invalid or unavailable points payload.")
    points: dict[Any, dict[str, Any]] = {}
    skipped = duplicates = invalid_ohlc = invalid_volume = 0
    for raw in raw_points:
        if not isinstance(raw, Mapping):
            skipped += 1
            continue
        moment = _instant(_first(raw, "timestamp", "time", "date"))
        close = _number(raw.get("close"))
        day = _day(raw.get("date")) if calendar_bar else None
        if moment is None or close is None:
            skipped += 1
            continue
        day = day or moment.date().isoformat()
        epoch = int(moment.timestamp())
        point = {
            "time": day if calendar_bar else epoch,
            "timestamp": epoch,
            "date": day,
            "open": _number(raw.get("open")),
            "high": _number(raw.get("high")),
            "low": _number(raw.get("low")),
            "close": close,
            "volume": _number(raw.get("volume")),
        }
        has_ohlc = all(point[key] is not None for key in ("open", "high", "low"))
        bad_ohlc = any(raw.get(key) is not None and point[key] is None for key in ("open", "high", "low"))
        if has_ohlc and not point["low"] <= min(point["open"], close) <= max(point["open"], close) <= point["high"]:
            bad_ohlc = True
        if bad_ohlc:
            invalid_ohlc += 1
            for key in ("open", "high", "low"):
                point[key] = None
        if point["volume"] is not None and point["volume"] < 0:
            point["volume"] = None
        if raw.get("volume") is not None and point["volume"] is None:
            invalid_volume += 1
        key = point["time"]
        if key in points:
            duplicates += 1
            old = points[key]
            score = lambda item: (all(item[field] is not None for field in ("open", "high", "low")), item["volume"] is not None)
            if score(point) < score(old):
                continue
        points[key] = point
    ordered = [points[key] for key in sorted(points)]
    line_only = sum(any(point[key] is None for key in ("open", "high", "low")) for point in ordered)
    for count, label in ((skipped, "invalid/null price rows omitted"), (duplicates, "duplicate times deduplicated"), (invalid_ohlc, "invalid OHLC rows retained as close-only"), (invalid_volume, "invalid volume values omitted"), (line_only, "rows lack full OHLC; line chart only for those rows")):
        if count:
            _warn(warnings, f"AVANZA_CHART: {count} {label}.")
    if not ordered:
        _warn(warnings, "Native chart data is unavailable; no prices have been synthesized.")
    change = None
    if len(ordered) >= 2 and ordered[0]["close"] != 0:
        change = _number((ordered[-1]["close"] / ordered[0]["close"] - 1) * 100)
    def bound(value: Any, fallback: Any) -> Any:
        if calendar_bar:
            return _day(value) or fallback
        moment = _instant(value)
        return int(moment.timestamp()) if moment else fallback
    chart = {
        "available": bool(ordered), "source": "AVANZA" if payload is not None else None,
        "period": _text(data.get("period")), "resolution": "DAY" if daily else resolution,
        "requested_resolution": requested_resolution, "available_resolutions": available_resolutions,
        "currency": currency, "points": ordered, "price_change_percent": change,
        "from": bound(data.get("from"), ordered[0]["time"] if ordered else None),
        "to": bound(data.get("to"), ordered[-1]["time"] if ordered else None),
        "as_of": _text(data.get("as_of")) or as_of, "adjustment": "UNKNOWN",
    }
    coverage = {
        "available": bool(ordered), "input_count": len(raw_points), "point_count": len(ordered),
        "skipped_count": skipped, "duplicate_count": duplicates, "line_only_count": line_only,
        "ohlc_count": len(ordered) - line_only,
        "complete": bool(ordered) and valid_shape and not (source_partial or skipped or invalid_ohlc or invalid_volume),
        "adjustment": "UNKNOWN",
    }
    return chart, coverage


def _event_clock(row: Mapping[str, Any]) -> tuple[str | None, str | None, str, str]:
    value = _first(row, "event_at", "timestamp", *_EVENT_DATE_KEYS, "transactionTime", "transaction_time", "time")
    day = _day(_first(row, *_EVENT_DATE_KEYS)) or _day(value)
    text = _text(value)
    if (isinstance(value, date) and not isinstance(value, datetime)) or (text and _DATE.fullmatch(text)):
        return day, None, "DATE", _text(row.get("timezone")) or "UNKNOWN"
    moment = _instant(value)
    if not moment:
        return None, None, "UNKNOWN", _text(row.get("timezone")) or "UNKNOWN"
    zone = _text(row.get("timezone"))
    naive = isinstance(value, datetime) and value.tzinfo is None
    original = value if isinstance(value, datetime) else None
    if text and not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
        try:
            original = datetime.fromisoformat(text.replace("Z", "+00:00"))
            naive = original.tzinfo is None
        except ValueError:
            pass
    if naive:
        if not zone or zone == "UNKNOWN":
            return day, None, "DATE", "UNKNOWN"
        try:
            moment = original.replace(tzinfo=ZoneInfo(zone)).astimezone(_UTC)
        except (ZoneInfoNotFoundError, ValueError, OverflowError):
            return day, None, "DATE", "UNKNOWN"
    return day, _iso(moment), "TIMESTAMP", zone or (str(original.tzinfo) if original and original.tzinfo else "UTC")


def _stable_id(prefix: str, row: Mapping[str, Any], details: Any) -> str:
    source_id = _text(_first(row, "id", "source_id", "transaction_id", "transactionId", "stop_loss_id", "Stop Loss ID"))
    if source_id:
        return f"{prefix}:{source_id}"
    encoded = json.dumps(_safe(details), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return f"{prefix}:{hashlib.sha256(encoded.encode()).hexdigest()[:24]}"


def _event(row: Mapping[str, Any], *, kind: str, label: str, source: str, verification: str, now: datetime, as_of: str, details: Any, source_url: Any = None, prefix: str | None = None) -> dict[str, Any] | None:
    day, at, precision, zone = _event_clock(row)
    if not day:
        return None
    historical = _instant(at) <= now if at else day <= now.date().isoformat()
    return {
        "id": _stable_id(prefix or source, row, [kind, day, at, details]), "kind": kind,
        "label": label, "event_date": day, "event_at": at,
        "time_precision": precision, "timezone": zone,
        "status": "HISTORICAL" if historical else "UPCOMING", "verification": verification,
        "source": source, "source_url": _url(source_url),
        "as_of": _text(row.get("as_of")) or as_of, "details": _safe(details),
    }


def _public_kind(row: Mapping[str, Any]) -> str:
    kind = (_text(_first(row, "kind", "type", "event_type", "category")) or "EVENT").upper().replace("-", "_").replace(" ", "_")
    aliases = {"EARNINGS_REPORT": "EARNINGS", "EX_DIVIDEND": "DIVIDEND_EX_DATE", "EX_DATE": "DIVIDEND_EX_DATE", "PAYMENT_DATE": "DIVIDEND_PAYMENT", "DIVIDEND_PAY_DATE": "DIVIDEND_PAYMENT"}
    return aliases.get(kind, kind)


def _public_events(payload: Any, book: str | None, now: datetime, as_of: str, warnings: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows, envelope, valid = _rows(payload, "events", "calendar", "items")
    partial = _source_notes(payload, "PUBLIC_EVENTS", warnings)
    out: list[dict[str, Any]] = []
    skipped = 0
    for row in rows:
        if not isinstance(row, Mapping) or (book and any(value != book for value in _identities(row, "book") | _identities(envelope, "book"))):
            skipped += 1
            continue
        kind = _public_kind(row)
        source = _text(row.get("source")) or "AVANZA_MARKET_GUIDE"
        detail_scope = row.get("details") if isinstance(row.get("details"), Mapping) else {}
        private_source = source.upper() in {"AVANZA_TRANSACTIONS", "AVANZA_STOPLOSS"}
        if (
            kind in {"BUY", "SELL", "STOPLOSS", "STOP_LOSS"}
            or row.get("private") is True or private_source
            or _identities(row, "account") or _identities(row, "tenant")
            or _identities(detail_scope, "account") or _identities(detail_scope, "tenant")
        ):
            skipped += 1
            continue
        expanded = [(row, kind)]
        if kind == "DIVIDEND" and (row.get("ex_date") is not None or row.get("payment_date") is not None):
            expanded = [({**row, "event_date": row[key], "event_at": None, "timestamp": None}, target) for key, target in (("ex_date", "DIVIDEND_EX_DATE"), ("payment_date", "DIVIDEND_PAYMENT")) if row.get(key) is not None]
        for event_row, event_kind in expanded:
            details = dict(row.get("details")) if isinstance(row.get("details"), Mapping) else {}
            if event_kind == "DIVIDEND":
                details["date_type"] = "UNKNOWN"
                _warn(warnings, "PUBLIC_EVENTS: a dividend date has no verified ex-date/payment-date classification.")
            verification = (_text(row.get("verification")) or "UNVERIFIED").upper()
            if row.get("estimated") is True or row.get("is_estimate") is True or "TRADINGVIEW" in source.upper():
                verification = "ESTIMATED"
            label = _text(_first(row, "label", "title", "name", "description")) or event_kind.replace("_", " ").title()
            if kind == "DIVIDEND" and event_kind != kind:
                label = "Dividend ex-date" if event_kind == "DIVIDEND_EX_DATE" else "Dividend payment"
            event = _event(event_row, kind=event_kind, label=label, source=source, verification=verification, now=now, as_of=_text(envelope.get("as_of")) or as_of, details=details, source_url=row.get("source_url"), prefix=f"PUBLIC:{source}:{event_kind}")
            if event:
                out.append(event)
            else:
                skipped += 1
    if skipped or not valid:
        _warn(warnings, f"PUBLIC_EVENTS: {skipped} invalid, private or mismatched rows omitted; coverage is partial.")
    return out, {"input_count": len(rows), "event_count": len(out), "skipped_count": skipped, "complete": False, "partial": partial or skipped > 0 or not valid, "supplied": payload is not None}


def _private_rows(payload: Any, keys: tuple[str, ...], *, book: str | None, account: str | None, tenant: str | None, source: str, warnings: list[str]) -> tuple[list[Mapping[str, Any]], dict[str, Any]]:
    rows, envelope, valid = _rows(payload, *keys)
    enabled = bool(book and account and tenant)
    partial = _source_notes(payload, source, warnings) if enabled else False
    accepted = [row for row in rows if isinstance(row, Mapping) and enabled and _scoped(row, envelope, book, account, tenant)]
    rejected = len(rows) - len(accepted)
    if payload is not None and not enabled:
        _warn(warnings, f"{source}: private markers require exact orderbook, account and tenant session scope; omitted.")
    elif rejected or not valid:
        _warn(warnings, f"{source}: {rejected} unidentified, foreign-scope or invalid rows omitted.")
    return accepted, {"enabled": enabled, "supplied": payload is not None, "input_count": len(rows), "scoped_count": len(accepted), "filtered_count": rejected, "complete": bool(enabled and payload is not None and valid and not (partial or rejected)), "partial": bool(partial or rejected or not valid)}


def build_asset_chart_bundle(
    *, chart_payload: Any = None, metadata: Any = None, orderbook_id: Any = None,
    tv_symbol: Any = None, tv_analytics: Any = None, public_events: Any = None,
    transactions: Any = None, stoploss_rows: Any = None, account_id: Any = None,
    tenant_session_id: Any = None, as_of: Any = None, warnings: Any = None,
) -> dict[str, Any]:
    """Normalize supplied data only; never fetch, map symbols, or authorize trades.

    Private lists need row account/instrument identities. An exact-scope envelope
    can supply missing row identities, but any contradictory identity is rejected.
    Source coverage describes supplied data, not all available issuer/history data.
    """
    out_warnings = [_text(value) for value in (warnings if isinstance(warnings, (list, tuple)) else [warnings]) if _text(value)]
    now = _instant(as_of) or datetime.now(_UTC)
    stamp = _iso(now)
    if as_of is not None and _instant(as_of) is None:
        _warn(out_warnings, "Invalid as_of; normalization time used instead.")
    book = _text(orderbook_id)
    if book is None and isinstance(chart_payload, Mapping):
        book = _text(_first(chart_payload, *_BOOK_KEYS))
    meta = metadata if isinstance(metadata, Mapping) else {}
    if book and any(value != book for value in _identities(meta, "book")):
        meta = {}
        _warn(out_warnings, "Instrument metadata identity mismatch; metadata omitted.")
    tv = tv_analytics if isinstance(tv_analytics, Mapping) else {}
    symbol_input = tv_symbol or meta.get("tradingview_symbol") or tv.get("symbol")
    links = tradingview_links(symbol_input)
    if symbol_input and links["tradingview_symbol"] is None:
        _warn(out_warnings, "TradingView symbol must be a safe exchange-qualified symbol; links omitted.")
    currency = _text(meta.get("currency")) or (_text(chart_payload.get("currency")) if isinstance(chart_payload, Mapping) else None)
    currency = currency.upper() if currency else None
    qualified = links["tradingview_symbol"]
    instrument = {
        "orderbook_id": book, "name": _text(meta.get("name")) or _text(tv.get("name")),
        "display_symbol": _text(_first(meta, "display_symbol", "ticker", "symbol", "tickerSymbol")) or (qualified.split(":", 1)[1] if qualified else None),
        "currency": currency, "exchange": _text(_first(meta, "exchange", "listing_exchange", "market")) or (qualified.split(":", 1)[0] if qualified else None),
        **links,
    }
    chart, chart_coverage = _chart(chart_payload, book, currency, stamp, out_warnings)
    events, public_coverage = _public_events(public_events, book, now, stamp, out_warnings)
    tv_partial = _source_notes(tv_analytics, "TRADINGVIEW_ANALYTICS", out_warnings)
    if tv_analytics is not None and not isinstance(tv_analytics, Mapping):
        tv_partial = True
        _warn(out_warnings, "TRADINGVIEW_ANALYTICS: invalid payload; provider dates unavailable.")
    tv_event_count = 0
    tv_events = tv.get("events") if isinstance(tv.get("events"), Mapping) else {}
    scanner = tv.get("analytics") if isinstance(tv.get("analytics"), Mapping) else tv
    tv_identities = {_text(tv.get("symbol")), _text(scanner.get("symbol"))} - {None}
    if qualified and any(tradingview_links(value)["tradingview_symbol"] != qualified for value in tv_identities):
        tv_events = {}
        scanner = {}
        tv_partial = True
        _warn(out_warnings, "TRADINGVIEW_ANALYTICS: symbol identity mismatch; dates omitted.")
    next_date = _first(tv_events, "next_earnings_date", "earnings_release_next_date")
    if next_date is None:
        next_date = scanner.get("earnings_release_next_date")
    last_date = _first(tv_events, "last_earnings_date", "earnings_release_date")
    if last_date is None:
        last_date = scanner.get("earnings_release_date")
    next_time = _first(tv_events, "next_earnings_time", "earnings_release_next_time")
    if next_time is None:
        next_time = scanner.get("earnings_release_next_time")
    for report_date, report_time, phase in ((last_date, scanner.get("earnings_release_time"), "LAST"), (next_date, next_time, "NEXT")):
        if report_date is None or _number(report_date) == 0:
            continue
        day = _day(report_date)
        clock_row = {"event_date": day, "as_of": tv.get("as_of")}
        # Scanner date timestamps indicate a date, not a verified release clock.
        precise_time = _instant(report_time)
        if precise_time and _day(report_time) == day and not (_text(report_time) and _DATE.fullmatch(_text(report_time))):
            clock_row["event_at"] = report_time
        event = _event(clock_row, kind="EARNINGS", label="Earnings report (provider estimate)", source="TRADINGVIEW", verification="ESTIMATED", now=now, as_of=stamp, details={"reported_time": _safe(report_time), "issuer_confirmed": False, "report_phase": phase}, source_url=links["tradingview_symbol_url"])
        if event:
            events.append(event)
            tv_event_count += 1
            _warn(out_warnings, "TradingView earnings dates/times are estimates, not issuer-confirmed announcements.")
        else:
            tv_partial = True
            _warn(out_warnings, "TRADINGVIEW_ANALYTICS: invalid earnings date omitted.")
    if tv_analytics is not None and not tv_event_count:
        _warn(out_warnings, "TRADINGVIEW_ANALYTICS: no next earnings date supplied.")

    account, tenant = _text(account_id), _text(tenant_session_id)
    trade_rows, trade_coverage = _private_rows(transactions, ("transactions", "items"), book=book, account=account, tenant=tenant, source="AVANZA_TRANSACTIONS", warnings=out_warnings)
    trade_stamp = (_text(transactions.get("as_of")) if isinstance(transactions, Mapping) else None) or stamp
    trade_events = invalid_trades = 0
    for row in trade_rows:
        kind = (_text(_first(row, "type", "Type", "kind", "side")) or "").upper()
        if kind not in {"BUY", "SELL", "DIVIDEND"}:
            continue
        status = (_text(_first(row, "status", "Status")) or "").upper()
        if status and status not in {"EXECUTED", "FILLED", "COMPLETED", "SETTLED", "SUCCESS", "PARTIALLY_FILLED"}:
            invalid_trades += 1
            continue
        price_value = _first(row, "price", "Price", "priceInTransactionCurrency", "priceInTradedCurrency")
        amount_value = _first(row, "amount", "Amount")
        price_currency = _text(_first(price_value, "currency", "unit")) if isinstance(price_value, Mapping) else None
        amount_currency = _text(_first(amount_value, "currency", "unit")) if isinstance(amount_value, Mapping) else None
        details = {
            "source_id": _text(_first(row, "id", "transaction_id", "transactionId", "source_id")),
            "account_id": account, "tenant_session_id": tenant, "orderbook_id": book,
            "volume": _number(_first(row, "volume", "Volume")),
            "price": _number(price_value), "price_currency": price_currency or _text(row.get("currency")) or currency,
            "amount": _number(amount_value), "amount_currency": amount_currency or _text(row.get("currency")) or currency,
            "currency": _text(row.get("currency")) or price_currency or amount_currency or currency,
        }
        if kind == "DIVIDEND":
            details["date_type"] = "PAYMENT"
        clock_row = dict(row)
        trade_date = _first(row, "tradeDate", "Trade Date", "transactionDate", "transaction_date", "date")
        if trade_date is not None:
            clock_row["event_date"] = trade_date
        event = _event(clock_row, kind="DIVIDEND_PAYMENT" if kind == "DIVIDEND" else kind, label="Dividend payment" if kind == "DIVIDEND" else kind.title(), source="AVANZA_TRANSACTIONS", verification="BROKER_RECORDED", now=now, as_of=trade_stamp, details=details, prefix=f"TRANSACTION:{tenant}:{account}:{book}")
        if event and event["status"] == "HISTORICAL":
            events.append(event)
            trade_events += 1
        else:
            invalid_trades += 1
    trade_coverage.update(event_count=trade_events, skipped_count=invalid_trades)
    if invalid_trades:
        trade_coverage.update(complete=False, partial=True)
        _warn(out_warnings, f"AVANZA_TRANSACTIONS: {invalid_trades} invalid, future or unexecuted transactions omitted.")

    stops, stop_coverage = _private_rows(stoploss_rows, ("stoploss_rows", "stop_losses", "stoplosses", "items", "rows"), book=book, account=account, tenant=tenant, source="AVANZA_STOPLOSS", warnings=out_warnings)
    stop_stamp = (_text(stoploss_rows.get("as_of")) if isinstance(stoploss_rows, Mapping) else None) or stamp
    levels: list[dict[str, Any]] = []
    percentage_triggers: list[dict[str, Any]] = []
    skipped_stops = 0
    for row in stops:
        trigger = row.get("trigger") if isinstance(row.get("trigger"), Mapping) else {}
        order = row.get("order") if isinstance(row.get("order"), Mapping) else {}
        value = _number(_first(row, "trigger_value") if row.get("trigger_value") is not None else trigger.get("value"))
        unit = (_text(_first(row, "trigger_value_type")) or _text(_first(trigger, "valueType", "value_type")) or "").upper()
        trigger_type = (_text(row.get("trigger_type")) or _text(trigger.get("type")) or "").upper()
        status = (_text(_first(row, "status", "Status")) or "UNKNOWN").upper()
        expiry = _day(_first(row, "valid_until", "Valid Until")) or _day(_first(trigger, "validUntil", "valid_until"))
        side = (_text(_first(row, "side", "order_type")) or _text(order.get("type")) or "UNKNOWN").upper()
        if value is None or value <= 0 or status not in {"ACTIVE", "OPEN", "WAITING", "PENDING", "UNKNOWN"} or expiry and expiry < now.date().isoformat():
            skipped_stops += 1
            continue
        detail = {"id": _stable_id(f"STOP:{tenant}:{account}:{book}", row, [trigger_type, unit, value, side, expiry]), "trigger_type": trigger_type, "value": value, "side": side, "status": status, "valid_until": expiry}
        if unit in {"PERCENTAGE", "PERCENT", "%"}:
            percentage_triggers.append(detail)
            continue
        level_currency = _text(row.get("currency")) or currency
        level_currency = level_currency.upper() if level_currency else None
        if unit in {"SEK", "USD", "EUR", "GBP", "NOK", "DKK", "CHF", "CAD", "JPY", "AUD", "HKD"}:
            level_currency = unit
        if unit not in {"MONETARY", "SEK", "USD", "EUR", "GBP", "NOK", "DKK", "CHF", "CAD", "JPY", "AUD", "HKD"} or trigger_type not in {"LESS_OR_EQUAL", "GREATER_OR_EQUAL"}:
            skipped_stops += 1
            continue
        if currency and level_currency and level_currency != currency:
            skipped_stops += 1
            _warn(out_warnings, "AVANZA_STOPLOSS: trigger currency differs from chart currency; price level omitted.")
            continue
        if not level_currency:
            skipped_stops += 1
            _warn(out_warnings, "AVANZA_STOPLOSS: absolute trigger currency is unknown; price level omitted.")
            continue
        levels.append({**detail, "price": value, "currency": level_currency, "kind": "STOPLOSS", "label": f"{side.title()} stop trigger", "source": "AVANZA_STOPLOSS", "as_of": _text(row.get("as_of")) or stop_stamp})
    stop_coverage.update(level_count=len(levels), percentage_triggers=percentage_triggers, skipped_count=skipped_stops)
    if skipped_stops:
        stop_coverage.update(complete=False, partial=True)
        _warn(out_warnings, f"AVANZA_STOPLOSS: {skipped_stops} invalid, inactive, expired or non-absolute triggers omitted.")
    if percentage_triggers:
        _warn(out_warnings, "Percentage stop triggers are summaries only; no absolute trigger price was inferred.")
    if stops:
        _warn(out_warnings, "Stop trigger levels are not guaranteed fills or protection.")
    event_map = {event["id"]: event for event in events}
    duplicate_events = len(events) - len(event_map)
    if duplicate_events:
        _warn(out_warnings, f"EVENTS: {duplicate_events} duplicate source identities deduplicated.")
    duplicate_trades = trade_events - sum(event["source"] == "AVANZA_TRANSACTIONS" for event in event_map.values())
    if duplicate_trades:
        trade_coverage.update(complete=False, partial=True, duplicate_count=duplicate_trades)
    events = sorted(event_map.values(), key=lambda event: (event["event_date"], event["event_at"] or "", event["id"]))
    trade_events -= duplicate_trades
    trade_coverage["event_count"] = trade_events
    tv_event_count = sum(event["id"].startswith("TRADINGVIEW:") for event in events)
    public_coverage["event_count"] = sum(event["id"].startswith("PUBLIC:") for event in events)
    level_map = {level["id"]: level for level in levels}
    duplicate_levels = len(levels) - len(level_map)
    if duplicate_levels:
        stop_coverage.update(complete=False, partial=True, duplicate_count=duplicate_levels)
        _warn(out_warnings, f"AVANZA_STOPLOSS: {duplicate_levels} duplicate trigger identities deduplicated.")
    levels = sorted(level_map.values(), key=lambda level: (level["price"], level["id"]))
    stop_coverage["level_count"] = len(levels)
    private_requested = transactions is not None or stoploss_rows is not None
    private_scoped = bool(book and account and tenant)
    private_available = bool(trade_events or levels or percentage_triggers)
    private_complete = bool(private_requested and trade_coverage["complete"] and stop_coverage["complete"])
    private_status = "NOT_REQUESTED" if not private_requested else "BLOCKED" if not private_scoped else "AVAILABLE" if private_complete else "PARTIAL" if private_available else "UNAVAILABLE"
    coverage = {
        "chart": chart_coverage, "public_events": public_coverage,
        "tradingview_events": {"supplied": tv_analytics is not None, "event_count": tv_event_count, "complete": False, "partial": tv_partial},
        "transactions": trade_coverage, "stoploss": stop_coverage,
        "private": {"enabled": bool(private_requested and private_scoped), "account_id": account if private_requested and private_scoped else None, "tenant_session_id": tenant if private_requested and private_scoped else None},
        "private_markers": {"requested": private_requested, "scoped": private_scoped, "enabled": bool(private_requested and private_scoped), "available": private_available, "complete": private_complete, "status": private_status, "transaction_count": trade_events, "level_count": len(levels), "percentage_trigger_count": len(percentage_triggers)},
        "events": {"complete": False, "event_count": len(events), "historical_count": sum(event["status"] == "HISTORICAL" for event in events), "upcoming_count": sum(event["status"] == "UPCOMING" for event in events)},
    }
    sources = []
    for source, section, supplied in (("AVANZA_CHART", "chart", chart_payload is not None), ("AVANZA_MARKET_GUIDE", "public_events", public_events is not None), ("TRADINGVIEW", "tradingview_events", tv_analytics is not None), ("AVANZA_TRANSACTIONS", "transactions", transactions is not None), ("AVANZA_STOPLOSS", "stoploss", stoploss_rows is not None)):
        summary = coverage[section]
        count = summary.get("point_count", summary.get("event_count", summary.get("level_count", 0)))
        status = "NOT_REQUESTED" if not supplied else "AVAILABLE" if summary.get("complete") else "PARTIAL" if count or summary.get("partial") else "UNAVAILABLE"
        if section in {"transactions", "stoploss"} and supplied and not summary["enabled"]:
            status = "BLOCKED"
        source_payload = {"public_events": public_events, "tradingview_events": tv_analytics, "transactions": transactions, "stoploss": stoploss_rows}.get(section)
        source_stamp = _text(source_payload.get("as_of")) if isinstance(source_payload, Mapping) else None
        sources.append({"source": source, "status": status, "count": count, "complete": summary.get("complete", False), "as_of": chart["as_of"] if section == "chart" else source_stamp or stamp})
    _warn(out_warnings, "Event coverage is best effort; absent dates do not establish the absence of issuer events.")
    return _safe({"instrument": instrument, "chart": chart, "events": events, "levels": levels, "sources": sources, "coverage": coverage, "warnings": out_warnings})
