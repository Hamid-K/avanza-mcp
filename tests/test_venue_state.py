"""Safety tests for exact-scope U.S. venue evidence composition."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from avanza_mcp import venue_state
from avanza_mcp.venue_state import assess_us_equity_venue_state


UTC = timezone.utc
NASDAQ_CALENDAR = "https://www.nasdaq.com/market-activity/stock-market-holiday-schedule"
NYSE_CALENDAR = "https://www.nyse.com/trade/hours-calendars"
NASDAQ_HALT_RSS = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"


def _evidence(now, *, market="NASDAQ", session_kind="FULL_SESSION"):
    stamp = now.isoformat()
    return {
        "now": now,
        "tenant_session_id": "tenant-a",
        "account_id": "account-a",
        "orderbook_id": "12345",
        "symbol": "CRWD",
        "market": market,
        "side": "BUY",
        "broker_evidence": {
            "source": "AUTHENTICATED_AVANZA_MARKETDATA",
            "tenant_session_id": "tenant-a",
            "account_id": "account-a",
            "orderbook_id": "12345",
            "symbol": "CRWD",
            "market": market,
            "as_of": stamp,
            "status": "REGULAR_TRADING",
            "buyable": True,
            "sellable": True,
        },
        "calendar_evidence": {
            "source_url": NASDAQ_CALENDAR if market == "NASDAQ" else NYSE_CALENDAR,
            "fetched_at": stamp,
            "session_date": now.astimezone(ZoneInfo("America/New_York")).date().isoformat(),
            "session_kind": session_kind,
        },
        "halt_evidence": {
            "source_url": NASDAQ_HALT_RSS,
            "fetched_at": stamp,
            "as_of": stamp,
            "complete": True,
            "symbol": "CRWD",
            "market": market,
            "state": "NO_CURRENT_FEED_HALT",
        },
    }


def test_regular_session_with_rss_no_match_remains_fail_closed_even_if_marked_complete():
    now = datetime(2026, 10, 16, 16, 0, tzinfo=UTC)
    result = assess_us_equity_venue_state(**_evidence(now))
    assert result["exchange_session"] == "REGULAR"
    assert result["calendar_state"] == "FULL_SESSION"
    assert result["broker_state"] == "REGULAR"
    assert result["halt_state"] == "NO_CURRENT_FEED_HALT"
    assert result["ready_for_regular_order"] is False
    assert "HALT_FEED_SCOPE_INCOMPLETE" in result["blockers"]
    assert "HALT_POSITIVE_TRADING_STATUS_UNPROVEN" not in result["blockers"]
    assert result["as_of_stockholm"].startswith("2026-10-16T18:00:00+02:00")
    assert result["as_of_eastern"].startswith("2026-10-16T12:00:00-04:00")


def test_unknown_exchange_is_distinct_from_closed_and_from_missing_account():
    evidence = _evidence(datetime(2026, 10, 16, 16, tzinfo=UTC))
    evidence.update(symbol="", market="", calendar_evidence=None, broker_evidence=None, halt_evidence=None)
    unknown = assess_us_equity_venue_state(**evidence)
    assert unknown["exchange_session"] == "UNKNOWN"
    assert {"SYMBOL_UNVERIFIED", "EXCHANGE_SESSION_UNVERIFIED", "BROKER_STATUS_MISSING",
            "BROKER_SIDE_ELIGIBILITY_UNPROVEN", "HALT_EVIDENCE_MISSING"} <= set(unknown["blockers"])
    assert "NOT_REGULAR_EXCHANGE_SESSION" not in unknown["blockers"]
    assert "EXACT_SCOPE_MISSING" not in unknown["blockers"]
    assert unknown["ready_for_regular_order"] is False

    evidence = _evidence(datetime(2026, 10, 16, 22, tzinfo=UTC))
    evidence["account_id"] = ""
    closed = assess_us_equity_venue_state(**evidence)
    assert "NOT_REGULAR_EXCHANGE_SESSION" in closed["blockers"]
    assert "EXACT_SCOPE_MISSING" in closed["blockers"]
    assert closed["ready_for_regular_order"] is False


def test_null_quote_status_cannot_be_repaired_by_search_eligibility_or_rss_silence():
    evidence = _evidence(datetime(2026, 10, 16, 16, 0, tzinfo=UTC))
    evidence["broker_evidence"]["status"] = None
    evidence["broker_evidence"]["tradeable"] = True
    result = assess_us_equity_venue_state(**evidence)
    assert result["broker_state"] == "UNKNOWN"
    assert result["halt_state"] == "NO_CURRENT_FEED_HALT"
    assert "BROKER_REGULAR_STATUS_UNPROVEN" in result["blockers"]
    assert "HALT_POSITIVE_TRADING_STATUS_UNPROVEN" in result["blockers"]
    assert result["ready_for_regular_order"] is False


@pytest.mark.parametrize(
    ("change", "blocker"),
    [
        (lambda data: data.update(halt_evidence=None), "HALT_EVIDENCE_MISSING"),
        (lambda data: data["halt_evidence"].update(complete=False), "HALT_FEED_INCOMPLETE"),
        (lambda data: data["halt_evidence"].update(state="CLEAR"), "HALT_STATE_UNPROVEN"),
        (lambda data: data["halt_evidence"].update(state="HALTED"), "INSTRUMENT_HALTED"),
        (lambda data: data["halt_evidence"].update(symbol="OTHER"), "HALT_SOURCE_OR_SCOPE_INVALID"),
    ],
)
def test_incomplete_negative_or_halted_feed_never_passes(change, blocker):
    evidence = _evidence(datetime(2026, 10, 16, 16, 0, tzinfo=UTC))
    change(evidence)
    result = assess_us_equity_venue_state(**evidence)
    assert blocker in result["blockers"]
    assert result["ready_for_regular_order"] is False


def test_complete_non_rss_halt_feed_allows_ready_with_regular_broker_and_respects_other_gates():
    now = datetime(2026, 10, 16, 16, 0, tzinfo=UTC)
    evidence = _evidence(now, market="NYSE")
    evidence["halt_evidence"]["source_url"] = "https://www.nyse.com/trade/trading-halts"
    result = assess_us_equity_venue_state(**evidence)
    assert result["broker_state"] == "REGULAR"
    assert result["halt_state"] == "NO_CURRENT_FEED_HALT"
    assert result["blockers"] == []
    assert result["ready_for_regular_order"] is True

    after_hours = _evidence(datetime(2026, 10, 16, 22, 0, tzinfo=UTC), market="NYSE")
    after_hours["halt_evidence"]["source_url"] = "https://www.nyse.com/trade/trading-halts"
    closed_result = assess_us_equity_venue_state(**after_hours)
    assert closed_result["broker_state"] == "REGULAR"
    assert closed_result["halt_state"] == "NO_CURRENT_FEED_HALT"
    assert "NOT_REGULAR_EXCHANGE_SESSION" in closed_result["blockers"]
    assert "HALT_POSITIVE_TRADING_STATUS_UNPROVEN" not in closed_result["blockers"]
    assert "HALT_FEED_SCOPE_INCOMPLETE" not in closed_result["blockers"]
    assert closed_result["ready_for_regular_order"] is False


@pytest.mark.parametrize(
    ("broker_patch", "expected_broker_state"),
    [
        ({"status": "PRE_MARKET"}, "PRE_MARKET"),
        ({"buyable": False}, "REGULAR_BUT_SIDE_UNPROVEN"),
        ({"status": None}, "UNKNOWN"),
    ],
)
def test_complete_non_rss_halt_feed_requires_regular_broker_state(broker_patch, expected_broker_state):
    now = datetime(2026, 10, 16, 16, 0, tzinfo=UTC)
    evidence = _evidence(now, market="NYSE")
    evidence["halt_evidence"]["source_url"] = "https://www.nyse.com/trade/trading-halts"
    evidence["broker_evidence"].update(broker_patch)
    result = assess_us_equity_venue_state(**evidence)
    assert result["broker_state"] == expected_broker_state
    assert result["halt_state"] == "NO_CURRENT_FEED_HALT"
    assert "HALT_POSITIVE_TRADING_STATUS_UNPROVEN" in result["blockers"]
    assert "HALT_FEED_SCOPE_INCOMPLETE" not in result["blockers"]
    assert result["ready_for_regular_order"] is False


def test_stale_halt_and_broker_evidence_block_independently():
    now = datetime(2026, 10, 16, 16, 0, tzinfo=UTC)
    evidence = _evidence(now)
    evidence["halt_evidence"]["as_of"] = (now - timedelta(minutes=3)).isoformat()
    evidence["broker_evidence"]["as_of"] = (now - timedelta(seconds=16)).isoformat()
    result = assess_us_equity_venue_state(**evidence)
    assert "HALT_EVIDENCE_STALE" in result["blockers"]
    assert "BROKER_STATUS_STALE" in result["blockers"]


@pytest.mark.parametrize(
    ("change", "blocker"),
    [
        (lambda data: data.update(calendar_evidence=None), "CALENDAR_EVIDENCE_MISSING"),
        (lambda data: data["calendar_evidence"].update(source_url="https://www.nasdaqtrader.com/Trader.aspx?id=Calendar"), "CALENDAR_SOURCE_UNVERIFIED"),
        (lambda data: data["calendar_evidence"].update(source_url=NASDAQ_CALENDAR.replace(".com/", ".com.evil.test/")), "CALENDAR_SOURCE_UNVERIFIED"),
        (lambda data: data["calendar_evidence"].update(source_url=NASDAQ_CALENDAR.replace("www.", "user@www.")), "CALENDAR_SOURCE_UNVERIFIED"),
        (lambda data: data["calendar_evidence"].update(source_url=NASDAQ_CALENDAR + "?market=other"), "CALENDAR_SOURCE_UNVERIFIED"),
        (lambda data: data["calendar_evidence"].update(session_kind="EARLY_CLOSE"), "CALENDAR_CONTRADICTION"),
        (lambda data: data["calendar_evidence"].update(session_date="2026-10-15"), "CALENDAR_DATE_MISMATCH"),
    ],
)
def test_calendar_must_be_current_official_and_noncontradictory(change, blocker):
    evidence = _evidence(datetime(2026, 10, 16, 16, 0, tzinfo=UTC))
    change(evidence)
    result = assess_us_equity_venue_state(**evidence)
    assert blocker in result["blockers"]
    assert result["ready_for_regular_order"] is False


def test_early_close_regular_then_after_regular():
    during = datetime(2026, 11, 27, 17, 30, tzinfo=UTC)  # 12:30 ET
    result = assess_us_equity_venue_state(**_evidence(during, session_kind="EARLY_CLOSE"))
    assert result["exchange_session"] == "REGULAR"
    assert result["regular_close_at_eastern"].endswith("13:00:00-05:00")
    after = datetime(2026, 11, 27, 18, 5, tzinfo=UTC)  # 13:05 ET
    result = assess_us_equity_venue_state(**_evidence(after, session_kind="EARLY_CLOSE"))
    assert result["exchange_session"] == "AFTER_REGULAR"
    assert "NOT_REGULAR_EXCHANGE_SESSION" in result["blockers"]


def test_holiday_and_unsupported_year_fail_closed():
    holiday = datetime(2026, 11, 26, 17, 0, tzinfo=UTC)
    result = assess_us_equity_venue_state(**_evidence(holiday, session_kind="CLOSED"))
    assert result["exchange_session"] == "CLOSED"
    assert result["ready_for_regular_order"] is False
    future = datetime(2027, 1, 4, 17, 0, tzinfo=UTC)
    result = assess_us_equity_venue_state(**_evidence(future))
    assert result["calendar_state"] == "UNKNOWN"
    assert "CALENDAR_YEAR_UNSUPPORTED" in result["blockers"]


@pytest.mark.parametrize(
    ("market", "calendar_state", "market_blocker"),
    [
        ("", "UNKNOWN", "MARKET_UNVERIFIED"),
        ("FIRST NORTH STOCKHOLM", "NOT_APPLICABLE", "UNSUPPORTED_MARKET"),
        ("NASDAQ FIRST NORTH STOCKHOLM", "NOT_APPLICABLE", "UNSUPPORTED_MARKET"),
    ],
)
def test_missing_or_non_us_market_is_not_mislabeled_as_unsupported_year(
    market, calendar_state, market_blocker
):
    evidence = _evidence(datetime(2026, 10, 16, 16, 0, tzinfo=UTC), market=market)
    result = assess_us_equity_venue_state(**evidence)
    assert result["calendar_state"] == calendar_state
    assert market_blocker in result["blockers"]
    assert "CALENDAR_YEAR_UNSUPPORTED" not in result["blockers"]
    assert result["exchange_session"] == "UNKNOWN"
    assert result["ready_for_regular_order"] is False


def test_dst_mismatch_week_uses_eastern_and_stockholm_clocks():
    now = datetime(2026, 10, 26, 14, 0, tzinfo=UTC)
    result = assess_us_equity_venue_state(**_evidence(now))
    assert result["as_of_eastern"].startswith("2026-10-26T10:00:00-04:00")
    assert result["as_of_stockholm"].startswith("2026-10-26T15:00:00+01:00")
    assert result["exchange_session"] == "REGULAR"


def test_side_scope_and_market_mismatches_block():
    now = datetime(2026, 10, 16, 16, 0, tzinfo=UTC)
    evidence = _evidence(now)
    evidence["broker_evidence"].update(tenant_session_id="tenant-b", buyable=False)
    evidence["halt_evidence"]["market"] = "NYSE"
    result = assess_us_equity_venue_state(**evidence)
    assert "BROKER_STATUS_SOURCE_OR_SCOPE_INVALID" in result["blockers"]
    assert "HALT_SOURCE_OR_SCOPE_INVALID" in result["blockers"]


def test_naive_time_is_rejected():
    evidence = _evidence(datetime(2026, 10, 16, 16, 0, tzinfo=UTC))
    evidence["now"] = datetime(2026, 10, 16, 16, 0)
    with pytest.raises(ValueError, match="timezone-aware"):
        assess_us_equity_venue_state(**evidence)


def _official_source(source_id, body, now):
    return {
        "source_id": source_id,
        "source_url": venue_state.OFFICIAL_URLS[source_id],
        "source_sha256": "a" * 64,
        "fetched_at": now.isoformat(),
        "http_last_modified": None,
        "body": body.encode(),
        "error": None,
    }


def _nasdaq_calendar_html():
    header = "<table><thead><tr><th>Holiday</th><th>Date</th><th>Market Status</th></tr></thead>"
    rows = "".join(
        f"<tr><td>Holiday</td><td>{day}, 2026</td><td>Closed</td></tr>"
        for day in ("January 1", "January 19", "February 16", "April 3", "May 25",
                    "June 19", "July 3", "September 7", "November 26", "December 25")
    )
    return (
        header + "<tbody>" + rows
        + "<tr><td>Early Close</td><td>November 27, 2026</td><td>1:00 p.m.</td></tr>"
        + "<tr><td>Early Close</td><td>December 24, 2026</td><td>1:00 p.m.</td></tr></tbody></table>"
        + header + "<tr><td>Holiday</td><td>January 1, 2027</td><td>Closed</td></tr></table>"
    )


def _nyse_calendar_html():
    days = (
        "Thursday, January 1", "Monday, January 19", "Monday, February 16", "Friday, April 3",
        "Monday, May 25", "Friday, June 19", "Friday, July 3 (Independence Day observed)",
        "Monday, September 7", "Thursday, November 26<sup>6</sup>", "Friday, December 25<sup>7</sup>",
    )
    return (
        "<table><tr><th><p><span>Holiday</span><sup><span>1</span></sup></p></th>"
        "<th>2026</th><th>2027</th></tr>"
        + "".join(f"<tr><th>Holiday</th><td>{day}</td><td>Other year</td></tr>" for day in days)
        + "</table>"
        + "<p>Each market will close early at 1:00 p.m. on Friday, November 27, 2026"
        + " and Thursday, December 24, 2026.</p>"
    )


def _official_bodies(now):
    footer = now.astimezone(ZoneInfo("America/New_York")).strftime("%m%d%Y%H:%M")
    nasdaq = "\n".join([
        "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares",
        "AAPL|Apple Inc. - Common Stock|Q|N|N|40|N|N",
        "CRWD|CrowdStrike Holdings, Inc. - Class A Common Stock|Q|N|N|40|N|N",
        "ZJZZT|NASDAQ TEST STOCK|Q|Y|N|100|N|N",
        f"File Creation Time: {footer}|||||||",
    ])
    other = "\n".join([
        "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol",
        "BLK|BlackRock, Inc. Common Stock|N|BLK|N|40|N|BLK",
        "CECO|CECO Environmental Corp.|F|CECO|N|100|N|CECO",
        "JBL|Jabil Inc. Common Stock|N|JBL|N|100|N|JBL",
        "AAC.W|Example warrant|A|AAC.WS|N|100|N|AAC+",
        "ZZZTA|TXSE Test Stk 1 Common Stock|F|ZZZTA|N|10|Y|ZZZTA",
        f"File Creation Time: {footer}||||||",
    ])
    rss = (
        "<rss version='2.0'><channel><title>Nasdaq Trade Halts</title>"
        f"<pubDate>{now.strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate>"
        "<item><title>Other symbol</title><IssueSymbol>OTHER</IssueSymbol></item>"
        "</channel></rss>"
    )
    return {"NASDAQ_CALENDAR": _nasdaq_calendar_html(),
            "NYSE_CALENDAR": _nyse_calendar_html(),
            "NASDAQ_LISTED": nasdaq, "OTHER_LISTED": other,
            "NASDAQ_HALT_RSS": rss}


def test_official_adapter_binds_calendar_and_exact_listing_but_not_rss_negative(monkeypatch):
    now = datetime(2026, 10, 19, 16, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    official = venue_state.fetch_official_us_venue_evidence(now=now, symbol="CRWD", market="NASDAQ")
    assert official["calendar_evidence"]["session_kind"] == "FULL_SESSION"
    assert official["listing_evidence"]["state"] == "EXACT_LISTED"
    assert official["listing_evidence"]["generation_timezone_verified"] is False
    assert official["halt_rss_diagnostic"]["publication_at"] == now.isoformat()
    assert official["halt_rss_diagnostic"]["matching_items"] == 0
    assert official["halt_rss_diagnostic"]["complete"] is False
    assert official["halt_evidence"] is None  # A prior-day active halt may be omitted.
    assert {row["source_id"] for row in official["official_sources"]} == set(bodies) - {"NYSE_CALENDAR"}


def test_listing_parser_rejects_duplicate_cross_file_ambiguous_and_alias(monkeypatch):
    now = datetime(2026, 10, 19, 16, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    assert venue_state.fetch_official_us_venue_evidence(now=now, symbol="AAC+", market="NYSE")["listing_evidence"]["state"] == "UNKNOWN"
    assert venue_state.fetch_official_us_venue_evidence(now=now, symbol="AAC.W", market="NYSE")["listing_evidence"]["state"] == "UNKNOWN"
    bodies["OTHER_LISTED"] = bodies["OTHER_LISTED"].replace("BLK|BlackRock", "CRWD|BlackRock")
    assert venue_state.fetch_official_us_venue_evidence(now=now, symbol="CRWD", market="NASDAQ")["listing_evidence"]["state"] == "UNKNOWN"
    bodies["OTHER_LISTED"] = bodies["OTHER_LISTED"].replace("CRWD|BlackRock", "BLK|BlackRock")
    bodies["NASDAQ_LISTED"] = bodies["NASDAQ_LISTED"].replace("ZJZZT|NASDAQ", "CRWD|NASDAQ")
    assert venue_state.fetch_official_us_venue_evidence(now=now, symbol="CRWD", market="NASDAQ")["listing_evidence"]["error"] == "OFFICIAL_LISTING_SOURCE_INCOMPLETE"


def test_unrelated_unknown_otherlisted_code_preserves_exact_known_listing(monkeypatch):
    now = datetime(2026, 10, 19, 16, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    apple = venue_state.fetch_official_us_venue_evidence(now=now, symbol="AAPL", market="NASDAQ")
    jabil = venue_state.fetch_official_us_venue_evidence(now=now, symbol="JBL", market="NYSE")
    unknown = venue_state.fetch_official_us_venue_evidence(now=now, symbol="CECO", market="NYSE")
    assert apple["listing_evidence"]["state"] == "EXACT_LISTED"
    assert jabil["listing_evidence"]["state"] == "EXACT_LISTED"
    assert unknown["listing_evidence"]["state"] == "UNKNOWN"
    assert unknown["listing_evidence"]["matched_market"] is None
    assert all(item["halt_evidence"] is None for item in (apple, jabil, unknown))

    # The unverified-code row remains present for cross-file conflict checks.
    bodies["OTHER_LISTED"] = bodies["OTHER_LISTED"].replace("CECO|CECO", "AAPL|CECO")
    conflicted = venue_state.fetch_official_us_venue_evidence(now=now, symbol="AAPL", market="NASDAQ")
    assert conflicted["listing_evidence"]["state"] == "UNKNOWN"
    assert conflicted["listing_evidence"]["error"] == "OFFICIAL_LISTING_MISSING_AMBIGUOUS_OR_DIFFERENT_MARKET"
    bodies["OTHER_LISTED"] = _official_bodies(now)["OTHER_LISTED"].replace("JBL|Jabil", "CECO|Jabil")
    duplicate = venue_state.fetch_official_us_venue_evidence(now=now, symbol="AAPL", market="NASDAQ")
    assert duplicate["listing_evidence"]["state"] == "UNKNOWN"
    assert duplicate["listing_evidence"]["error"] == "OFFICIAL_LISTING_SOURCE_INCOMPLETE"


def test_stale_listing_footer_or_undated_halt_feed_fail_closed(monkeypatch):
    now = datetime(2026, 10, 19, 16, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    bodies["NASDAQ_LISTED"] = bodies["NASDAQ_LISTED"].replace("10192026", "10182026")
    bodies["NASDAQ_HALT_RSS"] = bodies["NASDAQ_HALT_RSS"].replace(
        f"<pubDate>{now.strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate>", "")
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    official = venue_state.fetch_official_us_venue_evidence(now=now, symbol="CRWD", market="NASDAQ")
    assert official["listing_evidence"]["state"] == "UNKNOWN"
    assert official["halt_rss_diagnostic"]["error"] == "OFFICIAL_HALT_FEED_TIME_MISSING"
    assert official["halt_evidence"] is None


def test_nasdaq_calendar_schedule_contradiction_fails_closed(monkeypatch):
    now = datetime(2026, 10, 19, 16, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    bodies["NASDAQ_CALENDAR"] = bodies["NASDAQ_CALENDAR"].replace("November 27, 2026", "November 28, 2026")
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    official = venue_state.fetch_official_us_venue_evidence(now=now, symbol="CRWD", market="NASDAQ")
    assert official["calendar_evidence"] is None


def test_nyse_calendar_requires_year_header_and_same_paragraph_early_close(monkeypatch):
    now = datetime(2026, 10, 19, 16, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    valid = venue_state.fetch_official_us_venue_evidence(now=now, symbol="BLK", market="NYSE")
    assert valid["calendar_evidence"]["session_kind"] == "FULL_SESSION"
    assert valid["listing_evidence"]["state"] == "EXACT_LISTED"
    bodies["NYSE_CALENDAR"] = bodies["NYSE_CALENDAR"].replace("<th>2026</th>", "<th>2027</th>")
    assert venue_state.fetch_official_us_venue_evidence(now=now, symbol="BLK", market="NYSE")["calendar_evidence"] is None
    bodies["NYSE_CALENDAR"] = _nyse_calendar_html().replace(
        "<p>Each market will close early at 1:00 p.m. on Friday, November 27, 2026 and Thursday, December 24, 2026.</p>",
        "<p>Each market will close early on Friday, November 27, 2026 and Thursday, December 24, 2026.</p><p>Options close at 1:00 p.m.</p>",
    )
    assert venue_state.fetch_official_us_venue_evidence(now=now, symbol="BLK", market="NYSE")["calendar_evidence"] is None


def test_duplicate_nasdaq_calendar_date_fails_closed(monkeypatch):
    now = datetime(2026, 10, 19, 16, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    bodies["NASDAQ_CALENDAR"] = bodies["NASDAQ_CALENDAR"].replace(
        "</tbody>", "<tr><td>Early Close</td><td>November 27, 2026</td><td>1:00 p.m.</td></tr></tbody>"
    )
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    assert venue_state.fetch_official_us_venue_evidence(now=now, symbol="CRWD", market="NASDAQ")["calendar_evidence"] is None


@pytest.mark.parametrize("market", ["NASDAQ", "NYSE"])
@pytest.mark.parametrize("month,day,kind", [
    (7, 3, "CLOSED"), (11, 27, "EARLY_CLOSE"), (12, 14, "FULL_SESSION"), (12, 24, "EARLY_CLOSE"),
])
def test_exchange_holiday_tables_drive_session_but_not_order_readiness(monkeypatch, market, month, day, kind):
    now = datetime(2026, month, day, 19, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    bodies["NYSE_CALENDAR"] = bodies["NYSE_CALENDAR"].replace(
        "1:00 p.m. on", "1:00 p.m. (1:15 p.m. for eligible options) on"
    )
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    symbol = "CRWD" if market == "NASDAQ" else "BLK"
    official = venue_state.fetch_official_us_venue_evidence(now=now, symbol=symbol, market=market)
    result = assess_us_equity_venue_state(
        now=now, tenant_session_id="tenant", account_id="account", orderbook_id="book",
        symbol=symbol, market=market, side="BUY", broker_evidence=None,
        calendar_evidence=official["calendar_evidence"], halt_evidence=official["halt_evidence"],
    )
    assert result["calendar_state"] == kind
    assert result["exchange_session"] == {
        "FULL_SESSION": "REGULAR", "EARLY_CLOSE": "AFTER_REGULAR", "CLOSED": "CLOSED"
    }[kind]
    assert result["ready_for_regular_order"] is False
    assert {"BROKER_STATUS_MISSING", "HALT_EVIDENCE_MISSING"} <= set(result["blockers"])


@pytest.mark.parametrize("market,original,replacement,reason", [
    ("NASDAQ", "1:00 p.m.", "11:00 p.m.", "STATUS_UNRECOGNIZED"),
    ("NASDAQ", "Market Status", "Nordic Status", "YEAR_TABLE_UNVERIFIED"),
    ("NASDAQ", "May 25, 2026", "untrusted error text", "DATE_INVALID"),
    ("NYSE", "Friday, July 3", "Thursday, July 3", "WEEKDAY_MISMATCH"),
    ("NYSE", "1:00 p.m.", "11:00 p.m.", "EARLY_CLOSE_UNVERIFIED"),
    ("NYSE", "<th>2027</th>", "<th>2026</th>", "YEAR_COLUMN_UNVERIFIED"),
])
def test_calendar_validation_diagnostic_keeps_fetch_and_parse_separate(
    monkeypatch, market, original, replacement, reason
):
    now = datetime(2026, 12, 14, 17, tzinfo=UTC)
    bodies = _official_bodies(now)
    key = f"{market}_CALENDAR"
    bodies[key] = bodies[key].replace(original, replacement)
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    result = venue_state.fetch_official_us_venue_evidence(now=now, symbol="CRWD", market=market)
    assert result["calendar_evidence"] is None
    diagnostic = next(row for row in result["official_sources"] if row["source_id"] == key)
    assert diagnostic["error"] is None
    assert diagnostic["validation_error"] == "OFFICIAL_CALENDAR_" + reason


def test_calendar_transport_rejects_redirect_without_disclosing_target(monkeypatch):
    from urllib.error import HTTPError

    class Opener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 302, "private redirect detail", {}, None)

    monkeypatch.setattr(venue_state, "_SOURCE_CACHE", {})
    monkeypatch.setattr(venue_state, "build_opener", lambda *_args: Opener())
    result = venue_state._fetch_official_source("NASDAQ_CALENDAR", datetime.now(UTC))
    assert result["error"] == "OFFICIAL_REDIRECT_REJECTED"
    assert result["body"] is None
    assert "private redirect detail" not in str(result)


def test_halt_match_is_alert_only_even_with_feed_time(monkeypatch):
    now = datetime(2026, 10, 19, 16, 0, tzinfo=UTC)
    bodies = _official_bodies(now)
    bodies["NASDAQ_HALT_RSS"] = bodies["NASDAQ_HALT_RSS"].replace("OTHER", "CRWD")
    monkeypatch.setattr(venue_state, "_fetch_official_source",
                        lambda source_id, when: _official_source(source_id, bodies[source_id], when))
    official = venue_state.fetch_official_us_venue_evidence(now=now, symbol="CRWD", market="NASDAQ")
    assert official["halt_rss_diagnostic"]["matching_items"] == 1
    assert official["halt_evidence"] is None


def test_official_transport_serializes_and_caches_same_rss_source(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from email.message import Message
    from time import sleep

    now = datetime.now(UTC)
    calls = []
    headers = Message()
    headers["Content-Type"] = "text/xml"

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def geturl(self):
            return venue_state.OFFICIAL_URLS["NASDAQ_HALT_RSS"]

        def read(self, _limit):
            return b"<rss/>"

        @property
        def headers(self):
            return headers

    class Opener:
        def open(self, _request, timeout):
            assert timeout == 4
            calls.append(1)
            sleep(0.04)
            return Response()

    monkeypatch.setattr(venue_state, "_SOURCE_CACHE", {})
    monkeypatch.setattr(venue_state, "build_opener", lambda *_args: Opener())
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: venue_state._fetch_official_source("NASDAQ_HALT_RSS", now), range(6)))
    assert len(calls) == 1
    assert {row["source_sha256"] for row in results} == {venue_state.sha256(b"<rss/>").hexdigest()}
    assert all(row["error"] is None for row in results)


@pytest.mark.parametrize("content_type,body,effective_url,error", [
    ("text/html", b"<rss/>", "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts", "OFFICIAL_CONTENT_TYPE_INVALID"),
    ("text/xml", b"x" * 1_000_001, "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts", "OFFICIAL_BODY_EMPTY_OR_OVERSIZE"),
    ("text/xml", b"<rss/>", "https://evil.example/rss.aspx?feed=tradehalts", "OFFICIAL_RESPONSE_URL_OR_STATUS_INVALID"),
])
def test_official_transport_rejects_wrong_type_oversize_or_redirect(monkeypatch, content_type, body, effective_url, error):
    from email.message import Message

    headers = Message()
    headers["Content-Type"] = content_type

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def geturl(self):
            return effective_url

        def read(self, _limit):
            return body

        @property
        def headers(self):
            return headers

    class Opener:
        def open(self, _request, timeout):
            assert timeout == 4
            return Response()

    monkeypatch.setattr(venue_state, "_SOURCE_CACHE", {})
    monkeypatch.setattr(venue_state, "build_opener", lambda *_args: Opener())
    fetched = venue_state._fetch_official_source("NASDAQ_HALT_RSS", datetime.now(UTC))
    assert fetched["error"] == error
    assert fetched["body"] is None
