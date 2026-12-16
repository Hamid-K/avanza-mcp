"""Read-only account performance and transaction-cost attribution helpers."""

from __future__ import annotations

import bisect
import json
import math
from collections import Counter, defaultdict
from datetime import date
from typing import Any

from avanza_mcp.native_identity import native_account_id, native_id


_TRADE_TYPES = {"BUY", "SELL"}
_CASH_TYPES = {"DEPOSIT", "WITHDRAW", "DIVIDEND", "UNKNOWN"}


def native_cost_collection(
    payload: Any, *, limit: int, account_id: str, types: list[str], start: date, end: date,
) -> tuple[list[dict[str, Any]], str | None]:
    """Read the login-wide native collection before any permissive display normalization."""
    first_date = None
    if isinstance(payload, dict):
        if (payload.get("error") or payload.get("errors")
                or ("transactions" in payload) == ("items" in payload)):
            raise ValueError("Unavailable or ambiguous native transaction collection.")
        rows = payload.get("transactions", payload.get("items"))
        first_date = payload.get("firstTransactionDate")
        if (any(payload.get(flag, False) is not False for flag in ("hasMore", "truncated", "truncation_risk", "partial"))
                or payload.get("complete", True) is not True or payload.get("nextCursor") or payload.get("nextPage")):
            raise ValueError("Incomplete native transaction history.")
        if "transactionsFilter" in payload:
            scope = payload["transactionsFilter"]
            if (not isinstance(scope, dict) or scope.get("accountIds") not in (None, [account_id])
                    or scope.get("isin") is not None
                    or scope.get("dateRange") != {"from": start.isoformat(), "to": end.isoformat()}
                    or not isinstance(scope.get("transactionTypes"), list)
                    or not all(isinstance(kind, str) for kind in scope["transactionTypes"])
                    or sorted(scope["transactionTypes"]) != sorted(types)):
                raise ValueError("Broker transaction filter does not match the attribution request.")
        for key in ("totalCount", "totalElements", "transactionsAfterFiltering"):
            if key in payload and (type(payload[key]) is not int or not isinstance(rows, list)
                                   or payload[key] != len(rows)):
                raise ValueError("Incomplete native transaction count.")
    else:
        rows = payload
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Native transaction rows unavailable or malformed.")
    if len(rows) >= limit:
        raise ValueError("Native transaction history reached the safety cap; attribution is incomplete.")
    return rows, first_date


def _unique_bookings(
    rows: list[dict[str, Any]], account_id: str, expected_types: set[str], seen: dict[str, dict[str, Any]],
    first_date: str, last_date: str,
) -> tuple[int, list[dict[str, Any]]]:
    """IDs belong to accounts, not display rows. The native endpoint spans the login."""
    if not account_id:
        raise ValueError("Cost attribution requires an exact account ID.")
    unique = []
    scoped_count = 0
    for row in rows:
        if native_account_id(row) != account_id:
            continue
        # The provider's booking window can include earlier or later trade dates.
        if not first_date <= _trade_date(row) <= last_date:
            continue
        scoped_count += 1
        identifier = native_id("transaction ID", row.get("transactionId"), row.get("id"))
        if (any(key in row and row[key] is not False for key in ("cancelled", "canceled", "isCancelled", "isCanceled"))
                or row.get("cancelDate")):
            raise ValueError("Cancelled or ambiguous transaction in cost attribution.")
        if row.get("type") not in expected_types:
            raise ValueError("Unexpected transaction type in cost attribution.")
        status = str(row.get("status") or "").upper()
        if status not in {"", "FILLED", "EXECUTED", "SETTLED", "BOOKED", "COMPLETED"}:
            raise ValueError("Unconfirmed or cancelled transaction status in cost attribution.")
        if "intraday" in row and type(row["intraday"]) is not bool:
            raise ValueError("Ambiguous native intraday flag.")
        if not status and "intraday" not in row:
            raise ValueError("Transaction lacks evidence of booking or provisional status.")
        if identifier in seen:
            # Dict equality equates JSON true with the amount 1. Compare typed
            # native evidence only on collisions; never serialize for display.
            if (json.dumps(row, sort_keys=True, allow_nan=False)
                    != json.dumps(seen[identifier], sort_keys=True, allow_nan=False)):
                raise ValueError("Conflicting native rows for the same transaction ID.")
            continue
        seen[identifier] = row
        unique.append(row)
    return scoped_count, unique


