"""Join pinned historical identities to one native capture. Never infer a recovery allocation."""

from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .review_contract import exact_scope, instant, require, text
from .review_lifecycle import quantity
from .venue_state import STOCKHOLM


def _rows(data: dict, key: str) -> list[dict]:
    value = data.get(key)
    require(isinstance(value, list) and all(isinstance(row, dict) for row in value), f"Invalid {key} collection.")
    return value


def _book(row: dict) -> str:
    book = text(row.get("orderbook_id"), "orderbook_id")
    require("*" not in book, "Ambiguous book.")
    return book


def _trade_day(value: Any) -> date:
    stamp = text(value, "sale_timestamp")
    if len(stamp) == 10:
        return date.fromisoformat(stamp)
    return instant(stamp, "sale_timestamp").astimezone(STOCKHOLM).date()


def _master(master: dict, scope: tuple[str, str]) -> dict:
    historical = {}
    for instrument in _rows(master, "instruments"):
        for entry in _rows(instrument, "accounts"):
            if exact_scope(entry) != scope:
                continue
            book = _book(entry)
            require(book not in historical, "Duplicate master book.")
            if "orderbook_ids" in instrument:
                require(isinstance(instrument["orderbook_ids"], list) and book in instrument["orderbook_ids"],
                        "Master identity mismatch.")
            historical[book] = str(quantity(entry.get("holding")))
    return historical


def _path(path: dict, scope: tuple[str, str]) -> dict:
    sales, ids, open_ids, pending_ids = {}, set(), set(), set()
    for lot in _rows(path, "lots"):
        lid = text(lot.get("sale_lot_id"), "sale_lot_id")
        require(lid not in ids, "Duplicate published lot ID.")
        ids.add(lid)
        sold = quantity(lot.get("normalized_sold_quantity_exact"))
        filled = quantity(lot.get("qualifying_filled_quantity_exact"))
        unrestored = quantity(lot.get("economic_unrestored_quantity_exact"))
        unreserved = quantity(lot.get("accounting_unreserved_quantity_exact"))
        pending = quantity(lot.get("active_unfilled_reservation_quantity_exact"))
        require(sold > 0 and sold == filled + unrestored and unrestored == pending + unreserved,
                "Published sale quantities disagree.")
        require(lot.get("economically_unrestored_path") is (unrestored > 0)
                and lot.get("accounting_open_path") is (unreserved > 0), "Published flags disagree with quantities.")
        if unrestored:
            open_ids.add(lid)
        if unreserved:
            pending_ids.add(lid)
        if exact_scope(lot) != scope:
            continue
        sid = text(lot.get("sale_transaction_id"), "sale_transaction_id")
        require(sid not in sales, "Duplicate sale transaction in account.")
        codes = lot.get("blocker_codes", [])
        require(isinstance(codes, list), "Invalid sale blocker list.")
        sales[sid] = {"orderbook_id": _book(lot) if lot.get("orderbook_id") is not None else None,
                      "sale_id": sid, "lot_id": lid, "day": _trade_day(lot.get("sale_timestamp")).isoformat(),
                      "sold": str(sold), "published_filled": str(filled), "published_reservation": str(pending),
                      "blockers": sorted({text(c, "blocker_code") for c in codes})}
    for key, expected in (("current_economically_unrestored_lot_ids", open_ids),
                          ("current_accounting_open_lot_ids", pending_ids)):
        values = path.get(key)
        require(isinstance(values, list) and all(isinstance(v, str) for v in values)
                and len(values) == len(expected) and set(values) == expected, "Published lot coverage differs.")
    return sales


