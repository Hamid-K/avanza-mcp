#!/usr/bin/env python3
"""Build a read-only transaction coverage audit from dated review artifacts."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

if __package__:
    from .governance_scope import GovernanceScope, get_governance_scope
else:
    from governance_scope import GovernanceScope, get_governance_scope

ROOT = Path(__file__).resolve().parents[1]
CLEAN = ROOT / "output" / "PORTFOLIO_CLEAN_SHEET_POST_MINI_20260731.json"
HISTORY = ROOT / "output" / "PORTFOLIO_HISTORY_RECONCILIATION_20260731.json"
T1 = ROOT / "output" / "PORTFOLIO_T1_SESSION3_OUTCOME_RECONCILIATION_20260806.json"
OUTPUT = ROOT / "output" / "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT_20260806.json"
LIVE_OVERLAY = ROOT / "output" / "PORTFOLIO_TRANSACTION_LIVE_REFRESH_20260806.json"
ZONE = ZoneInfo("Europe/Stockholm")
LIVE = "LIVE_SCOPED_REFRESH_RAW_SOURCE_GAP"
HISTORICAL = "HISTORICAL_SUMMARY_RECONCILED_RECENT_LIVE_READBACK_REQUIRED"
INCOMPLETE = "INCOMPLETE_TRANSACTION_EVIDENCE"
PROVEN = "PROVEN_SCOPED_RECONCILIATION"
UNPROVEN = "NOT_PROVABLE_FROM_STAMPED_SUMMARY"
EXIT_PAIR = re.compile(r"([\w.\-]+) ([1-9]\d*)")
EXIT_ALIASES = {"Wayfair": "W", "Shopify": "SHOP", "Newmont": "NEM"}
AUTHORITY_FIELDS = ("broker_mutation", "registry_mutation", "paper_mutation", "trade_authority")


def read_json(path: Path) -> dict[str, Any]:
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError(f"duplicate JSON key in {path.name}")
        return result

    result = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError(f"expected object in {path.name}")
    return result


def obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def objects(value: Any) -> list[dict]:
    return value if isinstance(value, list) and all(isinstance(row, dict) for row in value) else []


def day(value: Any) -> date | None:
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    return None


def instant(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is not None:
                return stamp.astimezone(ZONE)
        except (ValueError, OverflowError):
            pass
    return None


def period_dates(value: Any) -> tuple[date, date] | None:
    parts = value.split(" through ") if isinstance(value, str) else []
    if len(parts) == 2:
        start, end = map(day, parts)
        if start and end and start <= end:
            return start, end
    return None


def count(value: Any) -> bool:
    return type(value) is int and value >= 0


def scope_labels(scope: GovernanceScope) -> dict[str, dict[str, str]]:
    return {a.display_name: {"tenant_session_id": a.tenant_session_id, "account_id": a.account_id}
            for a in (scope.primary, scope.secondary)}


def pair(row: dict) -> tuple[str, str] | None:
    tenant, account = row.get("tenant_session_id"), row.get("account_id")
    return (tenant, account) if isinstance(tenant, str) and isinstance(account, str) else None


def contradicts(row: dict, expected: dict) -> bool:
    return any(key in row and (type(row[key]) is not type(value) or row[key] != value)
               for key, value in expected.items())


def parse_manual_exit_rows(t1: dict, labels: dict, books: dict) -> list[dict]:
    rows = []
    values = obj(t1.get("available_evidence")).get("manual_exit_transactions")
    for value in values if isinstance(values, list) else []:
        parsed = []
        if isinstance(value, str):
            body, _, trade_date = value.rpartition(" on ")
            matches = [label for label in labels if body.startswith(label + " ")]
            if len(matches) == 1 and day(trade_date):
                label = matches[0]
                for part in body[len(label) + 1:].split(" and "):
                    match = EXIT_PAIR.fullmatch(part)
                    if not match:
                        parsed = []
                        break
                    name, volume = match.groups()
                    ticker = EXIT_ALIASES.get(name, name)
                    parsed.append({**labels[label], "account_label": label, "ticker": ticker,
                                   "side": "SELL", "quantity": int(volume), "trade_date": trade_date,
                                   "orderbook_id": books.get((label, ticker)), "source": T1.name,
                                   "source_kind": "stamped_recent_transaction_overlay"})
        rows.extend(parsed or [{"raw": value, "parse_status": "UNPARSED"}])
    return rows


def references(clean: dict, t1: dict, scope: GovernanceScope) -> tuple[dict, list, list[str]]:
    """Independent inventory and dated sale identities, never taken from the live claims."""
    labels = scope_labels(scope)
    errors = []
    if (Counter(map(pair, objects(clean.get("scope")))) != Counter(scope.account_pairs)
            or t1.get("scope") != {s["tenant_session_id"]: s for s in labels.values()}
            or set(obj(clean.get("accounts"))) != set(labels)):
        errors.append("source scope does not match configured accounts")
    inventories, books = {}, {}
    for label in labels:
        account = obj(obj(clean.get("accounts")).get(label))
        positions = account.get("positions")
        if contradicts(account, labels[label]):
            errors.append(f"position inventory account contradicts scope for {label}")
        inventory = inventories[label] = {}
        if not isinstance(positions, list):
            errors.append(f"missing position inventory for {label}")
            continue
        for row in positions:
            row = obj(row)
            book, instrument, ticker = row.get("orderbook_id"), row.get("instrument"), row.get("ticker")
            if (not isinstance(book, str) or not book or book in inventory or row.get("account") != label
                    or contradicts(row, labels[label])
                    or not isinstance(instrument, str) or not instrument):
                errors.append(f"ambiguous historical position identity for {label}")
                continue
            inventory[book] = instrument
            if isinstance(ticker, str):
                key = (label, ticker)
                books[key] = None if key in books else book
    exits = parse_manual_exit_rows(t1, labels, books)
    expected = {(getattr(scope, r["account"]).display_name, scope.render(r["ticker"]), r["quantity"])
                for r in scope.expectations.get("manual_exits", [])}
    if not expected:
        errors.append("trusted manual-exit expectations missing")
    stamped_counts = obj(obj(t1.get("available_evidence")).get("executed_transactions"))
    exit_counts = Counter(r.get("account_label") for r in exits)
    expected_keys = {f"{s['tenant_session_id']}_{s['account_id']}" for s in labels.values()}
    if (set(stamped_counts) != expected_keys | {"truncation_risk"}
            or stamped_counts.get("truncation_risk") is not False
            or any(not count(n := stamped_counts.get(f"{s['tenant_session_id']}_{s['account_id']}"))
                   or n < exit_counts[label] for label, s in labels.items())):
        errors.append("stamped transaction count, scope or truncation evidence incomplete")
    actual = {(r.get("account_label"), r.get("ticker"), r.get("quantity")) for r in exits}
    stamped = instant(t1.get("as_of"))
    if (actual != expected or len(exits) != len(expected) or not stamped
            or not all(r.get("orderbook_id") and r["trade_date"] <= stamped.date().isoformat() for r in exits)):
        errors.append("manual-exit coverage mismatch with configured identities or position books")
    return inventories, exits, errors


def window_risk(overlay: dict, scope: GovernanceScope) -> bool | None:
    window = obj(overlay.get("window"))
    rows = objects(overlay.get("accounts"))
    limit = window.get("max_elements")
    if (overlay.get("truncation_risk") is True or any(row.get("truncation_risk") is True
            or (count(limit) and count(row.get("fetched_count")) and row["fetched_count"] >= limit)
            for row in rows)):
        return True
    if (overlay.get("error") or ("truncation_risk" in overlay and overlay["truncation_risk"] is not False)
            or not count(limit) or not limit or not day(window.get("from")) or not day(window.get("to"))
            or window["from"] > window["to"] or window.get("executed_only") is not True
            or Counter(map(pair, rows)) != Counter(scope.account_pairs)
            or any(row.get("error") or row.get("truncation_risk") is not False
                   or ("window" in row and row["window"] != window)
                   or any(k in row and row[k] != window[k] for k in ("from", "to"))
                   or ("first_available_date" in row and (not day(row["first_available_date"])
                                                          or row["first_available_date"] > window["from"]))
                   or not count(row.get("returned_count")) or not count(row.get("fetched_count"))
                   or row["returned_count"] > row["fetched_count"] for row in rows)):
        return None
    return False


def live_evidence(overlay: dict, scope: GovernanceScope, exits: list, history_period: Any,
                  stamped_as_of: Any, evaluated_at: Any) -> list[str]:
    """Verify the scoped source at its own timestamp, relative to a separate evaluation clock."""
    if not overlay:
        return ["scoped live source is unavailable"]
    errors = []
    stamp, at, stamped = instant(overlay.get("generated_at")), instant(evaluated_at), instant(stamped_as_of)
    if not stamp or not at or not stamped or not stamped <= stamp <= at or stamp.date() != at.date():
        errors.append("live evidence timestamp missing, stale or future")
    window, accounts = obj(overlay.get("window")), objects(overlay.get("accounts"))
    period = period_dates(history_period)
    if (not period or not stamp or period[1] > stamp.date()
            or day(window.get("from")) != period[0] or day(window.get("to")) != stamp.date()):
        errors.append("wrong or missing live transaction date window")
    if window_risk(overlay, scope) is not False:
        errors.append("missing, ambiguous or truncated scoped account windows")
    label_by_pair = {pair(s): label for label, s in scope_labels(scope).items()}
    if any("account" in r and r["account"] != label_by_pair.get(pair(r)) for r in accounts):
        errors.append("live account label contradicts scoped identity")
    if (overlay.get("artifact") != "PORTFOLIO_TRANSACTION_LIVE_REFRESH"
            or any(obj(overlay.get("authority")).get(k) is not False for k in AUTHORITY_FIELDS)):
        errors.append("live source identity or read-only authority missing")
    reconciliation = obj(overlay.get("reconciliation"))
    checked = reconciliation.get("manual_exit_rows_checked")
    related = reconciliation.get("manual_exit_rows_with_same_day_related_buy")
    if (not count(checked) or checked != len(exits) or not count(related) or related != 0
            or reconciliation.get("same_day_buy_attribution") != PROVEN):
        errors.append("source reconciliation count or attribution mismatch")

    def identity(row):
        ticker, trade_date = row.get("ticker"), row.get("trade_date")
        return (pair(row), ticker, trade_date) if isinstance(ticker, str) and day(trade_date) else None

    checks = objects(overlay.get("manual_exit_date_checks"))
    by_exit = {identity(r): r for r in checks}
    if (not exits or None in by_exit or len(by_exit) != len(checks) or len(checks) != len(exits)
            or by_exit.keys() != {identity(r) for r in exits}):
        return [*errors, "missing, duplicate or unscoped manual-exit date checks"]
    groups = obj(overlay.get("date_groups"))
    required = {f"{r['tenant_session_id']}_{r['trade_date']}" for r in exits}
    if set(groups) != required:
        errors.append("source exit-date groups do not match dated exits")
    exit_counts = Counter(pair(row) for row in exits)
    if any(not count(r.get("returned_count")) or r["returned_count"] < exit_counts[pair(r)] for r in accounts):
        errors.append("account source returned fewer transactions than reconciled exits")
    for row in exits:
        check = by_exit[identity(row)]
        date_key, book = row["trade_date"], row.get("orderbook_id")
        group = objects(groups.get(f"{row['tenant_session_id']}_{date_key}"))
        if (not book or not group or not stamped or date_key > stamped.date().isoformat()
                or contradicts(check, {k: row[k] for k in ("account_label", "orderbook_id", "quantity", "side")})
                or not day(window.get("from")) or not day(window.get("to"))
                or not window["from"] <= date_key <= window["to"]
                or any(not day(r.get("trade_date")) or not window["from"] <= r["trade_date"] <= window["to"]
                       or not isinstance(r.get("orderbook_id"), str)
                       or not r["orderbook_id"] or r.get("type") not in ("SELL", "BUY")
                       or any(k in r and r[k] != row[k] for k in ("tenant_session_id", "account_id")) for r in group)):
            errors.append("incomplete or mis-scoped exit-date group")
            continue
        same_day = [r for r in group if r["trade_date"] == date_key]
        sells = [r for r in same_day if r["orderbook_id"] == book and r["type"] == "SELL"]
        buys = [r for r in same_day if r["type"] == "BUY"]
        if (len(sells) != 1 or sells[0].get("volume") != -row["quantity"]
                or any(r["orderbook_id"] == book for r in buys)
                or any(not count(check.get(k)) or check[k] != n for k, n in (
                    ("same_day_sell_rows", 1), ("same_day_buy_rows", len(buys)), ("same_day_related_buy_rows", 0)))):
            errors.append("scoped sell or same-day BUY attribution does not match dated source rows")
    return errors


def recent_source(overlay: dict | None, t1: dict, scope: GovernanceScope) -> dict:
    labels = scope_labels(scope)
    if overlay is None:
        executed = obj(obj(t1.get("available_evidence")).get("executed_transactions"))
        return {"source_artifact": f"output/{T1.name}", "as_of": t1.get("as_of"),
                "executed_transaction_counts": {label: executed.get(f"{s['tenant_session_id']}_{s['account_id']}")
                                                for label, s in labels.items()},
                "live_account_windows": [], "truncation_risk_reported_by_source": executed.get("truncation_risk")}
    accounts = overlay.get("accounts")
    counts = {}
    for label, s in labels.items():
        rows = [r for r in objects(accounts) if pair(r) == pair(s)]
        counts[label] = rows[0].get("returned_count") if len(rows) == 1 else None
    return {"source_artifact": f"output/{LIVE_OVERLAY.name}", "as_of": overlay.get("generated_at"),
            "executed_transaction_counts": counts, "live_account_windows": accounts,
            "truncation_risk_reported_by_source": window_risk(overlay, scope)}


def build_audit(clean: dict, history: dict, t1: dict, *, generated_at: str | None = None,
                live_overlay: dict | None = None, scope: GovernanceScope | None = None) -> dict:
    scope = scope or get_governance_scope()
    generated_at = datetime.now(ZONE).isoformat(timespec="seconds") if generated_at is None else generated_at
    labels = scope_labels(scope)
    inventories, exits, source_errors = references(clean, t1, scope)
    historical = obj(clean.get("historical_transaction_reconciliation"))
    accounts = obj(history.get("accounts"))
    history_stamp, stamped, generated = (instant(v) for v in (history.get("generated_at"), t1.get("as_of"), generated_at))
    if (set(accounts) != set(labels) or not history_stamp or not stamped or not generated
            or not history_stamp <= stamped <= generated
            or not (period := period_dates(history.get("source_period"))) or period[1] > history_stamp.date()
            or history.get("source_period") != historical.get("period")
            or historical.get("raw_values_retained") is not True
            or not (history.get("identity_caveat") or historical.get("identity_caveat"))
            or not count(obj(clean.get("validation")).get("history_unmatched_rows"))
            or clean["validation"]["history_unmatched_rows"] != 0):
        source_errors.append("historical scope, period or reconciliation missing")
    total = sum(map(len, inventories.values()))
    if (not count(history_count := obj(history.get("validation")).get("account_position_rows")) or history_count != total
            or not count(clean_count := obj(clean.get("validation")).get("history_account_position_rows_reconciled"))
            or clean_count != total):
        source_errors.append("historical source position counts do not match exact inventory")
    account_rows, summaries = [], {}
    for label, s in labels.items():
        account = obj(accounts.get(label))
        rows = objects(account.get("rows"))
        if (contradicts(account, s) or not isinstance(account.get("rows"), list) or not count(account.get("current_position_rows"))
                or account["current_position_rows"] != len(rows) or len(rows) != len(inventories[label])
                or any(r.get("account") != label or contradicts(r, s) or not isinstance(r.get("orderbook_id"), str)
                       or r["orderbook_id"] not in inventories[label]
                       or inventories[label][r["orderbook_id"]] != r.get("instrument")
                       or not r.get("raw") or not r.get("exact_text_dedup_floor") for r in rows)
                or len({r["orderbook_id"] for r in rows}) != len(rows)):
            source_errors.append(f"historical account-position coverage mismatch for {label}")
        account_rows.extend({**s, "account_label": label, **{k: row.get(k) for k in (
            "instrument", "orderbook_id", "raw", "exact_text_dedup_floor", "duplicate_rows_removed")}} for row in rows)
        summaries[label] = {**{k: v for k, v in account.items() if k != "rows"}, **s,
                            "position_rows_with_transaction_summary": len(rows)}

    overlay = obj(live_overlay)
    probe = obj(overlay.get("latest_scoped_probe"))
    probe_stamp = instant(probe.get("generated_at"))
    retained_probe = probe if probe_stamp and generated and probe_stamp <= generated else None
    issues = [*source_errors, *live_evidence(overlay, scope, exits, history.get("source_period"),
                                              t1.get("as_of"), generated_at)]
    live = not issues
    recent = recent_source(live_overlay, t1, scope)
    source_value = history.get("source") or historical.get("source")
    raw_exists = isinstance(source_value, str) and bool(source_value) and Path(source_value).is_file()
    blockers = [{"id": "TX1", "type": "HISTORICAL_RAW_SOURCE_UNAVAILABLE",
                 "condition_to_close": "Verify the raw source and row shape; a path alone is not evidence."}]
    if not live:
        blockers.extend([{"id": "TX2", "type": "RECENT_SCOPED_TRANSACTION_READBACK_REQUIRED",
                          "condition_to_close": "Refresh every configured account over the full explicit window."},
                         {"id": "TX3", "type": "SAME_DAY_BUY_FILL_ATTRIBUTION_REQUIRED",
                          "condition_to_close": "Reconcile each scoped exit against dated SELL and BUY evidence."}])
    return {
        "artifact": "PORTFOLIO_TRANSACTION_COVERAGE_AUDIT", "generated_at": generated_at, "timezone": ZONE.key,
        "scope": list(labels.values()), "authority": {"status": "READ_ONLY_MEASUREMENT", **dict.fromkeys(AUTHORITY_FIELDS, False)},
        "status": INCOMPLETE if source_errors else LIVE if live else HISTORICAL,
        "freshness": {"current_live_verified": live, "historical_summary_as_of": history.get("generated_at"),
                      "historical_period": history.get("source_period"), "recent_overlay_as_of": recent["as_of"],
                      "latest_scoped_probe": retained_probe,
                      "requires_new_scoped_live_refresh_before_action": not live, "live_window": overlay.get("window"),
                      "evidence_gaps": issues},
        "historical_source": {"path": source_value, "exists_in_current_workspace": raw_exists, "raw_rows_available": False,
                              "raw_values_retained": historical.get("raw_values_retained") is True,
                              "identity_caveat": history.get("identity_caveat") or historical.get("identity_caveat"),
                              "primary_strategy_basis": history.get("primary_strategy_basis") or historical.get("primary_strategy_basis")},
        "historical_account_summary": summaries, "historical_account_position_rows": account_rows,
        "recent_transaction_evidence": {**recent, "manual_exits_as_of": t1.get("as_of"), "manual_exit_rows": exits},
        "same_day_buy_fill_review": {"status": PROVEN if live else UNPROVEN,
                                     "same_day_buy_fill_rows": overlay["manual_exit_date_checks"] if live else None,
                                     "requires_new_scoped_live_transaction_read": not live},
        "validation": {"exact_account_scope": list(labels.values()), "historical_account_position_rows": len(account_rows),
                       "historical_expected_account_position_rows": total,
                       "history_unmatched_rows": obj(clean.get("validation")).get("history_unmatched_rows"),
                       "historical_account_rows": {k: v["position_rows_with_transaction_summary"] for k, v in summaries.items()},
                       "recent_manual_exit_rows": len(exits), "source_raw_rows_available": False,
                       "same_day_buy_fill_attribution": PROVEN if live else "REQUIRES_NEW_SCOPED_LIVE_REFRESH",
                       "requires_new_scoped_live_refresh_before_action": not live},
        "completion_blockers": blockers,
    }


def main() -> int:
    live_overlay = read_json(LIVE_OVERLAY) if LIVE_OVERLAY.exists() else None
    payload = build_audit(read_json(CLEAN), read_json(HISTORY), read_json(T1), live_overlay=live_overlay)
    OUTPUT.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"[transaction-coverage] wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
