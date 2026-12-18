"""Read a bounded review's OMP counters, never transcript or tool payloads."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from math import isfinite
from pathlib import Path
from uuid import UUID

from .review_contract import instant, require, text

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MS = timedelta(milliseconds=1)
_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens")
_FINGERPRINTS = ("scope_fingerprint", "arguments_fingerprint", "result_fingerprint")
_PURPOSES = {"optional", "independent_refresh", "readback", "required"}
# OMP's timestamp prefix is ISO UTC with filesystem-safe separators.
_ROOT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}[:-][0-9]{2}[:-][0-9]{2}"
    r"(?:[.-][0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})_([0-9a-f-]{36})"
)


def _limit(request: dict, key: str) -> Decimal:
    value = text(request.get(key), key)
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value) is not None, f"invalid {key}")
    return Decimal(value)


def _duplicates(observations: list, start: datetime, end: datetime) -> dict:
    require(isinstance(observations, list), "observations must be a list")
    fields = {"tool", "actor", "purpose", "observed_at", *_FINGERPRINTS}
    events = set()
    for row in observations:
        require(isinstance(row, dict) and row.keys() == fields, "invalid observation fields")
        at = instant(row["observed_at"], "observed_at")
        require(start <= at <= end, "observation outside review")
        purpose = text(row["purpose"], "purpose")
        require(purpose in _PURPOSES, "invalid observation purpose")
        for field in _FINGERPRINTS:
            require(re.fullmatch(r"[0-9a-f]{64}", text(row[field], field)) is not None, "invalid fingerprint")
        key = (text(row["tool"], "tool"), *(row[field] for field in _FINGERPRINTS))
        event = (at, key, purpose == "optional", text(row["actor"], "actor"), purpose)
        require(event not in events, "replayed observation")
        events.add(event)

    # At equal timestamps, preserve mandatory work before considering optional reuse.
    seen = set()
    result = {"observations": len(events), "optional_repeats": 0, "mandatory_repeats": 0}
    for _, key, optional, _, _ in sorted(events):
        if key in seen:
            result["optional_repeats" if optional else "mandatory_repeats"] += 1
        seen.add(key)
    return result


def _session_root(path: str, session_id: str) -> str | None:
    if not isinstance(path, str) or not path.startswith("/") or not path.endswith(".jsonl"):
        return None
    parts = path[1:-6].split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    for index, part in enumerate(parts):
        match = _ROOT.fullmatch(part)
        if match:
            # Never reinterpret a descendant of a different session as a new root.
            return "/".join(parts[:index + 1]) if match[1] == session_id else None
    return None


def _channel(row: sqlite3.Row, probe: bool) -> str:
    if probe:
        return "probe"
    if row["agent_type"] == "advisor" or row["session_file"].endswith("/__advisor.jsonl"):
        return "automatic_review"
    return {"main": "main", "subagent": "explicit_worker"}.get(row["agent_type"], "unknown")


class _Totals:
    def __init__(self) -> None:
        self.counts = dict.fromkeys(("messages", "tool_calls", "unpriced_messages", *_TOKENS), 0)
        self.cost = Decimal(0)

    def report(self, incomplete: bool = False) -> dict:
        known = format(self.cost, "f")
        complete = self.counts["messages"] and not self.counts["unpriced_messages"] and not incomplete
        return {**self.counts, "known_cost_usd": known, "cost_usd": known if complete else None}


class _Usage:
    def __init__(self) -> None:
        self.total = _Totals()
        self.models: dict[str, _Totals] = defaultdict(_Totals)
        self.channels: dict[str, _Totals] = defaultdict(_Totals)
        self.gaps: set[str] = set()
        self.latest: int | None = None
        self.probes: set[tuple[str, str]] = set()
        self.message_files: set[str] = set()

    def record(self, row: sqlite3.Row, *, message: bool) -> None:
        timestamp = row["timestamp"]
        if not isinstance(timestamp, int):
            self.gaps.add("USAGE_INVALID_TIMESTAMP")
            return
        path = row["session_file"]
        entry = (path, row["entry_id"])
        if message:
            purpose = row["purpose"]
            probe = isinstance(purpose, str) and (purpose == "probe" or purpose.endswith("-probe"))
            if probe and row["entry_id"]:
                self.probes.add(entry)
        else:
            probe = entry in self.probes
        channel = _channel(row, probe)
        if channel == "unknown":
            self.gaps.add("USAGE_UNKNOWN_CHANNEL")
        provider, model = row["provider"], row["model"]
        if not all(isinstance(s, str) and s.strip() for s in (provider, model)) or "/" in provider:
            self.gaps.add("USAGE_UNKNOWN_MODEL")
            label = "unknown"
        else:
            label = f"{provider}/{model}"
        groups = self.total, self.models[label], self.channels[channel]
        if not message:
            if path not in self.message_files:
                self.gaps.add("USAGE_UNMATCHED_TOOL_CALLS")
            for group in groups:
                group.counts["tool_calls"] += 1
            return

        self.message_files.add(path)
        if self.latest is None or timestamp > self.latest:
            self.latest = timestamp
        for key in _TOKENS:
            count = row[key]
            if not isinstance(count, int) or count < 0:
                self.gaps.add("USAGE_INCOMPLETE_TOKENS")
                continue
            for group in groups:
                group.counts[key] += count
        cost = row["cost_total"]
        priced = row["cost_unpriced"] == 0 and isinstance(cost, (int, float)) and isfinite(cost) and cost >= 0
        amount = Decimal(str(cost)) if priced else None
        if amount is None:
            self.gaps.add("USAGE_UNPRICED")
        for group in groups:
            group.counts["messages"] += 1
            if amount is None:
                group.counts["unpriced_messages"] += 1
            else:
                group.cost += amount


def _snapshot(path: Path) -> tuple[int, int, int] | None:
    """Distinguish an idle file from a live WAL, without creating recovery files."""
    stat = path.stat()
    wal = Path(f"{path}-wal").exists()
    if wal != Path(f"{path}-shm").exists() or Path(f"{path}-journal").exists():
        raise sqlite3.OperationalError("incomplete SQLite snapshot")
    return None if wal else (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _read(db_path: Path, session_id: str, start: datetime, end: datetime) -> _Usage:
    usage = _Usage()
    identity = None
    # Round inward: an event one microsecond before started_at must not be billed.
    first, last = -((_EPOCH - start) // _MS), (end - _EPOCH) // _MS
    queries = (
        "SELECT session_file,folder,entry_id,timestamp,agent_type,provider,model,purpose,"
        "input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,total_tokens,"
        "cost_unpriced,cost_total FROM messages",
        "SELECT session_file,folder,entry_id,timestamp,agent_type,provider,model FROM tool_calls",
    )
    where = " WHERE instr(session_file, ?) > 0"
    try:
        path = db_path.resolve(strict=True)
        snapshot = _snapshot(path)
        # Ordinary mode=ro can create -wal and -shm for a closed WAL database.
        # Conversely immutable=1 on a live WAL would omit committed messages.
        uri = path.as_uri() + "?mode=ro" + ("&immutable=1" if snapshot else "")
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            roots: dict[str, str | None] = {}
            for index, query in enumerate(queries):
                for row in db.execute(query + where, (f"_{session_id}",)):
                    session_file = row["session_file"]
                    if session_file not in roots:
                        roots[session_file] = _session_root(session_file, session_id)
                    root = roots[session_file]
                    if root is None:
                        continue
                    # Identity must be unique even if one of the projects is idle this window.
                    folder = row["folder"]
                    if not isinstance(folder, str) or not folder.strip() or identity not in (None, (root, folder)):
                        usage = _Usage()
                        usage.gaps.add("USAGE_AMBIGUOUS_SESSION")
                        return usage
                    identity = (root, folder)
                    timestamp = row["timestamp"]
                    if not isinstance(timestamp, int) or first <= timestamp <= last:
                        usage.record(row, message=index == 0)
        if snapshot and snapshot != _snapshot(path):
            raise sqlite3.OperationalError("snapshot changed during read")
    except (OSError, sqlite3.Error):
        usage.gaps.add("USAGE_UNAVAILABLE")
    return usage


def review_usage(db_path: Path, request: dict, *, as_of: datetime) -> dict:
    """Report OMP-recorded usage, not provider billing or permission to skip safety work."""
    require(isinstance(as_of, datetime) and as_of.utcoffset() is not None, "aware as_of required")
    end = as_of.astimezone(UTC)
    fields = {"session_id", "started_at", "warn_usd", "budget_usd", "max_age_seconds", "observations"}
    require(isinstance(request, dict) and request.keys() <= fields, "invalid usage request")
    session_id = text(request.get("session_id"), "session_id")
    require(str(UUID(session_id)) == session_id, "canonical session_id required")
    start = instant(request.get("started_at"), "started_at")
    require(start <= end, "review starts after as_of")
    warn, budget = _limit(request, "warn_usd"), _limit(request, "budget_usd")
    require(warn <= budget, "warn_usd exceeds budget_usd")
    max_age = request.get("max_age_seconds", 300)
    require(type(max_age) is int and max_age > 0, "invalid max_age_seconds")
    duplicates = _duplicates(request.get("observations", []), start, end)

    with localcontext() as context:
        # Exact sums of SQLite REALs rendered as decimal strings, including subnormal values.
        context.prec = 700
        usage = _read(db_path, session_id, start, end)
    latest = _EPOCH + usage.latest * _MS if usage.latest is not None else None
    age_ms = (end - latest) // _MS if latest else None
    if latest is None:
        usage.gaps.add("USAGE_MISSING_MESSAGES")
    elif (end - latest) // timedelta(microseconds=1) > max_age * 1_000_000:
        usage.gaps.add("USAGE_STALE")
    status = "WARN" if usage.total.cost >= warn else "OK"
    if usage.gaps or usage.total.cost >= budget:
        status = "STOP"
    return {
        "as_of": end.isoformat(), "started_at": start.isoformat(),
        "warn_usd": format(warn, "f"), "budget_usd": format(budget, "f"),
        "totals": usage.total.report(incomplete=bool(usage.gaps)),
        "by_model": {name: group.report() for name, group in sorted(usage.models.items())},
        "by_channel": {name: group.report() for name, group in sorted(usage.channels.items())},
        "freshness": {"latest_message_at": latest.isoformat() if latest else None,
                      "age_ms": age_ms, "max_age_seconds": max_age},
        "duplicates": duplicates, "optional_work": status, "required_safety_continues": True,
        "blockers": sorted(usage.gaps), "trade_authority": False, "broker_mutation": False,
    }
