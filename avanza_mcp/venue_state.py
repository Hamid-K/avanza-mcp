"""Fail-closed, read-only evidence composition for U.S. equity venue sessions.

Official public exchange evidence is fetched independently of authenticated
broker evidence. Neither an exchange clock nor an RSS no-match establishes
broker tradability or proves the absence of a multi-day halt.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPException
import re
from threading import Lock
from typing import Any, Mapping
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree
from zoneinfo import ZoneInfo


NEW_YORK = ZoneInfo("America/New_York")
STOCKHOLM = ZoneInfo("Europe/Stockholm")
SUPPORTED_MARKETS = frozenset({"NASDAQ", "NYSE"})
BROKER_REGULAR_STATUSES = frozenset({"REGULAR", "REGULAR_TRADING"})
BROKER_STATUS_MAX_AGE = timedelta(seconds=15)
HALT_STATUS_MAX_AGE = timedelta(seconds=120)
CALENDAR_MAX_AGE = timedelta(hours=24)

OFFICIAL_URLS = {
    "NASDAQ_CALENDAR": "https://www.nasdaq.com/market-activity/stock-market-holiday-schedule",
    "NYSE_CALENDAR": "https://www.nyse.com/trade/hours-calendars",
    "NASDAQ_LISTED": "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
    "OTHER_LISTED": "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
    "NASDAQ_HALT_RSS": "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts",
}
_SOURCE_CONTENT_TYPES = {
    "NASDAQ_CALENDAR": frozenset({"text/html"}),
    "NYSE_CALENDAR": frozenset({"text/html"}),
    "NASDAQ_LISTED": frozenset({"text/plain"}),
    "OTHER_LISTED": frozenset({"text/plain"}),
    "NASDAQ_HALT_RSS": frozenset({"application/rss+xml", "application/xml", "text/xml"}),
}
_SOURCE_LIMITS = {"NASDAQ_CALENDAR": 1_000_000, "NYSE_CALENDAR": 1_000_000,
                  "NASDAQ_LISTED": 2_000_000, "OTHER_LISTED": 3_000_000,
                  "NASDAQ_HALT_RSS": 1_000_000}
_SOURCE_CACHE: dict[str, tuple[datetime, dict[str, Any]]] = {}
_SOURCE_LOCKS = {source_id: Lock() for source_id in OFFICIAL_URLS}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _fetch_official_source(source_id: str, now: datetime) -> dict[str, Any]:
    """Fetch one hardcoded HTTPS URL; cache all outcomes for at least 60 seconds."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if source_id not in OFFICIAL_URLS:
        raise ValueError("unsupported official source")
    # Singleflight per source prevents multiple account/book checks from
    # polling the same RSS feed inside its minimum one-minute interval while
    # allowing independent calendar/directory sources to progress.
    with _SOURCE_LOCKS[source_id]:
        cached = _SOURCE_CACHE.get(source_id)
        cache_now = datetime.now(timezone.utc)
        if cached and timedelta(0) <= cache_now - cached[0] < timedelta(seconds=60):
            return dict(cached[1])
        url = OFFICIAL_URLS[source_id]
        result: dict[str, Any] = {"source_id": source_id, "source_url": url,
                                  "fetched_at": None, "source_sha256": None,
                                  "http_last_modified": None, "body": None, "error": None}
        try:
            opener = build_opener(_NoRedirect())
            request = Request(url, headers={"User-Agent": "Avanza-MCP/venue-evidence",
                                            "Accept": ", ".join(sorted(_SOURCE_CONTENT_TYPES[source_id]))})
            with opener.open(request, timeout=4) as response:
                if response.geturl() != url or response.status != 200:
                    raise ValueError("OFFICIAL_RESPONSE_URL_OR_STATUS_INVALID")
                content_type = response.headers.get_content_type().lower()
                if content_type not in _SOURCE_CONTENT_TYPES[source_id]:
                    raise ValueError("OFFICIAL_CONTENT_TYPE_INVALID")
                body = response.read(_SOURCE_LIMITS[source_id] + 1)
                if not body or len(body) > _SOURCE_LIMITS[source_id]:
                    raise ValueError("OFFICIAL_BODY_EMPTY_OR_OVERSIZE")
                result["body"] = body
                result["source_sha256"] = sha256(body).hexdigest()
                result["http_last_modified"] = response.headers.get("Last-Modified")
        except HTTPError as exc:
            # Redirect targets and response bodies are not evidence.
            exc.close()
            result["error"] = "OFFICIAL_REDIRECT_REJECTED" if 300 <= exc.code < 400 else f"OFFICIAL_HTTP_{exc.code}"
        except (OSError, HTTPException, ValueError) as exc:
            result["error"] = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("OFFICIAL_") else "OFFICIAL_FETCH_UNAVAILABLE"
        completed_at = datetime.now(timezone.utc)
        result["fetched_at"] = completed_at.isoformat()
        _SOURCE_CACHE[source_id] = (completed_at, result)
        return dict(result)


