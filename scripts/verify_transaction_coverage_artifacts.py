#!/usr/bin/env python3
"""Verify historical transaction coverage and reject stale or unsubstantiated live claims."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path

if __package__:
    from . import build_transaction_coverage_audit as tx
else:
    import build_transaction_coverage_audit as tx

DEFAULT_AUDIT = tx.OUTPUT
_READ_CONFIGURED_SOURCE = object()


def same_evidence(actual, expected) -> bool:
    """JSON structural equality, without treating false/true as integer counts."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(same_evidence(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(same_evidence(a, b) for a, b in zip(actual, expected))
    return actual == expected


def validate(payload: dict, *, clean: dict | None = None, history: dict | None = None, t1: dict | None = None,
             live_overlay=_READ_CONFIGURED_SOURCE, scope: tx.GovernanceScope | None = None, as_of: str | None = None,
             require_current: bool = False) -> list[str]:
    scope = scope or tx.get_governance_scope()
    labels = tx.scope_labels(scope)
    expected_scope = list(labels.values())
    recent = tx.obj(payload.get("recent_transaction_evidence"))
    has_overlay = recent.get("source_artifact") == f"output/{tx.LIVE_OVERLAY.name}"
    try:
        clean = tx.read_json(tx.CLEAN) if clean is None else clean
        history = tx.read_json(tx.HISTORY) if history is None else history
        t1 = tx.read_json(tx.T1) if t1 is None else t1
        if has_overlay and live_overlay is _READ_CONFIGURED_SOURCE:
            live_overlay = tx.read_json(tx.LIVE_OVERLAY)
        if has_overlay and not isinstance(live_overlay, dict):
            return ["referenced live transaction evidence unavailable"]
    except (OSError, ValueError) as exc:
        return [f"transaction reference evidence unavailable: {exc}"]
    inventories, exits, errors = tx.references(clean, t1, scope)
    validation, freshness = tx.obj(payload.get("validation")), tx.obj(payload.get("freshness"))
    current = payload.get("status") == tx.LIVE
    if require_current and not current:
        errors.append("historical transaction evidence cannot clear the current refresh gate")
    if payload.get("artifact") != "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT" or payload.get("status") not in (tx.LIVE, tx.HISTORICAL):
        errors.append("unrecognized transaction coverage artifact or incomplete source reconciliation")
    if payload.get("scope") != expected_scope or validation.get("exact_account_scope") != expected_scope:
        errors.append("transaction coverage does not match exact configured scope")
    if any(tx.obj(payload.get("authority")).get(k) is not False for k in tx.AUTHORITY_FIELDS):
        errors.append("transaction coverage requires unambiguous read-only authority")
    if (freshness.get("current_live_verified") is not current
            or freshness.get("requires_new_scoped_live_refresh_before_action") is not (not current)
            or validation.get("requires_new_scoped_live_refresh_before_action") is not (not current)):
        errors.append("transaction refresh gate does not match status")

    at = tx.instant(as_of) if as_of is not None else datetime.now(tx.ZONE)
    generated = tx.instant(payload.get("generated_at"))
    history_stamp = tx.instant(history.get("generated_at"))
    stamped = tx.instant(t1.get("as_of"))
    if not at or not generated or not history_stamp or not stamped or not history_stamp <= stamped <= generated <= at:
        errors.append("transaction audit generation or history timestamp missing or future")
    period = tx.period_dates(history.get("source_period"))
    if (not period or not history_stamp or period[1] > history_stamp.date()
            or freshness.get("historical_period") != history.get("source_period")
            or history.get("source_period") != tx.obj(clean.get("historical_transaction_reconciliation")).get("period")
            or freshness.get("historical_summary_as_of") != history.get("generated_at")):
        errors.append("historical window or as-of does not match the source")

    summaries = tx.obj(payload.get("historical_account_summary"))
    accounts = tx.obj(history.get("accounts"))
    historical_rows = tx.objects(payload.get("historical_account_position_rows"))
    if set(accounts) != set(labels) or set(summaries) != set(labels) or len(historical_rows) != sum(map(len, inventories.values())):
        errors.append("historical transaction account or position coverage mismatch")
    expected_counts = {label: len(books) for label, books in inventories.items()}
    for label, s in labels.items():
        account, summary = tx.obj(accounts.get(label)), tx.obj(summaries.get(label))
        source_rows = tx.objects(account.get("rows"))
        rows = [r for r in historical_rows if tx.pair(r) == tx.pair(s) and r.get("account_label") == label]
        if (tx.pair(summary) != tx.pair(s) or tx.contradicts(account, s) or not tx.count(account.get("current_position_rows"))
                or account["current_position_rows"] != expected_counts[label]
                or not same_evidence(summary.get("current_position_rows"), expected_counts[label])
                or not same_evidence(summary.get("position_rows_with_transaction_summary"), expected_counts[label])
                or any(not same_evidence(summary.get(k), account.get(k)) for k in account.keys() - {"rows"})
                or len(rows) != expected_counts[label] or len(source_rows) != expected_counts[label]):
            errors.append(f"historical {label} source count mismatch")
        by_book = {r["orderbook_id"]: r for r in source_rows if isinstance(r.get("orderbook_id"), str)}
        seen = set()
        for row in rows:
            book = row.get("orderbook_id")
            if not isinstance(book, str) or book in seen or book not in inventories[label] or book not in by_book:
                errors.append(f"duplicate, unknown or missing historical book for {label}")
                continue
            seen.add(book)
            if (row.get("instrument") != inventories[label][book] or by_book[book].get("account") != label
                    or tx.contradicts(by_book[book], s)
                    or not row.get("raw") or not row.get("exact_text_dedup_floor")
                    or any(not same_evidence(row.get(k), by_book[book].get(k)) for k in
                           ("instrument", "raw", "exact_text_dedup_floor", "duplicate_rows_removed"))):
                errors.append(f"historical {label} transaction row does not match dated source")
    total = sum(expected_counts.values())
    if (not same_evidence(tx.obj(history.get("validation")).get("account_position_rows"), total)
            or not same_evidence(tx.obj(clean.get("validation")).get("history_account_position_rows_reconciled"), total)
            or not same_evidence(validation.get("historical_account_rows"), expected_counts)
            or any(not same_evidence(validation.get(k), total) for k in
                   ("historical_account_position_rows", "historical_expected_account_position_rows"))
            or not same_evidence(validation.get("history_unmatched_rows"), 0)
            or not same_evidence(tx.obj(clean.get("validation")).get("history_unmatched_rows"), 0)):
        errors.append("historical coverage validation does not reconcile to the source")
    historical_source = tx.obj(payload.get("historical_source"))
    if (historical_source.get("raw_values_retained") is not True
            or tx.obj(clean.get("historical_transaction_reconciliation")).get("raw_values_retained") is not True
            or not historical_source.get("identity_caveat")
            or historical_source["identity_caveat"] != (history.get("identity_caveat")
                or tx.obj(clean.get("historical_transaction_reconciliation")).get("identity_caveat"))
            or historical_source.get("raw_rows_available") is not False or validation.get("source_raw_rows_available") is not False):
        errors.append("historical raw-source gap, retained values or transaction identity caveat missing")

    if (not same_evidence(recent.get("manual_exit_rows"), exits)
            or not same_evidence(validation.get("recent_manual_exit_rows"), len(exits))
            or recent.get("manual_exits_as_of") != t1.get("as_of")):
        errors.append("manual-exit coverage mismatch with dated evidence")
    overlay = live_overlay if has_overlay else None
    source = tx.recent_source(overlay, t1, scope)
    if any(not same_evidence(recent.get(k), v) or k not in recent for k, v in source.items()):
        errors.append("transaction counts, truncation or source windows do not match referenced evidence")
    if (freshness.get("recent_overlay_as_of") != source["as_of"]
            or not same_evidence(freshness.get("live_window"), tx.obj(overlay).get("window"))):
        errors.append("transaction window or as-of contradicts its source")
    same_day = tx.obj(payload.get("same_day_buy_fill_review"))
    if current:
        errors.extend(tx.live_evidence(tx.obj(overlay), scope, exits, history.get("source_period"),
                                       t1.get("as_of"), payload.get("generated_at")))
        if not generated or not at or generated.date() != at.date():
            errors.append("stale transaction artifact cannot clear today's refresh gate")
        if (same_day.get("status") != tx.PROVEN or not same_evidence(same_day.get("same_day_buy_fill_rows"),
                                                                    tx.obj(overlay).get("manual_exit_date_checks"))
                or same_day.get("requires_new_scoped_live_transaction_read") is not False
                or validation.get("same_day_buy_fill_attribution") != tx.PROVEN):
            errors.append("current same-day BUY-fill review must match exact source evidence")
    elif (same_day.get("status") != tx.UNPROVEN or same_day.get("same_day_buy_fill_rows") is not None
          or same_day.get("requires_new_scoped_live_transaction_read") is not True
          or validation.get("same_day_buy_fill_attribution") != "REQUIRES_NEW_SCOPED_LIVE_REFRESH"):
        errors.append("same-day BUY-fill review must remain explicitly unproven")
    blockers = [r.get("id") for r in tx.objects(payload.get("completion_blockers"))]
    if not all(isinstance(k, str) for k in blockers) or Counter(blockers) != Counter(["TX1"] if current else ["TX1", "TX2", "TX3"]):
        errors.append("transaction completion blockers do not match source and freshness gaps")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, default=DEFAULT_AUDIT)
    parser.add_argument("--require-complete", action="store_true",
                        help="Require current scoped transaction coverage (raw-source verification remains separate).")
    args = parser.parse_args()
    path = args.audit if args.audit.is_absolute() else tx.ROOT / args.audit
    try:
        errors = validate(tx.read_json(path), require_current=args.require_complete)
    except (OSError, ValueError) as exc:
        print(f"[transaction-coverage] unavailable: {exc}")
        return 2
    for error in errors:
        print(f"[transaction-coverage] FAIL: {error}")
    if errors:
        return 1
    print("[transaction-coverage] PASS: exact scoped evidence and dated refresh gates verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
