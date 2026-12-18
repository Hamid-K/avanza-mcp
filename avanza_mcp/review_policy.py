"""Index structured restrictions and outstanding reviews; never authorize an action."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from graphlib import CycleError, TopologicalSorter
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .review_contract import digest, exact_scope, instant, require, text
from .venue_state import NEW_YORK, SUPPORTED_MARKETS, _exchange_session, _expected_calendar_kind

_ACTIVE = {"PENDING", "DUE", "WAITING_RELEASE", "WAITING_REVERSAL", "AWAITING_APPROVAL", "BLOCKED"}
_COLUMNS = ("id", "due_window", "trigger", "account", "instrument", "planned_review",
            "status", "last_checked", "next_check")
_NO_AUTHORITY = {"trade_authority": False, "broker_mutation": False, "completion_verified": False}
Row = dict[str, Any]


def _clock(as_of: datetime) -> datetime:
    require(isinstance(as_of, datetime) and as_of.utcoffset() is not None, "Aware as_of required.")
    return as_of.astimezone(UTC)


def parse_active_schedule(markdown: str, *, as_of: datetime) -> Row:
    """Import the nine-column active ledger, without inferring identity or dates from prose."""
    _clock(as_of)
    require(isinstance(markdown, str), "schedule_markdown must be text.")
    lines = [line.strip() for line in markdown.splitlines()]
    start, end = "## Active Schedule", "## Completed Archive"
    rows: list[Row] = []
    blockers: set[str] = set()
    if lines.count(start) != 1 or lines.count(end) != 1 or lines.index(start) >= lines.index(end):
        blockers.add("schedule_sections_invalid")
    else:
        for line in lines[lines.index(start) + 1:lines.index(end)]:
            if not line or line.startswith("#"):
                continue
            cells = [part.strip().removeprefix("`").removesuffix("`").strip()
                     for part in re.split(r"(?<!\\)\|", line[1:-1])]
            if not line.startswith("|") or not line.endswith("|") or len(cells) != len(_COLUMNS):
                blockers.add("schedule_row_malformed")
                continue
            if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                continue
            if cells[0].lower() == "id" and cells[6].lower() == "status":
                continue
            row = dict(zip(_COLUMNS, cells, strict=True))
            if not all(cells):
                blockers.add("schedule_row_incomplete")
            if row["status"] not in _ACTIVE:
                blockers.add("schedule_status_invalid")
            rows.append(row)
    if not rows:
        blockers.add("schedule_missing")
    if len({row["id"] for row in rows}) != len(rows):
        blockers.add("schedule_duplicate_id")
    return {**_NO_AUTHORITY, "source_sha256": hashlib.sha256(markdown.encode()).hexdigest(),
            "rows": sorted(rows, key=lambda row: (row["id"], digest(row))), "blockers": sorted(blockers)}


def _strings(value: Any, field_name: str) -> list[str]:
    require(isinstance(value, list), f"invalid_{field_name}")
    items = [text(item, field_name) for item in value]
    require(len(set(items)) == len(items), f"duplicate_{field_name}")
    return sorted(items)


def _time(row: Row, key: str) -> datetime:
    try:
        return instant(row.get(key), key)
    except ValueError as exc:
        raise ValueError(f"invalid_{key}") from exc


def _targets(row: Row, account: tuple[str, str], books: tuple[str, ...]) -> tuple[str, ...]:
    if row.get("scope") == "global":
        require(not {"tenant_session_id", "account_id", "orderbook_id"}.intersection(row), "invalid_scope")
        return books
    scope = exact_scope(row)
    if "orderbook_id" not in row:
        require(row.get("scope", "account") == "account", "invalid_scope")
        return books if scope == account else ()
    book = text(row["orderbook_id"], "orderbook_id")
    require("*" not in book and row.get("scope", "book") == "book", "invalid_scope")
    return (book,) if scope == account and book in books else ()


def _window(row: Row, ledger: Row | None) -> tuple[datetime, datetime]:
    start = _time(row, "due_at")
    end = _time(row, "due_until") if "due_until" in row else start
    require(start <= end, "schedule_window_invalid")
    if "timezone" in row:
        try:
            zone = ZoneInfo(text(row["timezone"], "timezone"))
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("schedule_timezone_invalid") from exc
        for key in ("due_at", "due_until"):
            if key in row:
                stamp = datetime.fromisoformat(row[key])
                require(stamp.astimezone(zone).utcoffset() == stamp.utcoffset(), "schedule_offset_mismatch")
    if "market" in row:
        require(text(row["market"], "market") in SUPPORTED_MARKETS, "schedule_market_unknown")
        local = start.astimezone(NEW_YORK)
        state, _, close = _exchange_session(local, _expected_calendar_kind(local.date()))
        require(state == "REGULAR" and close is not None and end < close, "schedule_session_unverified")
    if ledger is not None:
        require(row["source_sha256"] == ledger["source_sha256"], "schedule_source_mismatch")
        bound = ledger["by_id"].get(row["id"])
        require(bound is not None and row["id"] not in ledger["duplicates"], "schedule_binding_missing")
        require(bound["status"] == row["status"], "schedule_status_conflict")
        require(bound["account"] == row.get("account_id", "global")
                and bound["instrument"] == row.get("orderbook_id", "all"), "schedule_scope_conflict")
        require(_time(bound, "last_checked") == _time(row, "observed_at"), "schedule_observation_conflict")
        require(_time(bound, "due_window") == start and _time(bound, "next_check") == start,
                "schedule_time_conflict")
    return start, end


@dataclass
class _Book:
    blockers: set[str] = field(default_factory=set)
    deadlines: list[datetime] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    restrictions: list[Row] = field(default_factory=list)
    schedule: dict[str, str] = field(default_factory=dict)

    def result(self, account: tuple[str, str], book: str) -> Row:
        if not self.restrictions:
            self.blockers.add("mandate_coverage_missing")
        if not self.schedule:
            self.blockers.add("schedule_coverage_missing")
        blockers = sorted(self.blockers)
        deadline = min(self.deadlines).isoformat() if self.deadlines else None
        self.restrictions.sort(key=lambda row: row["id"])
        fingerprint = digest([account, book, sorted(self.dependencies), self.restrictions,
                              self.schedule, blockers, deadline])
        return {"dependency_fingerprint": fingerprint, "next_review_at": deadline, "blockers": blockers,
                "restrictions": self.restrictions, "schedule_ids": sorted(self.schedule)}


@dataclass
class _Index:
    books: dict[str, _Book]
    now: datetime
    conflicts: list[Row] = field(default_factory=list)
    ambiguous: list[Row] = field(default_factory=list)
    uncovered: set[str] = field(default_factory=set)
    due: list[Row] = field(default_factory=list)
    overdue: list[Row] = field(default_factory=list)
    unknown: list[Row] = field(default_factory=list)

    def block(self, targets: tuple[str, ...], code: str) -> None:
        for book in targets:
            self.books[book].blockers.add(code)

    def reject(self, kind: str, key: str | None, targets: tuple[str, ...], code: str) -> None:
        self.block(targets, code)
        issue = {"kind": kind, "id": key, "orderbook_ids": list(targets), "reason": code}
        if "conflict" in code or "duplicate" in code:
            self.conflicts.append(issue)
        else:
            self.ambiguous.append(issue)
        if kind == "schedule":
            self.unknown.append(issue)

    def schedule_row(self, row: Row, targets: tuple[str, ...], expiry: datetime, ledger: Row | None) -> None:
        status = text(row.get("status"), "status")
        require(status in _ACTIVE, "schedule_status_invalid")
        require(row.get("disposition", status) == status, "schedule_status_conflict")
        start, end = _window(row, ledger)
        if "effective_at" in row:
            require(_time(row, "effective_at") <= min(self.now, start), "schedule_not_effective")
        require(self.now < expiry, "schedule_evidence_expired")
        require(status != "DUE" or self.now >= start, "schedule_status_conflict")
        state = "upcoming"
        if self.now >= start:
            if status not in {"PENDING", "DUE"}:
                self.block(targets, "schedule_unresolved")
            state = "overdue" if self.now > end else "due"
            self.block(targets, f"schedule_{state}")
            (self.overdue if state == "overdue" else self.due).append({
                "id": row["id"], "status": status, "due_at": start.isoformat(), "due_until": end.isoformat(),
                "source_ref": row["source_ref"], "orderbook_ids": list(targets),
            })
        for book in targets:
            self.books[book].schedule[row["id"]] = state
            self.books[book].deadlines.extend((start, expiry))


def _mandates(index: _Index, records: dict[str, Row]) -> None:
    # Process predecessors before allowing any successor to suppress them. A cycle
    # and every row depending on that cycle remain unresolved, not last-write-wins.
    graph = TopologicalSorter({key: record["supersedes"] for key, record in records.items()})
    try:
        graph.prepare()
    except CycleError:
        pass  # get_ready still returns the independent, acyclic portion of the graph.
    processed: set[str] = set()
    valid: set[str] = set()
    replaced: set[str] = set()
    while graph.is_active():
        ready = graph.get_ready()
        for key in ready:
            if key not in records:
                index.uncovered.add(key)
                continue
            processed.add(key)
            record = records[key]
            parents = record["supersedes"]
            if any(parent not in valid or records[parent]["identity"] != record["identity"]
                   or records[parent]["effective"] > record["effective"] for parent in parents):
                index.reject("mandate", key, record["targets"], "supersession_invalid")
                continue
            valid.add(key)
            if record["effective"] <= index.now:
                replaced.update(parents)
        graph.done(*ready)
    for key in records.keys() - processed:
        index.reject("mandate", key, records[key]["targets"], "supersession_cycle")
    successors: dict[str, list[str]] = defaultdict(list)
    for key in sorted(valid - replaced):
        record = records[key]
        if record["effective"] <= index.now:
            for parent in record["supersedes"]:
                successors[parent].append(key)
        if record["expiry"] <= index.now:
            index.reject("mandate", key, record["targets"], "mandate_expired")
            continue
        for book in record["targets"]:
            state = index.books[book]
            if record["effective"] > index.now:
                state.deadlines.append(record["effective"])
            else:
                state.deadlines.append(record["expiry"])
                state.restrictions.append(record["restriction"])
    for parent, ids in successors.items():
        if len(ids) > 1:
            targets = records[parent]["targets"]
            index.block(targets, "supersession_conflict")
            index.conflicts.append({"kind": "mandate", "id": parent, "ids": ids,
                                    "orderbook_ids": list(targets), "reason": "supersession_conflict"})
    for book, state in index.books.items():
        rules: dict[str, set[str]] = defaultdict(set)
        for item in state.restrictions:
            rules[item["rule"]].add(item["restriction"])
        for rule, values in rules.items():
            if len(values) > 1:
                state.blockers.add("mandate_conflict")
                index.conflicts.append({"kind": "mandate", "rule": rule, "orderbook_ids": [book],
                                        "ids": [r["id"] for r in state.restrictions if r["rule"] == rule],
                                        "reason": "mandate_conflict"})


def review_policy(policy: dict, *, as_of: datetime) -> dict:
    """Evaluate exact, account-wide and explicitly global records at a frozen instant.

    Source hashes are declarations for the caller to verify against approved files.
    If a scheduler document is supplied, every active row needs a matching structured
    binding and its whole-document digest is checked here as well.
    """
    account = exact_scope(policy)
    books = tuple(_strings(policy.get("orderbook_ids"), "orderbook_ids"))
    require(books and all("*" not in book for book in books), "Exact orderbook IDs required.")
    index = _Index({book: _Book() for book in books}, _clock(as_of))
    required = _strings(policy.get("required_source_refs", []), "required_source_refs")
    if required:
        required_digest = digest(required)
        for state in index.books.values():
            state.dependencies.append(required_digest)
    ledger = None
    if "schedule_markdown" in policy:
        ledger = parse_active_schedule(policy["schedule_markdown"], as_of=as_of)
        for code in ledger["blockers"]:
            index.block(books, code)
        counts = Counter(row["id"] for row in ledger["rows"])
        ledger["duplicates"] = {key for key, count in counts.items() if count > 1}
        ledger["by_id"] = {row["id"]: row for row in ledger["rows"]}
        for state in index.books.values():
            state.dependencies.append(ledger["source_sha256"])
    mandates: dict[str, Row] = {}
    sources: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    covered: set[str] = set()
    for kind, field_name in (("mandate", "mandates"), ("schedule", "schedule")):
        rows = policy.get(field_name)
        if not isinstance(rows, list) or not rows:
            index.block(books, f"{kind}_missing")
            rows = []
        ids = Counter(row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str))
        if kind == "schedule" and ledger is not None:
            for key in ledger["by_id"].keys() - ids.keys():
                index.reject(kind, key, books, "schedule_binding_missing")
        for row in rows:
            targets = books
            key = None
            try:
                require(isinstance(row, dict), f"{kind}_invalid")
                key = text(row.get("id"), "id")
                targets = _targets(row, account, books)
                if not targets:
                    continue
                require(ids[key] == 1, f"{kind}_duplicate_id")
                source = text(row.get("source_ref"), "source_ref")
                sha = text(row.get("source_sha256"), "source_sha256")
                require(re.fullmatch(r"[0-9a-f]{64}", sha), "source_hash_invalid")
                sources[source][sha].update(targets)
                observed, expiry = _time(row, "observed_at"), _time(row, "expires_at")
                require(observed <= index.now, "evidence_future")
                require(observed < expiry, "evidence_interval_invalid")
                if kind == "schedule":
                    index.schedule_row(row, targets, expiry, ledger)
                else:
                    effective = _time(row, "effective_at")
                    require(effective < expiry, "mandate_interval_invalid")
                    for token in ("rule", "restriction"):
                        require(re.fullmatch(r"[\w.:-]+", text(row.get(token), token)), "mandate_unstructured")
                    parents = _strings(row.get("supersedes", []), "supersedes")
                    row = {**row, "supersedes": parents}
                    mandates[key] = {
                        "targets": targets, "effective": effective, "expiry": expiry, "supersedes": parents,
                        "identity": (row.get("scope") == "global", row.get("orderbook_id"), row["rule"]),
                        "restriction": {name: row[name] for name in ("id", "rule", "restriction", "source_ref",
                                                                    "source_sha256", "effective_at", "expires_at")},
                    }
                if index.now < expiry:
                    covered.add(source)
            except ValueError as exc:
                code = str(exc)
                index.reject(kind, key, targets, code if re.fullmatch("[a-z_]+", code) else f"{kind}_invalid")
            fingerprint = digest([kind, row])
            for book in targets:
                index.books[book].dependencies.append(fingerprint)
    _mandates(index, mandates)
    for source, hashes in sources.items():
        if len(hashes) > 1:
            index.reject("source", source, tuple(sorted(set().union(*hashes.values()))), "source_hash_conflict")
    missing = set(required) - covered
    if missing:
        index.uncovered.update(missing)
        index.block(books, "source_uncovered")
    by_book = {book: state.result(account, book) for book, state in index.books.items()}
    return {
        **_NO_AUTHORITY, "as_of": index.now.isoformat(), "by_book": by_book,
        "blockers": sorted(set().union(*(state.blockers for state in index.books.values()))),
        "sources": [{"source_ref": ref, "source_sha256": sha}
                    for ref in sorted(sources) for sha in sorted(sources[ref])],
        "uncovered_references": sorted(index.uncovered),
        "conflicts": sorted(index.conflicts, key=digest), "ambiguous": sorted(index.ambiguous, key=digest),
        "due": sorted(index.due, key=lambda row: row["id"]),
        "overdue": sorted(index.overdue, key=lambda row: row["id"]),
        "unknown": sorted(index.unknown, key=digest),
    }
