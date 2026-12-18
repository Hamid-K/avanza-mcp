"""Historical daily observations only. No price targets, orders or execution inference."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Context, Decimal, localcontext
import re
from typing import Any

from avanza_mcp.review_contract import digest, exact_scope, instant, require, text
from avanza_mcp.venue_state import NEW_YORK, SUPPORTED_MARKETS, _exchange_session, _expected_calendar_kind


_Row = dict[str, Any]
_SCOPE = ("tenant_session_id", "account_id", "orderbook_id", "sale_id")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _decimal(value: Any, *, recorded: bool = False) -> Decimal:
    # The chart adapter emits JSON numbers. Use their decimal spelling, not
    # the binary floating-point value. Recorded decisions must be strings.
    if not recorded and type(value) in (int, float):
        value = str(value)
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,18})?", value),
            "INVALID_PATH_DECIMAL")
    number = Decimal(value)
    require(number > 0, "INVALID_PATH_DECIMAL")
    return number


def _render(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _at(value: Any) -> datetime:
    # datetime.fromisoformat silently truncates extra fractional digits.
    require(isinstance(value, str) and not value.endswith("-00:00") and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-5][0-9])",
        value,
    ), "AMBIGUOUS_TIMESTAMP")
    return instant(value, "timestamp")


def _label(value: Any) -> date:
    # A provider date label denotes a session, NOT the time of its low.
    if type(value) is int:
        stamp = _EPOCH + timedelta(milliseconds=value)
    else:
        stamp = _at(value)
    require(stamp.time() == time.min, "AMBIGUOUS_BAR_TIMESTAMP")
    return stamp.date()


def _scope(row: _Row, request: _Row, *, required: bool = False) -> None:
    require(isinstance(row, dict), "INVALID_PATH_ROW")
    for key in _SCOPE:
        if required or key in row:
            require(row.get(key) == request[key], "PATH_SCOPE_MISMATCH")
    if "market" in row:
        require(row["market"] == request["market"], "PATH_SCOPE_MISMATCH")


def _canonical(payload: _Row, *collections: str) -> _Row:
    # Stable validation order even when more than one row is invalid.
    canonical = payload.copy()
    for key in collections:
        if isinstance(payload.get(key), list):
            canonical[key] = sorted(payload[key], key=digest)
    return canonical


@dataclass(frozen=True, slots=True)
class _Bar:
    opened: datetime
    closed: datetime
    low: Decimal
    close: Decimal

    def window(self) -> _Row:
        return {"date": self.opened.date().isoformat(), "open_at": self.opened.isoformat(),
                "close_at": self.closed.isoformat()}


def _sessions(sold: datetime, through: datetime, blockers: set[str]) -> dict[date, tuple[datetime, datetime]]:
    day = sold.astimezone(NEW_YORK).date()
    end = through.astimezone(NEW_YORK).date()
    sessions = {}
    while day <= end:
        kind = _expected_calendar_kind(day)
        require(kind is not None, "UNSUPPORTED_CALENDAR_YEAR")
        _, opened, closed = _exchange_session(datetime.combine(day, time.min, NEW_YORK), kind)
        if opened is not None and closed is not None:
            if opened <= sold < closed:
                blockers.add("SALE_SESSION_AMBIGUOUS")
            elif sold < opened and closed <= through:
                sessions[day] = (opened.astimezone(UTC), closed.astimezone(UTC))
        day += timedelta(days=1)
    if not sessions:
        blockers.add("NO_COMPLETE_POST_SALE_SESSION")
    return sessions


def _source(chart: _Row, request: _Row, through: datetime, as_of: datetime, blockers: set[str]) -> datetime:
    source = request.get("chart_source")
    require(isinstance(source, dict) and source.get("tool") == "avanza_instrument_chart", "CHART_SOURCE_UNKNOWN")
    _scope(source, request)
    require(source.get("tenant_session_id") == request["tenant_session_id"]
            and source.get("orderbook_id") == chart.get("orderbook_id") == request["orderbook_id"],
            "PATH_SCOPE_MISMATCH")
    observed = _at(source.get("observed_at"))
    require(through <= observed <= as_of, "CHART_OBSERVATION_OUT_OF_RANGE")
    for field, expected in (("adjustment", "UNADJUSTED"), ("session", "REGULAR"), ("timestamp_basis", "UTC_DATE")):
        value = source.get(field)
        if value in (None, "UNKNOWN"):
            blockers.add(f"CHART_{field.upper()}_UNKNOWN")
        else:
            require(value == expected, f"UNSUPPORTED_CHART_{field.upper()}")
        if field in chart:
            require(chart[field] == expected, f"UNSUPPORTED_CHART_{field.upper()}")
    if source.get("currency_verified") is False:
        blockers.add("CHART_CURRENCY_UNVERIFIED")
    if source.get("complete") is not True or chart.get("complete", True) is not True or source.get("truncated"):
        blockers.add("CHART_COMPLETENESS_UNPROVEN")
    return observed


def _bars(chart: _Row, request: _Row, sold: datetime, observed: datetime, through: datetime,
          sessions: dict[date, tuple[datetime, datetime]], blockers: set[str], gaps: list[str]) -> list[_Bar]:
    _scope(chart, request)
    require(chart.get("requested_resolution") == chart.get("resolution") == "DAY" and not chart.get("warnings"),
            "UNSUPPORTED_CHART_RESOLUTION")
    points = chart.get("points")
    require(isinstance(points, list) and not chart.get("points_omitted"), "CHART_POINTS_UNAVAILABLE")
    if (type(chart.get("point_count")) is not int or chart["point_count"] != len(points)
            or type(chart.get("returned_point_count", len(points))) is not int
            or chart.get("returned_point_count", len(points)) != len(points) or chart.get("truncated")):
        blockers.add("CHART_TRUNCATED")
    bounds = []
    for key in ("from", "to"):
        value = chart.get(key)
        if value is None:
            blockers.add("CHART_RANGE_UNKNOWN")
        elif isinstance(value, str) and len(value) == 10:
            bounds.append(date.fromisoformat(value))
        else:
            bounds.append(_label(value))
    if len(bounds) == 2:
        require(bounds[0] <= bounds[1], "INVALID_CHART_RANGE")
        if sessions and (bounds[0] > min(sessions) or bounds[1] < max(sessions)):
            blockers.add("CHART_RANGE_INCOMPLETE")

    sale_day = sold.astimezone(NEW_YORK).date()
    horizon_day = through.astimezone(NEW_YORK).date()
    observed_day = observed.astimezone(NEW_YORK).date()
    seen = set()
    bars = {}
    for point in points:
        _scope(point, request)
        day = _label(point.get("timestamp"))
        require(day.isoformat() == point.get("date"), "AMBIGUOUS_BAR_TIMESTAMP")
        require(day not in seen, "DUPLICATE_CHART_SESSION")
        seen.add(day)
        require(day <= observed_day, "FUTURE_CHART_BAR")
        if len(bounds) == 2:
            require(bounds[0] <= day <= bounds[1], "INVALID_CHART_RANGE")
        if day > horizon_day or day < sale_day:
            continue
        kind = _expected_calendar_kind(day)
        require(kind != "CLOSED", "NON_SESSION_BAR")
        if day not in sessions:
            if day == horizon_day:
                _, _, end = _exchange_session(datetime.combine(day, time.min, NEW_YORK), kind)
                if end is not None and end > through:
                    blockers.add("INCOMPLETE_CHART_BAR")
            continue
        require(point.get("complete", True) is True and point.get("session", "REGULAR") == "REGULAR"
                and point.get("adjustment", "UNADJUSTED") == "UNADJUSTED"
                and point.get("resolution", "DAY") == "DAY" and point.get("timestamp_basis", "UTC_DATE") == "UTC_DATE",
                "UNSUPPORTED_CHART_BAR")
        opening, high, low, close = (_decimal(point.get(field)) for field in ("open", "high", "low", "close"))
        require(low <= opening <= high and low <= close <= high, "INVALID_OHLC")
        bars[day] = _Bar(*sessions[day], low, close)
    gaps.extend(day.isoformat() for day in sessions if day not in bars)
    if gaps:
        blockers.add("MISSING_CHART_SESSIONS")
    return [bars[day] for day in sessions if day in bars]


def _recorded_stages(request: _Row) -> dict[str, Decimal]:
    stages = request.get("stages")
    require(isinstance(stages, list) and stages, "RECORDED_STAGES_REQUIRED")
    result = {}
    for stage in stages:
        _scope(stage, request)
        name = text(stage.get("stage_id"), "stage_id")
        require("*" not in name and name not in result, "AMBIGUOUS_STAGE")
        drop = _decimal(stage.get("threshold_drop_percent"), recorded=True)
        require(drop < 100, "INVALID_RECORDED_DROP")
        result[name] = drop
    return result


def _matches(request: _Row, sold: datetime, through: datetime, as_of: datetime) -> tuple[dict[str, _Row], bool]:
    history = request.get("evidence_coverage")
    complete = False
    if history is not None:
        _scope(history, request, required=True)
        complete = ("evidence" in request and not history.get("truncated") and history.get("fills_complete") is True
                    and history.get("active_history_complete") is True
                    and _at(history.get("from")) <= sold < through <= _at(history.get("through"))
                    <= _at(history.get("observed_at")) <= as_of)
        require(complete, "INCOMPLETE_COVERAGE_EVIDENCE")
    rows = request.get("evidence", [])
    require(isinstance(rows, list), "INVALID_COVERAGE_EVIDENCE")
    allocations = {}
    for stage in request["stages"]:
        if "allocation_id" in stage:
            allocation = text(stage["allocation_id"], "allocation_id")
            require("*" not in allocation and allocation not in allocations, "AMBIGUOUS_ALLOCATION")
            allocations[allocation] = stage["stage_id"]
    matches = {}
    seen = set()
    for row in rows:
        _scope(row, request, required=True)
        stage = text(row.get("stage_id"), "stage_id")
        allocation = text(row.get("allocation_id"), "allocation_id")
        require(allocations.get(allocation) == stage and row.get("side") == "BUY", "UNPROVEN_LOT_ALLOCATION")
        identity = text(row.get("evidence_id"), "evidence_id")
        require("*" not in identity and identity not in seen and stage not in matches, "AMBIGUOUS_COVERAGE_EVIDENCE")
        seen.add(identity)
        at = _at(row.get("at"))
        if row.get("kind") == "FILL":
            require(row.get("tool") == "avanza_transactions" and row.get("status", "FILLED") == "FILLED"
                    and sold < at <= through, "INVALID_FILL_EVIDENCE")
        else:
            require(row.get("kind") == "ACTIVE" and row.get("tool") == "avanza_open_orders"
                    and row.get("continuous") is True and row.get("status", "ACTIVE") == "ACTIVE"
                    and sold < _at(row.get("valid_from")) < _at(row.get("valid_through")) <= at <= as_of,
                    "INVALID_ACTIVE_EVIDENCE")
        matches[stage] = row
    return matches, complete


def _coverage(stage: _Row, bar: _Bar, match: _Row | None, complete: bool, blockers: set[str]) -> None:
    if match is not None:
        if match["kind"] == "FILL":
            at = _at(match["at"])
            if at <= bar.opened:
                stage.update(coverage="FILLED_BEFORE_WINDOW", evidence_id=match["evidence_id"])
                return
            if at <= bar.closed:
                blockers.add("INTRABAR_FILL_AMBIGUOUS")
                return
            stage["subsequent_fill_id"] = match["evidence_id"]
        elif _at(match["valid_from"]) <= bar.opened and _at(match["valid_through"]) >= bar.closed:
            stage.update(coverage="ACTIVE_THROUGH_WINDOW", evidence_id=match["evidence_id"])
            return
        elif _at(match["valid_from"]) <= bar.closed and _at(match["valid_through"]) >= bar.opened:
            blockers.add("PARTIAL_ACTIVE_WINDOW")
            return
    if complete:
        stage["coverage"] = "UNSERVED"
        blockers.add("UNSERVED_CROSSING")
    else:
        blockers.add("CROSSING_COVERAGE_UNKNOWN")


def _observe(chart: _Row, request: _Row, as_of: datetime, result: _Row, blockers: set[str]) -> None:
    exact_scope(request)
    for key in ("orderbook_id", "sale_id"):
        require("*" not in text(request.get(key), key), "INVALID_PATH_SCOPE")
    require(isinstance(request.get("market"), str) and request["market"] in SUPPORTED_MARKETS, "UNSUPPORTED_MARKET")
    sold, through = _at(request.get("sold_at")), _at(request.get("through"))
    require(sold < through <= as_of, "INVALID_PATH_HORIZON")
    sale = _decimal(request.get("sale_price"), recorded=True)
    thresholds = _recorded_stages(request)
    observed = _source(chart, request, through, as_of, blockers)
    result["provenance"].update(tool="avanza_instrument_chart", market=request["market"],
                                observed_at=observed.isoformat(), through=through.isoformat(), sold_at=sold.isoformat())
    sessions = _sessions(sold, through, blockers)
    bars = _bars(chart, request, sold, observed, through, sessions, blockers, result["gaps"])
    verified = not blockers
    result["observations_verified"] = verified
    if bars:
        lowest = min(bars, key=lambda bar: bar.low)
        last = bars[-1]
        result["post_sale_low"] = {**lowest.window(), "low": _render(lowest.low)}
        result["last_complete_bar"] = {**last.window(), "low": _render(last.low), "close": _render(last.close)}
        # Sale-relative, not peak-to-trough. Rounding is display-only.
        drawdown = max(Decimal(0), (sale - lowest.low) * 100 / sale)
        result["max_drawdown_percent"] = _render(drawdown.quantize(Decimal("0.000000000001")))
        alarm = next((bar for bar in bars if (sale - bar.low) * 100 >= sale * 8), None)
        result["first_8pct_review_alarm"] = {
            "review_alarm_only": True, "creates_order_stage": False,
            "crossed": bool(alarm) if verified else None,
            "first_crossing": alarm.window() if verified and alarm else None,
        }

    try:
        matches, complete = _matches(request, sold, through, as_of)
    except (ValueError, OverflowError) as exc:
        blockers.add(_code(exc))
        matches, complete = {}, False
    recorded = {stage["stage_id"]: stage for stage in request["stages"]}
    for name, drop in sorted(thresholds.items()):
        stage = {"stage_id": name, "threshold_drop_percent": _render(drop), "first_crossing": None,
                 "first_observed_crossing": None, "rebound": None, "coverage": "UNVERIFIED", "evidence_id": None}
        if "allocation_id" in recorded[name]:
            stage["allocation_id"] = recorded[name]["allocation_id"]
        if "allocated_quantity" in recorded[name]:
            stage["allocated_quantity"] = recorded[name]["allocated_quantity"]
        result["stages"].append(stage)
        # Compare exact products; never round a level into a crossing or
        # publish a computed order price. A rebound needs a strictly later bar.
        recorded_drop = sale * drop
        first = None
        for bar in bars:
            if first is None:
                if (sale - bar.low) * 100 >= recorded_drop:
                    first = bar
                    stage["first_observed_crossing"] = bar.window()
            elif (sale - bar.close) * 100 < recorded_drop:
                stage["rebound"] = {**bar.window(), "close": _render(bar.close)}
                break
        if verified:
            if first is None:
                stage["coverage"] = "NO_CROSSING"
            else:
                stage["first_crossing"] = first.window()
                _coverage(stage, first, matches.get(name), complete, blockers)


def _code(error: ValueError | OverflowError) -> str:
    message = str(error)
    return message if re.fullmatch(r"[A-Z_]+", message) else "INVALID_PATH_INPUT"


def review_price_path(chart: dict, request: dict, *, as_of: datetime) -> dict:
    """Review a DAY chart against pre-recorded sale stages; never infer a fill.

    `through` is the inclusive observation horizon, distinct from the evaluation
    clock. Input provenance and coverage attestations come from the caller, not
    from the mere presence of chart points. With incomplete provenance, observed
    windows are diagnostic only and never establish first crossing or service.
    """
    blockers: set[str] = set()
    result: _Row = {"trade_authority": False, "broker_mutation": False, "observations_verified": False,
                    "post_sale_low": None, "max_drawdown_percent": None, "last_complete_bar": None,
                    "stages": [], "gaps": [], "provenance": {}}
    try:
        require(isinstance(as_of, datetime) and as_of.utcoffset() is not None, "INVALID_EVALUATION_CLOCK")
        require(isinstance(chart, dict) and isinstance(request, dict), "INVALID_PATH_INPUT")
        as_of = as_of.astimezone(UTC)
        chart = _canonical(chart, "points")
        request = _canonical(request, "stages", "evidence")
        result["provenance"] = {"as_of": as_of.isoformat(), "chart_digest": digest(chart),
                                "request_digest": digest(request)}
        # At most 36 digits per operand. Isolate products and display rounding
        # from a caller's decimal precision, rounding mode and traps.
        with localcontext(Context(prec=80)):
            _observe(chart, request, as_of, result, blockers)
    except (ValueError, OverflowError) as exc:
        blockers.add(_code(exc))
    result["blockers"] = sorted(blockers)
    result["status"] = "BLOCKED" if blockers else "OBSERVED"
    result["digest"] = digest(result)
    return result