class _TableCells(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self.paragraphs: list[str] = []
        self._table: list[list[str]] | None = None
        self._superscript = False
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._paragraph: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            if self._table is not None:
                raise ValueError("OFFICIAL_CALENDAR_NESTED_TABLE")
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag == "sup":
            self._superscript = True
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []
        elif tag == "p":
            self._paragraph = []

    def handle_data(self, data: str) -> None:
        # NYSE embeds numeric footnote references in both headers and dates.
        if self._superscript and data.strip().isdigit():
            return
        if self._paragraph is not None:
            self._paragraph.append(data)
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "sup":
            self._superscript = False
        elif tag in {"td", "th"} and self._row is not None and self._cell is not None:
            self._row.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            if self._row:
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._table:
                self.tables.append(self._table)
            self._table = None
        elif tag == "p" and self._paragraph is not None:
            self.paragraphs.append(" ".join(" ".join(self._paragraph).split()))
            self._paragraph = None


def _nasdaq_schedule(parser: _TableCells) -> tuple[set[date], set[date]]:
    # Nasdaq publishes one table per year, alongside other trading-hours tables.
    tables = [
        table for table in parser.tables
        if table[0] == ["Holiday", "Date", "Market Status"]
        and any(len(row) > 1 and "2026" in row[1] for row in table[1:])
    ]
    if len(tables) != 1:
        raise ValueError("OFFICIAL_CALENDAR_YEAR_TABLE_UNVERIFIED")
    closed: set[date] = set()
    early: set[date] = set()
    for row in tables[0][1:]:
        if len(row) != 3:
            raise ValueError("OFFICIAL_CALENDAR_ROW_INVALID")
        holiday, text, status = row
        day = datetime.strptime(text, "%B %d, %Y").date()
        if day in closed or day in early:
            raise ValueError("OFFICIAL_CALENDAR_DUPLICATE_DATE")
        if holiday == "Early Close" and status in {"1:00 p.m.", "1:00 p.m. ET"}:
            early.add(day)
        elif holiday and holiday != "Early Close" and status == "Closed":
            closed.add(day)
        else:
            raise ValueError("OFFICIAL_CALENDAR_STATUS_UNRECOGNIZED")
    return closed, early


def _nyse_date(text: str) -> date:
    day = datetime.strptime(f"{text}, 2026", "%A, %B %d, %Y").date()
    if not text.startswith(day.strftime("%A,")):
        raise ValueError("OFFICIAL_CALENDAR_WEEKDAY_MISMATCH")
    return day


def _nyse_schedule(parser: _TableCells) -> tuple[set[date], set[date]]:
    tables = [table for table in parser.tables if table[0][0] == "Holiday" and "2026" in table[0]]
    if len(tables) != 1 or tables[0][0].count("2026") != 1:
        raise ValueError("OFFICIAL_CALENDAR_YEAR_COLUMN_UNVERIFIED")
    header, *rows = tables[0]
    column = header.index("2026")
    closed: set[date] = set()
    for row in rows:
        if len(row) != len(header):
            raise ValueError("OFFICIAL_CALENDAR_ROW_INVALID")
        # For example: Friday, July 3 (Independence Day observed).
        text = re.sub(r" \([^()]* observed\)$", "", row[column])
        day = _nyse_date(text)
        if day in closed:
            raise ValueError("OFFICIAL_CALENDAR_DUPLICATE_DATE")
        closed.add(day)

    early: set[date] = set()
    for paragraph in parser.paragraphs:
        if "2026" not in paragraph or "close early" not in paragraph.lower():
            continue
        notice = re.search(
            r"\bEach market will close early at 1:00 p\.m\. (?:\(1:15 p\.m\. for eligible options\) )?on (.+)",
            paragraph,
        )
        if not notice:
            raise ValueError("OFFICIAL_CALENDAR_EARLY_CLOSE_UNVERIFIED")
        dates = re.findall(r"\b([A-Za-z]+, [A-Za-z]+ \d{1,2}), 2026\b", notice[1])
        if len(dates) != paragraph.count("2026"):
            raise ValueError("OFFICIAL_CALENDAR_EARLY_CLOSE_UNVERIFIED")
        # NYSE repeats the same notices in desktop and mobile layouts.
        early.update(_nyse_date(text) for text in dates)
    return closed, early


def _parse_calendar(source: Mapping[str, Any], market: str, now: datetime) -> dict[str, Any]:
    """Validate the complete published 2026 schedule against the frozen clock."""
    evidence = {"source_url": source["source_url"], "source_sha256": source.get("source_sha256"),
                "fetched_at": source["fetched_at"], "publication_at": None,
                "session_date": now.astimezone(NEW_YORK).date().isoformat(),
                "session_kind": None, "error": source.get("error")}
    if source.get("error") or not isinstance(source.get("body"), bytes):
        return evidence
    try:
        parser = _TableCells()
        parser.feed(source["body"].decode("utf-8", errors="strict"))
        parser.close()
        closed, early = _nasdaq_schedule(parser) if market == "NASDAQ" else _nyse_schedule(parser)
        if closed != _CLOSED_2026 or early != _EARLY_CLOSE_2026:
            raise ValueError("OFFICIAL_CALENDAR_SCHEMA_OR_SCHEDULE_CONTRADICTION")
        day = now.astimezone(NEW_YORK).date()
        evidence["session_kind"] = _expected_calendar_kind(day)
        evidence["error"] = None
    except UnicodeError:
        evidence["error"] = "OFFICIAL_CALENDAR_ENCODING_INVALID"
    except ValueError as exc:
        # strptime errors include the input text; never return it to MCP.
        evidence["error"] = str(exc) if str(exc).startswith("OFFICIAL_CALENDAR_") else "OFFICIAL_CALENDAR_DATE_INVALID"
    return evidence


def _parse_symbol_directory(source: Mapping[str, Any], source_id: str, now: datetime) -> dict[str, Any]:
    """Reject truncation, duplicate identities, malformed rows and stale footer."""
    result = {"source_id": source_id, "source_url": source["source_url"],
              "source_sha256": source.get("source_sha256"), "fetched_at": source["fetched_at"],
              "generation_local_unzoned": None, "generation_timezone_verified": False,
              "rows": {}, "error": source.get("error")}
    if source.get("error") or not isinstance(source.get("body"), bytes):
        return result
    try:
        lines = source["body"].decode("utf-8", errors="strict").splitlines()
        expected_header = (
            "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares"
            if source_id == "NASDAQ_LISTED" else
            "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol"
        )
        if len(lines) < 3 or lines[0].strip() != expected_header:
            raise ValueError("OFFICIAL_LISTING_HEADER_INVALID")
        footer = lines[-1].split("|")
        if not re.fullmatch(r"File Creation Time: (\d{8})(\d{2}):?(\d{2})", footer[0].strip()) or any(part.strip() for part in footer[1:]):
            raise ValueError("OFFICIAL_LISTING_FOOTER_INVALID")
        match = re.fullmatch(r"File Creation Time: (\d{8})(\d{2}):?(\d{2})", footer[0].strip())
        assert match is not None
        generation = datetime.strptime("".join(match.groups()), "%m%d%Y%H%M")
        result["generation_local_unzoned"] = generation.isoformat()
        if generation.date() != now.astimezone(NEW_YORK).date():
            raise ValueError("OFFICIAL_LISTING_GENERATION_DATE_MISMATCH")
        rows: dict[str, str] = {}
        seen: set[str] = set()
        for line in lines[1:-1]:
            parts = line.split("|")
            if len(parts) != 8:
                raise ValueError("OFFICIAL_LISTING_ROW_MALFORMED")
            symbol = parts[0].strip()
            if not symbol or symbol != symbol.upper() or symbol in seen:
                raise ValueError("OFFICIAL_LISTING_DUPLICATE_OR_INVALID_SYMBOL")
            seen.add(symbol)
            test_issue = parts[3] if source_id == "NASDAQ_LISTED" else parts[6]
            if test_issue not in {"Y", "N"}:
                raise ValueError("OFFICIAL_LISTING_TEST_FLAG_INVALID")
            if test_issue == "Y":
                continue
            if source_id == "NASDAQ_LISTED":
                if parts[2] not in {"Q", "G", "S"}:
                    raise ValueError("OFFICIAL_LISTING_CATEGORY_INVALID")
                rows[symbol] = "NASDAQ"
            else:
                # The live other-listed directory can contain non-test exchange
                # codes newer than Nasdaq Trader's published definitions (F,
                # for example). Preserve their exact symbols for duplicate and
                # cross-file detection, but do not assign those codes to NYSE.
                # An unrelated code must not invalidate a different exact row.
                code = parts[2]
                rows[symbol] = (
                    "NYSE" if code == "N" else
                    "OTHER" if code in {"A", "P", "Z", "V"} else
                    "UNVERIFIED_EXCHANGE"
                )
        result["rows"] = rows
        result["error"] = None
    except (UnicodeError, ValueError) as exc:
        result["error"] = str(exc)
    return result


def _parse_halt_rss(source: Mapping[str, Any], symbol: str, now: datetime) -> dict[str, Any]:
    """RSS is today's initiated-halt subset, never complete active-halt proof."""
    result = {"source_url": source["source_url"], "source_sha256": source.get("source_sha256"),
              "fetched_at": source["fetched_at"], "publication_at": None,
              "feed_scope": "HALTS_INITIATED_TODAY_ONLY", "complete": False,
              "matching_items": 0, "state": "UNKNOWN", "error": source.get("error")}
    if source.get("error") or not isinstance(source.get("body"), bytes):
        return result
    try:
        body = source["body"]
        if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
            raise ValueError("OFFICIAL_HALT_XML_DTD_UNSUPPORTED")
        root = ElementTree.fromstring(body)
        channel = root.find("channel")
        if root.tag.lower() != "rss" or channel is None:
            raise ValueError("OFFICIAL_HALT_RSS_SCHEMA_INVALID")
        published = channel.findtext("pubDate") or channel.findtext("lastBuildDate")
        if not published:
            raise ValueError("OFFICIAL_HALT_FEED_TIME_MISSING")
        publication_at = parsedate_to_datetime(published)
        if publication_at.tzinfo is None or not _fresh(publication_at, now, HALT_STATUS_MAX_AGE):
            raise ValueError("OFFICIAL_HALT_FEED_TIME_STALE")
        result["publication_at"] = publication_at.astimezone(timezone.utc).isoformat()
        for item in channel.findall("item"):
            fields = {node.tag.split("}")[-1].lower(): (node.text or "").strip().upper()
                      for node in item.iter() if node is not item}
            if fields.get("issuesymbol") == symbol:
                result["matching_items"] += 1
        # Even a well-formed no-match feed is not a complete active-halt set.
        result["error"] = None
    except (ElementTree.ParseError, TypeError, ValueError) as exc:
        result["error"] = str(exc) if isinstance(exc, ValueError) else "OFFICIAL_HALT_RSS_PARSE_INVALID"
    return result


def fetch_official_us_venue_evidence(*, now: datetime, symbol: str, market: str) -> dict[str, Any]:
    """Read-only, bounded official-source evidence for an exact broker symbol."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if market not in SUPPORTED_MARKETS or not symbol or symbol != symbol.upper():
        return {"calendar_evidence": None, "halt_evidence": None,
                "listing_evidence": {"state": "UNKNOWN", "error": "OFFICIAL_EXACT_SYMBOL_OR_MARKET_UNVERIFIED"},
                "official_sources": []}
    calendar_id = "NASDAQ_CALENDAR" if market == "NASDAQ" else "NYSE_CALENDAR"
    source_ids = (calendar_id, "NASDAQ_LISTED", "OTHER_LISTED", "NASDAQ_HALT_RSS")
    sources = {source_id: _fetch_official_source(source_id, now) for source_id in source_ids}
    calendar = _parse_calendar(sources[calendar_id], market, now)
    directories = [_parse_symbol_directory(sources[source_id], source_id, now)
                   for source_id in ("NASDAQ_LISTED", "OTHER_LISTED")]
    listing = {"state": "UNKNOWN", "symbol": symbol, "market": market,
               "matched_market": None, "source_ids": [row["source_id"] for row in directories],
               "source_sha256": {row["source_id"]: row["source_sha256"] for row in directories},
               "generation_local_unzoned": {row["source_id"]: row["generation_local_unzoned"] for row in directories},
               "generation_timezone_verified": False,
               "error": None}
    if any(row["error"] for row in directories):
        listing["error"] = "OFFICIAL_LISTING_SOURCE_INCOMPLETE"
    else:
        matches = [row["rows"][symbol] for row in directories if symbol in row["rows"]]
        if len(matches) != 1 or matches[0] != market:
            listing["error"] = "OFFICIAL_LISTING_MISSING_AMBIGUOUS_OR_DIFFERENT_MARKET"
        else:
            listing["state"] = "EXACT_LISTED"
            listing["matched_market"] = market
    halt = _parse_halt_rss(sources["NASDAQ_HALT_RSS"], symbol, now)
    # This RSS cannot establish that a symbol is free of an active multi-day
    # halt. Do not send a fabricated NO_CURRENT_FEED_HALT to the assessor.
    diagnostics = [{"source_id": source_id, "source_url": source["source_url"],
                   "fetched_at": source["fetched_at"], "source_sha256": source["source_sha256"],
                   "http_last_modified": source["http_last_modified"], "error": source["error"]}
                  for source_id, source in sources.items()]
    for diagnostic in diagnostics:
        if diagnostic["source_id"] == calendar_id:
            diagnostic["validation_error"] = None if diagnostic["error"] else calendar["error"]
    return {"calendar_evidence": calendar if not calendar["error"] else None,
            "halt_evidence": None, "listing_evidence": listing,
            "halt_rss_diagnostic": halt, "official_sources": diagnostics}

# Official 2026 U.S. equity holiday/early-close schedules published by both
# Nasdaq Trader and NYSE. Years not represented here remain UNKNOWN.
_CLOSED_2026 = frozenset(
    {
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
    }
)
_EARLY_CLOSE_2026 = frozenset({date(2026, 11, 27), date(2026, 12, 24)})


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _fresh(value: Any, now: datetime, maximum_age: timedelta) -> bool:
    observed_at = _as_datetime(value)
    if observed_at is None:
        return False
    age = now.astimezone(timezone.utc) - observed_at.astimezone(timezone.utc)
    return timedelta(seconds=-5) <= age <= maximum_age


def _official_source(url: Any, *, market: str, kind: str) -> bool:
    if not isinstance(url, str):
        return False
    parsed = urlparse(url)
    try:
        unsafe_authority = bool(parsed.username or parsed.password or parsed.port)
    except ValueError:
        return False
    if parsed.scheme != "https" or unsafe_authority or parsed.fragment:
        return False
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()
    query = {key.lower(): values for key, values in parse_qs(parsed.query).items()}
    if kind == "calendar":
        return market in SUPPORTED_MARKETS and url == OFFICIAL_URLS[f"{market}_CALENDAR"]
    if kind == "halt":
        return (
            host in {"nasdaqtrader.com", "www.nasdaqtrader.com"}
            and path == "/rss.aspx"
            and any(value.lower() == "tradehalts" for value in query.get("feed", []))
        ) or (host == "www.nyse.com" and path == "/trade/trading-halts")
    return False


def _expected_calendar_kind(session_date: date) -> str | None:
    if session_date.year != 2026:
        return None
    if session_date.weekday() >= 5 or session_date in _CLOSED_2026:
        return "CLOSED"
    if session_date in _EARLY_CLOSE_2026:
        return "EARLY_CLOSE"
    return "FULL_SESSION"


def _exchange_session(now_et: datetime, calendar_kind: str | None) -> tuple[str, datetime | None, datetime | None]:
    if calendar_kind is None:
        return "UNKNOWN", None, None
    if calendar_kind == "CLOSED":
        return "CLOSED", None, None
    opening = datetime.combine(now_et.date(), time(9, 30), tzinfo=NEW_YORK)
    closing_hour = 13 if calendar_kind == "EARLY_CLOSE" else 16
    closing = datetime.combine(now_et.date(), time(closing_hour), tzinfo=NEW_YORK)
    if opening <= now_et < closing:
        return "REGULAR", opening, closing
    if now_et < opening:
        return "PRE_MARKET", opening, closing
    return "AFTER_REGULAR", opening, closing


def assess_us_equity_venue_state(
    *,
    now: datetime,
    tenant_session_id: str,
    account_id: str,
    orderbook_id: str,
    symbol: str,
    market: str,
    side: str,
    broker_evidence: Mapping[str, Any] | None,
    calendar_evidence: Mapping[str, Any] | None,
    halt_evidence: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate one exact account/instrument/side without inferring open state.

    Evidence contract:
      * broker_evidence: source=AUTHENTICATED_AVANZA_MARKETDATA, exact tenant,
        account, orderbook, market, symbol, as_of, status, buyable/sellable.
        Search eligibility flags alone must never be mapped to status=REGULAR.
      * calendar_evidence: official source_url, fetched_at, session_date in ET,
        and session_kind (FULL_SESSION, EARLY_CLOSE, CLOSED).
      * halt_evidence: official source_url, fetched_at, as_of, complete=true,
        exact symbol/market, and state=HALTED or NO_CURRENT_FEED_HALT. A
        feed of only halts initiated today is incomplete for negative proof:
        multi-day halts can be absent. This module's official RSS adapter
        therefore never supplies NO_CURRENT_FEED_HALT or complete=true.
        A blank page, undated feed, or RSS no-match is UNKNOWN.

    A fresh authenticated broker REGULAR status and current official calendar
    are necessary. No current public RSS no-match can supply complete active
    halt proof, so this implementation remains fail-closed for regular-order
    readiness. All other trading gates remain independent, and this result
    never authorizes an order.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_et = now.astimezone(NEW_YORK)
    now_se = now.astimezone(STOCKHOLM)
    market = str(market or "").strip().upper()
    symbol = str(symbol or "").strip().upper()
    side = str(side or "").strip().upper()
    orderbook_id = str(orderbook_id or "").strip()
    tenant_session_id = str(tenant_session_id or "").strip()
    account_id = str(account_id or "").strip()
    blockers: list[str] = []

    if not market:
        blockers.append("MARKET_UNVERIFIED")
    elif market not in SUPPORTED_MARKETS:
        blockers.append("UNSUPPORTED_MARKET")
    if not all((tenant_session_id, account_id, orderbook_id)):
        blockers.append("EXACT_SCOPE_MISSING")
    if not symbol:
        blockers.append("SYMBOL_UNVERIFIED")
    if side not in {"BUY", "SELL"}:
        blockers.append("SIDE_UNSUPPORTED")

    market_supported = market in SUPPORTED_MARKETS
    expected_kind = _expected_calendar_kind(now_et.date()) if market_supported else None
    reported_kind = str((calendar_evidence or {}).get("session_kind") or "").strip().upper()
    if not market_supported:
        calendar_state = "NOT_APPLICABLE" if market else "UNKNOWN"
    elif expected_kind is None:
        calendar_state = "UNKNOWN"
        blockers.append("CALENDAR_YEAR_UNSUPPORTED")
    elif not calendar_evidence:
        calendar_state = "UNKNOWN"
        blockers.append("CALENDAR_EVIDENCE_MISSING")
    elif not _official_source(calendar_evidence.get("source_url"), market=market, kind="calendar"):
        calendar_state = "UNKNOWN"
        blockers.append("CALENDAR_SOURCE_UNVERIFIED")
    elif not _fresh(calendar_evidence.get("fetched_at"), now, CALENDAR_MAX_AGE):
        calendar_state = "UNKNOWN"
        blockers.append("CALENDAR_EVIDENCE_STALE")
    elif str(calendar_evidence.get("session_date") or "") != now_et.date().isoformat():
        calendar_state = "UNKNOWN"
        blockers.append("CALENDAR_DATE_MISMATCH")
    elif reported_kind != expected_kind:
        calendar_state = "CONTRADICTION"
        blockers.append("CALENDAR_CONTRADICTION")
    else:
        calendar_state = expected_kind

    exchange_session, regular_open_at, regular_close_at = _exchange_session(
        now_et,
        calendar_state if calendar_state in {"FULL_SESSION", "EARLY_CLOSE", "CLOSED"} else None,
    )
    if exchange_session == "UNKNOWN":
        blockers.append("EXCHANGE_SESSION_UNVERIFIED")
    elif exchange_session != "REGULAR":
        blockers.append("NOT_REGULAR_EXCHANGE_SESSION")

    broker = broker_evidence or {}
    broker_status = str(broker.get("status") or "").strip().upper()
    broker_scope_matches = (
        str(broker.get("tenant_session_id") or "") == tenant_session_id
        and str(broker.get("account_id") or "") == account_id
        and str(broker.get("orderbook_id") or "") == orderbook_id
        and str(broker.get("symbol") or "").strip().upper() == symbol
        and str(broker.get("market") or "").strip().upper() == market
    )
    broker_state = "UNKNOWN"
    broker_bound = broker.get("source") == "AUTHENTICATED_AVANZA_MARKETDATA" and broker_scope_matches
    side_key = {"BUY": "buyable", "SELL": "sellable"}.get(side)
    side_proven = broker_bound and side_key is not None and broker.get(side_key) is True
    if not broker_status:
        blockers.append("BROKER_STATUS_MISSING")
    if broker_evidence and not broker_bound:
        blockers.append("BROKER_STATUS_SOURCE_OR_SCOPE_INVALID")
    if broker_bound:
        if not _fresh(broker.get("as_of"), now, BROKER_STATUS_MAX_AGE):
            blockers.append("BROKER_STATUS_STALE")
        elif broker_status not in BROKER_REGULAR_STATUSES:
            broker_state = broker_status or "UNKNOWN"
            blockers.append("BROKER_REGULAR_STATUS_UNPROVEN")
        else:
            broker_state = "REGULAR" if side_proven else "REGULAR_BUT_SIDE_UNPROVEN"
    if not side_proven:
        blockers.append("BROKER_SIDE_ELIGIBILITY_UNPROVEN")

    halt = halt_evidence or {}
    halt_status = str(halt.get("state") or "").strip().upper()
    halt_scope_matches = (
        str(halt.get("symbol") or "").strip().upper() == symbol
        and str(halt.get("market") or "").strip().upper() == market
    )
    if not halt_evidence:
        halt_state = "UNKNOWN"
        blockers.append("HALT_EVIDENCE_MISSING")
    elif not _official_source(halt.get("source_url"), market=market, kind="halt") or not halt_scope_matches:
        halt_state = "UNKNOWN"
        blockers.append("HALT_SOURCE_OR_SCOPE_INVALID")
    elif halt.get("complete") is not True:
        halt_state = "UNKNOWN"
        blockers.append("HALT_FEED_INCOMPLETE")
    elif not _fresh(halt.get("fetched_at"), now, HALT_STATUS_MAX_AGE) or not _fresh(halt.get("as_of"), now, HALT_STATUS_MAX_AGE):
        halt_state = "UNKNOWN"
        blockers.append("HALT_EVIDENCE_STALE")
    elif halt_status == "HALTED":
        halt_state = "HALTED"
        blockers.append("INSTRUMENT_HALTED")
    elif halt_status == "NO_CURRENT_FEED_HALT":
        halt_state = "NO_CURRENT_FEED_HALT"
        if urlparse(str(halt.get("source_url") or "")).path.lower() == "/rss.aspx":
            blockers.append("HALT_FEED_SCOPE_INCOMPLETE")
        if broker_state != "REGULAR":
            blockers.append("HALT_POSITIVE_TRADING_STATUS_UNPROVEN")
    else:
        halt_state = "UNKNOWN"
        blockers.append("HALT_STATE_UNPROVEN")

    return {
        "tenant_session_id": tenant_session_id,
        "account_id": account_id,
        "orderbook_id": orderbook_id,
        "symbol": symbol,
        "market": market,
        "side": side,
        "as_of_utc": now.astimezone(timezone.utc).isoformat(),
        "as_of_stockholm": now_se.isoformat(),
        "as_of_eastern": now_et.isoformat(),
        "calendar_state": calendar_state,
        "exchange_session": exchange_session,
        "regular_open_at_eastern": regular_open_at.isoformat() if regular_open_at else None,
        "regular_close_at_eastern": regular_close_at.isoformat() if regular_close_at else None,
        "broker_state": broker_state,
        "halt_state": halt_state,
        "ready_for_regular_order": not blockers,
        "blockers": blockers,
        "provenance": {
            "broker_source": broker.get("source"),
            "broker_as_of": broker.get("as_of"),
            "calendar_source_url": (calendar_evidence or {}).get("source_url"),
            "calendar_fetched_at": (calendar_evidence or {}).get("fetched_at"),
            "halt_source_url": halt.get("source_url"),
            "halt_fetched_at": halt.get("fetched_at"),
            "halt_as_of": halt.get("as_of"),
        },
    }