def _provisional(row: dict[str, Any]) -> bool:
    identifier = row.get("transactionId") or row.get("id")
    return row.get("intraday") is True or str(identifier).lower().startswith("intra-day-")


def _money(row: dict[str, Any], field: str) -> tuple[float | None, str | None]:
    """Return a native amount and its unit. Missing is not zero; a naked number has no currency."""
    money = row.get(field)
    if money is None:
        return None, None
    if not isinstance(money, dict):
        raise ValueError(f"Malformed native {field}.")
    value = money.get("value")
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
        raise ValueError(f"Invalid native {field} value.")
    if money.get("unitType") not in (None, "MONETARY"):
        raise ValueError(f"Invalid native {field} unit type.")
    unit = money.get("unit")
    if unit and not (isinstance(unit, str) and len(unit) == 3 and unit.isascii() and unit.isupper() and unit.isalpha()):
        raise ValueError(f"Invalid native {field} currency.")
    return value, unit or None


def _booked_sek(row: dict[str, Any], value: float | None, unit: str | None) -> float | None:
    if value is None or _provisional(row):
        return None
    if unit == "SEK":
        return value
    # Only a directionally labelled rate on this authenticated booking establishes
    # how to convert this currency. A bare currencyRate or FX fee is not a quote.
    rate = row.get("currencyRate")
    if not unit or not isinstance(rate, dict):
        return None
    direction = rate.get("unit")
    if direction not in (f"SEK/{unit}", f"{unit}/SEK"):
        return None
    quote = rate.get("value")
    if (type(quote) not in (int, float) or not math.isfinite(quote) or quote <= 0
            or rate.get("unitType") not in (None, "EXCHANGE_RATE", "RATIO")):
        raise ValueError("Invalid native transaction currency rate.")
    converted = value * quote if direction == f"SEK/{unit}" else value / quote
    if not math.isfinite(converted):
        raise ValueError("Non-finite converted transaction amount.")
    return converted


def _trade_date(row: dict[str, Any]) -> str:
    return date.fromisoformat(str(row.get("tradeDate") or row.get("date") or "")[:10]).isoformat()


def _monthly_summaries(daily_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, float]] = {}
    for row in daily_rows:
        month = str(row["date"])[:7]
        state = grouped.setdefault(
            month,
            {
                "actual_index": 1.0,
                "zero_commission_index": 1.0,
                "zero_commission_fx_index": 1.0,
                "commission_sek": 0.0,
                "modeled_fx_sek": 0.0,
                "days": 0.0,
            },
        )
        state["actual_index"] *= 1.0 + float(row["actual_daily_return"])
        state["zero_commission_index"] *= 1.0 + float(row["zero_commission_daily_return"])
        state["zero_commission_fx_index"] *= 1.0 + float(row["zero_commission_fx_daily_return"])
        state["commission_sek"] += float(row["commission_sek"])
        state["modeled_fx_sek"] += float(row["modeled_fx_sek"])
        if not row.get("cost_only"):
            state["days"] += 1

    result: list[dict[str, Any]] = []
    for month, state in sorted(grouped.items()):
        actual = (state["actual_index"] - 1.0) * 100.0
        zero_commission = (state["zero_commission_index"] - 1.0) * 100.0
        zero_commission_fx = (state["zero_commission_fx_index"] - 1.0) * 100.0
        result.append(
            {
                "month": month,
                "performance_days": int(state["days"]),
                "actual_return_percent": actual,
                "zero_commission_return_percent": zero_commission,
                "zero_commission_fx_return_percent": zero_commission_fx,
                "commission_drag_percentage_points": zero_commission - actual,
                "commission_plus_modeled_fx_drag_percentage_points": zero_commission_fx - actual,
                "commission_sek": state["commission_sek"],
                "modeled_fx_sek": state["modeled_fx_sek"],
            }
        )
    return result


