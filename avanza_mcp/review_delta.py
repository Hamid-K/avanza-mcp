"""Content-bound comparison of complete observations; never a source of live state."""

from datetime import datetime, timedelta
from typing import Any

from .review_contract import digest, exact_scope, instant, require, text

# Only these fields are part of the content hash. Source timestamps are still
# bound to the receipt, but must not turn every refresh into a change.
_CONTENT = ("schema_version", "tenant_session_id", "account_id", "audit_complete", "audit_governance_complete",
            "safety", "buying_power_sek", "fund_orders", "transaction_window", "blockers", "rows")
_SOURCES = {"portfolio", "stoplosses", "open_orders", "transactions", "overview"}


def receipt(capture: dict) -> str:
    return digest([capture["evidence_fingerprint"], capture["captured_at"], capture["sources"]])


def verify_capture(capture: dict, *, as_of: datetime, max_age_seconds: int) -> list[str]:
    """Reject partial, modified and future captures. Expired ones remain visible as blocked."""
    exact_scope(capture)
    require(capture.get("view") == "full" and type(capture.get("schema_version")) is int
            and capture["schema_version"] == 1 and capture.get("trade_authority") is False
            and capture.get("broker_mutation") is False and capture.get("governance_review_eligible") is False
            and capture.get("snapshot_atomic") is False, "Expected a complete, read-only portfolio capture.")
    require(all(key in capture for key in _CONTENT) and isinstance(capture["rows"], list)
            and digest({key: capture[key] for key in _CONTENT}) == capture.get("evidence_fingerprint"),
            "Portfolio evidence fingerprint mismatch.")
    require(capture.get("book_count") == capture.get("returned_count") == len(capture["rows"]),
            "Incomplete portfolio review row coverage.")
    source_map = capture.get("sources")
    require(isinstance(source_map, dict) and source_map.keys() == _SOURCES, "Incomplete review source list.")
    stamp = instant(capture.get("captured_at"), "captured_at")
    require(stamp <= as_of and receipt(capture) == capture.get("receipt_sha256"), "Future or altered capture receipt.")
    require(type(max_age_seconds) is int and 0 < max_age_seconds <= 86400, "Invalid source age bound.")
    blockers = []
    for key in sorted(source_map):
        source = source_map[key]
        require(isinstance(source, dict) and source.get("available") is True and source.get("from_cache") is False,
                "Missing or cached review source.")
        observed = instant(source.get("as_of"), "source.as_of")
        require(observed <= stamp, "Source postdates the capture.")
        if as_of - observed >= timedelta(seconds=max_age_seconds):
            blockers.append(f"STALE_{key.upper()}")
    return blockers


def comparison_index(capture: dict, *, dependencies: dict[str, str] | None = None) -> dict:
    """The caller retains only hashes; an old observation is never replayed as current."""
    rows = capture["rows"]
    books = {text(row.get("orderbook_id"), "orderbook_id"): digest(row) for row in rows}
    require(len(books) == len(rows), "Duplicate review book.")
    shared = digest({key: capture[key] for key in ("safety", "buying_power_sek", "fund_orders", "transaction_window", "blockers")})
    return {"scope": list(exact_scope(capture)), "fingerprint": capture["evidence_fingerprint"],
            "shared": shared, "books": books, "dependencies": dependencies or {}}


def changes(current: dict, previous: dict | None, due: set[str]) -> dict:
    """Every due or unresolved book is queued, even with byte-identical inputs."""
    if previous is not None:
        require(previous["scope"] == current["scope"], "Comparison scope changed.")
    before = previous["books"] if previous else {}
    shared_changed = bool(previous and previous["shared"] != current["shared"])
    reasons = {}
    for book, fingerprint in sorted(current["books"].items()):
        why = []
        if book not in before:
            why.append("NEW")
        elif fingerprint != before[book]:
            why.append("EVIDENCE_CHANGED")
        if shared_changed:
            why.append("ACCOUNT_CHANGED")
        if previous and previous["dependencies"].get(book) != current["dependencies"].get(book):
            why.append("DEPENDENCY_CHANGED")
        if book in due:
            why.append("REVIEW_REQUIRED")
        if why:
            reasons[book] = why
    removed = sorted(before.keys() - current["books"].keys())
    return {"baseline_found": previous is not None, "reasons": reasons, "removed_orderbook_ids": removed,
            "unchanged_count": len(current["books"]) - len(reasons)}


def project_capture(capture: dict, request: dict, indexes: dict[str, dict]) -> dict:
    current = comparison_index(capture)
    previous = indexes.get(request.get("previous_fingerprint"))
    global_gap = set(capture["blockers"]) - {"ACCOUNT_AUDIT_INCOMPLETE"}
    due = {r["orderbook_id"] for r in capture["rows"] if r["blockers"] or global_gap}
    delta = changes(current, previous, due)
    key = current["fingerprint"]
    # Bound memory per exact UI account. Eviction or a new login causes a full review.
    prior = indexes.pop(key, {})
    if len(indexes) >= 8:
        indexes.pop(next(iter(indexes)))
    capture["receipt_sha256"] = receipt(capture)
    receipts = prior.get("receipts", {})
    receipts[capture["receipt_sha256"]] = capture["captured_at"]
    if len(receipts) > 8:
        receipts.pop(next(iter(receipts)))
    indexes[key] = {**current, "receipts": receipts}
    capture["changes"] = delta
    capture["book_count"] = len(capture["rows"])
    capture["observation"] = {
        "tool": "avanza_portfolio_review", "observed_at": capture["captured_at"],
        "scope_fingerprint": digest(current["scope"]), "arguments_fingerprint": digest(capture["transaction_window"]),
        "result_fingerprint": key,
    }
    if request.get("view") == "changes" and previous is not None:
        capture["rows"] = [row for row in capture["rows"] if row["orderbook_id"] in delta["reasons"]]
        capture["view"] = "changes"
    capture["returned_count"] = len(capture["rows"])
    return capture


def packet_evidence(capture: dict, dependency_fingerprint: str, *, blockers: list[str],
                    books: list[str] | None = None) -> dict[str, Any]:
    """Bind every review to the full shared account and the pinned policy/lifecycle inputs."""
    require(isinstance(dependency_fingerprint, str) and len(dependency_fingerprint) == 64
            and all(c in "0123456789abcdef" for c in dependency_fingerprint), "Invalid dependency_fingerprint.")
    require(capture["view"] == "full", "A delta cannot establish complete decision coverage.")
    rows = capture["rows"]
    scope = {"tenant_session_id": capture["tenant_session_id"], "account_id": capture["account_id"]}
    return {
        **scope, "captured_at": capture["captured_at"],
        "evidence_fingerprint": digest([capture["evidence_fingerprint"], dependency_fingerprint]),
        "orderbook_ids": sorted(books if books is not None else (r["orderbook_id"] for r in rows)),
        "blockers": sorted(set(blockers).union(capture["blockers"], *(r["blockers"] for r in rows))),
        "stops": [{**s, "orderbook_id": r["orderbook_id"]} for r in rows for s in r["stops"] if s["status"] == "ACTIVE"],
        "orders": [{**o, "orderbook_id": r["orderbook_id"]} for r in rows for o in r["orders"] if o["remaining"]],
    }