def reconcile_inventory(capture: dict, *, master: dict | None, path: dict | None, allocations: list[dict],
                        as_of: datetime) -> dict:
    scope = exact_scope(capture)
    historical = _master(master, scope) if master is not None else {}
    sales = _path(path, scope) if path is not None else {}
    blockers = set()
    if master is None:
        blockers.add("MASTER_UNAVAILABLE")
    boundary = None
    if path is None:
        blockers.add("LOT_HISTORY_UNAVAILABLE")
    else:
        boundary = instant(path.get("generated_at"), "path.generated_at")
        require(boundary <= instant(capture.get("captured_at"), "captured_at") <= as_of,
                "Publication is newer than the native capture.")
        if date.fromisoformat(capture["transaction_window"][0]) > boundary.astimezone(STOCKHOLM).date():
            blockers.add("TRANSACTION_HISTORY_GAP")
    by_book = {r["orderbook_id"]: r for r in capture["rows"]}
    trades = {}
    for book, row in by_book.items():
        for item in row["trades"]:
            tid = text(item.get("transaction_id"), "transaction_id")
            require(tid not in trades, "Duplicate native transaction ID.")
            trades[tid] = (book, item)
            if item["booked"] is not True:
                blockers.add("PROVISIONAL_FILL")
                continue
            when = _trade_day(item["executed_at"] or item["trade_date"]).isoformat()
            if tid in sales:
                old = sales[tid]
                require(item["side"] == "SELL" and old["orderbook_id"] == book and old["day"] == when
                        and quantity(old["sold"]) == quantity(item["volume"]), "Published sale disagrees with broker.")
            elif item["side"] == "SELL":
                sales[tid] = {"sale_id": tid, "lot_id": None, "orderbook_id": book, "day": when,
                              "sold": str(quantity(item["volume"])), "published_filled": "0",
                              "published_reservation": "0", "blockers": []}
    for sid, sale in sales.items():
        require(sale["day"] <= capture["transaction_window"][1], "Sale postdates the native window.")
        if sale["day"] >= capture["transaction_window"][0] and (sid not in trades or not trades[sid][1]["booked"]):
            sale["blockers"].append("NATIVE_SALE_MISSING")
            blockers.add("NATIVE_SALE_MISSING")

    used, credited, links = Counter(), Counter(), defaultdict(list)
    seen, pairs = set(), set()
    require(isinstance(allocations, list), "allocations must be a list.")
    for allocation in allocations:
        require(exact_scope(allocation) == scope and not blockers, "Allocation scope or history unavailable.")
        sid, fid, ident = (text(allocation.get(k), k) for k in ("sale_id", "fill_id", "allocation_id"))
        require(ident not in seen and (sid, fid) not in pairs and sid in sales and fid in trades,
                "Duplicate or unmatched allocation.")
        pairs.add((sid, fid))
        seen.add(ident)
        sale = sales[sid]
        book, fill = trades[fid]
        require(book == sale["orderbook_id"] == _book(allocation) and fill["booked"] and fill["side"] == "BUY",
                "Allocation does not identify a same-book posted BUY.")
        # Never count a previously published fill again. Date-only matching on
        # the same day is deliberately insufficient to establish chronology.
        fill_day = _trade_day(fill["executed_at"] or fill["trade_date"])
        require(fill_day > date.fromisoformat(sale["day"]) and boundary is not None
                and fill_day > boundary.astimezone(STOCKHOLM).date(), "Ambiguous or already published fill.")
        amount = quantity(allocation.get("quantity"))
        used[fid] += amount
        credited[sid] += amount
        require(amount > 0 and used[fid] <= quantity(fill["volume"])
                and credited[sid] <= quantity(sale["sold"]) - quantity(sale["published_filled"]),
                "Overallocated sale or fill.")
        links[sid].append({"allocation_id": ident, "fill_id": fid, "quantity": str(amount),
                           "source_id": text(allocation.get("source_id"), "source_id")})

    lots, unkeyed = defaultdict(list), []
    for sid, sale in sorted(sales.items()):
        remaining = quantity(sale["sold"]) - quantity(sale["published_filled"]) - credited[sid]
        sale.update(economically_unrestored=str(remaining), order_execution_credit="0",
                    allocations=sorted(links[sid], key=lambda r: r["allocation_id"]))
        if sale["orderbook_id"] is None:
            blockers.add("SALE_IDENTITY_UNRESOLVED")
            unkeyed.append(sale)
        else:
            lots[sale["orderbook_id"]].append(sale)
    result = {}
    for book in sorted(set(historical) | set(by_book) | set(lots)):
        current = by_book.get(book)
        held = quantity(current["holding"]) if current else Decimal(0)
        old = historical.get(book)
        comparison = ("NOT_IN_MASTER" if old is None else "HISTORICAL_ONLY" if current is None else
                      "MATCHED" if held == quantity(old) else "CHANGED")
        result[book] = {"master_comparison": comparison, "historical_holding": old,
                        "holding_status": "OBSERVED" if held else "FLAT" if current or book in lots else "ABSENT",
                        "sales": lots.get(book, [])}
    return {"by_book": result, "unkeyed_sales": unkeyed, "blockers": sorted(blockers),
            "trade_authority": False, "broker_mutation": False}