def _summarize_cash_events(rows: list[dict[str, Any]], raw_count: int) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    unresolved: Counter[str] = Counter()
    amounts: defaultdict[str, float] = defaultdict(float)
    for row in rows:
        event_type = row["type"]
        counts[event_type] += 1
        amount = _booked_sek(row, *_money(row, "amount"))
        if amount is None:
            unresolved[event_type] += 1
            continue
        if event_type == "DEPOSIT":
            amounts[event_type] += abs(amount)
        elif event_type == "WITHDRAW":
            amounts[event_type] -= abs(amount)
        else:
            amounts[event_type] += amount
    return {
        "raw_rows": raw_count,
        "deduplicated_rows": len(rows),
        "counts": dict(sorted(counts.items())),
        "amounts_sek": {kind: None if unresolved[kind] else amounts[kind] for kind in sorted(counts)},
        "unresolved_amount_rows": dict(sorted(unresolved.items())),
        "net_external_flow_sek": (
            None if unresolved["DEPOSIT"] or unresolved["WITHDRAW"] else amounts["DEPOSIT"] + amounts["WITHDRAW"]
        ),
    }


def build_account_cost_attribution(
    *,
    account_id: str,
    performance_points: list[dict[str, Any]],
    transaction_rows: list[dict[str, Any]],
    cash_event_rows: list[dict[str, Any]],
    start_date: date | None,
    fx_fee_rate: float,
    include_daily: bool,
    top_cost_days: int,
) -> dict[str, Any]:
    if not 0 <= fx_fee_rate <= 0.02:
        raise ValueError("fx_fee_rate must be between 0 and 0.02.")
    if not 0 <= top_cost_days <= 100:
        raise ValueError("top_cost_days must be between 0 and 100.")

    usable_points = [
        point
        for point in performance_points
        if point.get("date")
        and point.get("development_relative", {}).get("value") is not None
        and point.get("account_value", {}).get("value") is not None
        and (start_date is None or str(point["date"]) >= start_date.isoformat())
    ]
    usable_points.sort(key=lambda point: (str(point["date"]), float(point.get("timestamp") or 0)))
    if len(usable_points) < 2:
        raise ValueError("At least two cash-flow-adjusted performance points are required.")

    performance_dates = [str(point["date"]) for point in usable_points]
    first_date = performance_dates[0]
    last_date = performance_dates[-1]
    if any(point["account_value"].get("unit") != "SEK" for point in usable_points):
        raise ValueError("Cost attribution requires SEK account values.")
    seen: dict[str, dict[str, Any]] = {}
    raw_count, deduplicated_transactions = _unique_bookings(
        transaction_rows, account_id, _TRADE_TYPES, seen, first_date, last_date,
    )
    cash_count, cash_rows = _unique_bookings(cash_event_rows, account_id, _CASH_TYPES, seen, first_date, last_date)

    daily_commission: defaultdict[str, float] = defaultdict(float)
    daily_modeled_fx: defaultdict[str, float] = defaultdict(float)
    daily_turnover: defaultdict[str, float] = defaultdict(float)
    missing_commission_rows = 0
    missing_commission_notional = 0.0
    missing_commission_unknown_notional = False
    unresolved_turnover_rows = 0
    unresolved_turnover_native: defaultdict[str, float] = defaultdict(float)
    unresolved_commission_rows = 0
    missing_fx_classification_rows = 0
    provisional_rows = 0

    for row in deduplicated_transactions:
        transaction_date = _trade_date(row)
        assigned_date = performance_dates[bisect.bisect_left(performance_dates, transaction_date)]
        provisional_rows += int(_provisional(row))
        native_amount, unit = _money(row, "amount")
        amount = _booked_sek(row, native_amount, unit)
        if amount is None:
            unresolved_turnover_rows += 1
            if native_amount is not None and unit:
                unresolved_turnover_native[unit] += abs(native_amount)
        else:
            amount = abs(amount)
            daily_turnover[assigned_date] += amount
            isin = native_id("ISIN", row.get("isin"), (row.get("orderbook") or {}).get("isin"), required=False)
            if amount and fx_fee_rate:
                if not isin:
                    missing_fx_classification_rows += 1
                elif not isin.upper().startswith("SE"):
                    daily_modeled_fx[assigned_date] += amount * fx_fee_rate

        native_commission, commission_unit = _money(row, "commission")
        commission = _booked_sek(row, native_commission, commission_unit)
        if native_commission is None:
            missing_commission_rows += 1
            if amount is not None:
                missing_commission_notional += amount
            else:
                missing_commission_unknown_notional = True
        if commission is None:
            unresolved_commission_rows += 1
        elif commission < 0:
            raise ValueError("Negative native commission cannot be attributed as a charge.")
        else:
            daily_commission[assigned_date] += commission

    actual_index = 1.0
    zero_commission_index = 1.0
    zero_commission_fx_index = 1.0
    daily_rows: list[dict[str, Any]] = []

    # Charge each date once, against its prior close, independent of how many
    # intraday observations the provider happened to include. Keep the opening
    # baseline for the first day, which may itself include a return interval.
    previous = usable_points[0]
    for index in range(1, len(usable_points)):
        if index + 1 < len(usable_points) and performance_dates[index] == performance_dates[index + 1]:
            continue
        current = usable_points[index]
        previous_relative = float(previous["development_relative"]["value"]) / 100.0
        current_relative = float(current["development_relative"]["value"]) / 100.0
        actual_daily_return = (1.0 + current_relative) / (1.0 + previous_relative) - 1.0
        prior_capital = float(previous["account_value"]["value"])
        if prior_capital <= 0:
            raise ValueError(f"Non-positive prior account value on {previous['date']}.")

        current_date = str(current["date"])
        # Only the interval crossing into a date receives that date's booked costs.
        new_day = current_date != str(previous["date"])
        commission = daily_commission[current_date] if new_day else 0.0
        modeled_fx = daily_modeled_fx[current_date] if new_day else 0.0
        zero_commission_daily_return = actual_daily_return + commission / prior_capital
        zero_commission_fx_daily_return = actual_daily_return + (commission + modeled_fx) / prior_capital

        actual_index *= 1.0 + actual_daily_return
        zero_commission_index *= 1.0 + zero_commission_daily_return
        zero_commission_fx_index *= 1.0 + zero_commission_fx_daily_return
        daily_rows.append(
            {
                "date": current_date,
                "account_value_sek": float(current["account_value"]["value"]),
                "actual_daily_return": actual_daily_return,
                "zero_commission_daily_return": zero_commission_daily_return,
                "zero_commission_fx_daily_return": zero_commission_fx_daily_return,
                "turnover_sek": daily_turnover[current_date] if new_day else 0.0,
                "commission_sek": commission,
                "modeled_fx_sek": modeled_fx,
            }
        )

        previous = current

    # The first performance point has no preceding capital value for a return
    # interval. Its trades still belong to the inclusive cost window.
    cost_rows = daily_rows
    if any((daily_turnover[first_date], daily_commission[first_date], daily_modeled_fx[first_date])):
        cost_rows = [
            {
                "date": first_date,
                "account_value_sek": float(usable_points[0]["account_value"]["value"]),
                "actual_daily_return": 0.0,
                "zero_commission_daily_return": 0.0,
                "zero_commission_fx_daily_return": 0.0,
                "turnover_sek": daily_turnover[first_date],
                "commission_sek": daily_commission[first_date],
                "modeled_fx_sek": daily_modeled_fx[first_date],
                "cost_only": True,
            },
            *daily_rows,
        ]

    actual_return = (actual_index - 1.0) * 100.0
    zero_commission_return = (zero_commission_index - 1.0) * 100.0
    zero_commission_fx_return = (zero_commission_fx_index - 1.0) * 100.0
    commission_drag = zero_commission_return - actual_return
    commission_fx_drag = zero_commission_fx_return - actual_return
    negative_actual = abs(actual_return) if actual_return < 0 else None

    cost_days = sorted(
        (row for row in cost_rows if row["date"] != first_date or row is cost_rows[0]),
        key=lambda row: float(row["commission_sek"]) + float(row["modeled_fx_sek"]),
        reverse=True,
    )[:top_cost_days]

    known_turnover = sum(daily_turnover.values())
    posted_commission = sum(daily_commission.values())
    result: dict[str, Any] = {
        "status": ("PARTIAL_UNVERIFIED_SEK_TURNOVER" if unresolved_turnover_rows
                   else "PARTIAL_UNKNOWN_FX_CLASSIFICATION" if missing_fx_classification_rows
                   else "COMPLETE_COMMISSION_LOWER_BOUND_WITH_MODELED_FX"),
        "account_id": account_id,
        "window": {
            "start": first_date,
            "end": last_date,
            "performance_points": len(usable_points),
        },
        "method": {
            "actual_path": "Avanza cash-flow-adjusted cumulative relative series",
            "commission_path": "Posted commission after the first performance date added back against prior account value; first-date costs included in totals only",
            "fx_path": "Commission path plus modeled FX on non-SE ISIN turnover after the first performance date; first-date FX included in totals only",
            "fx_fee_rate": fx_fee_rate,
            "deduplication": "Exact account and native transaction ID; conflicting records rejected",
            "sek_basis": "Booked SEK or directionally labelled FX rate on the same native booking",
            "trade_authority": "NONE_READ_ONLY_ATTRIBUTION",
        },
        "returns": {
            "cost_addbacks_complete_for_model": not (
                unresolved_turnover_rows or unresolved_commission_rows or missing_fx_classification_rows
            ),
            "actual_percent": actual_return,
            "zero_commission_percent": zero_commission_return,
            "zero_commission_plus_modeled_fx_percent": zero_commission_fx_return,
            "commission_drag_percentage_points": commission_drag,
            "commission_plus_modeled_fx_drag_percentage_points": commission_fx_drag,
            "commission_share_of_negative_actual_return_percent": (
                commission_drag / negative_actual * 100.0 if negative_actual else None
            ),
            "commission_plus_modeled_fx_share_of_negative_actual_return_percent": (
                commission_fx_drag / negative_actual * 100.0 if negative_actual else None
            ),
        },
        "costs": {
            "raw_transaction_rows": raw_count,
            "deduplicated_transaction_rows": len(deduplicated_transactions),
            "turnover_sek": known_turnover,
            "total_turnover_sek": None if unresolved_turnover_rows else known_turnover,
            "posted_commission_sek": posted_commission,
            "total_commission_sek": None if unresolved_commission_rows else posted_commission,
            "modeled_fx_sek": sum(daily_modeled_fx.values()),
            "missing_commission_rows": missing_commission_rows,
            "missing_commission_notional_sek": None if missing_commission_unknown_notional else missing_commission_notional,
            "unresolved_commission_rows": unresolved_commission_rows,
            "missing_fx_classification_rows": missing_fx_classification_rows,
            "unresolved_turnover_rows": unresolved_turnover_rows,
            "unresolved_turnover_by_native_currency": dict(sorted(unresolved_turnover_native.items())),
            "provisional_rows": provisional_rows,
            "unaligned_transaction_rows": 0,
        },
        "cash_events": _summarize_cash_events(cash_rows, cash_count),
        "monthly": _monthly_summaries(cost_rows),
        "top_cost_days": cost_days,
        "limitations": [
            "Only verified SEK amounts enter totals or cost add-backs. Where rows are unresolved, these are partial scenarios, not complete cost-free returns.",
            "Posted commission is a lower bound; a missing charge is unknown, not zero.",
            "Modeled FX is not a broker invoice and infers foreign turnover from non-SE ISINs.",
            "The zero-cost path holds executed trades and gross returns constant; it does not yet model frozen starting holdings or missed participation.",
            "Spread, slippage, taxes, and opportunity cost are not removed.",
        ],
    }
    if include_daily:
        result["daily"] = daily_rows
    return result
