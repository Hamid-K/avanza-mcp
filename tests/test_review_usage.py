"""Synthetic OMP counters only. No installed OMP databases or session files."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from avanza_mcp.review_usage import review_usage


_SESSION = "deadbeef-0000-4000-8000-0123456789ab"
_ROOT = f"/synthetic/2026-01-03T11-00-00-100Z_{_SESSION}"
_MAIN = _ROOT + ".jsonl"
_WORKER = _ROOT + "/Advisor.jsonl"
_NOW = datetime(2026, 1, 3, 12, 0, tzinfo=UTC)
_END = int(_NOW.timestamp()) * 1000
_REQUEST = {
    "session_id": _SESSION,
    "started_at": (_NOW - timedelta(minutes=10)).isoformat(),
    "warn_usd": "0.30",
    "budget_usd": "1.00",
}


@pytest.fixture
def stats(tmp_path: Path) -> Path:
    path = tmp_path / "stats #1?mode=rwc.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE messages (
                session_file TEXT, folder TEXT, entry_id TEXT, timestamp INTEGER, agent_type TEXT,
                provider TEXT, model TEXT, purpose TEXT, input_tokens INTEGER, output_tokens INTEGER,
                cache_read_tokens INTEGER, cache_write_tokens INTEGER, total_tokens INTEGER,
                cost_unpriced INTEGER, cost_total REAL, sensitive_column TEXT DEFAULT 'never-export'
            );
            CREATE TABLE tool_calls (
                session_file TEXT, folder TEXT, entry_id TEXT, timestamp INTEGER, agent_type TEXT,
                provider TEXT, model TEXT, tool_name TEXT, args_chars INTEGER, result_chars INTEGER
            );
        """)
    return path


def _record(path: Path, *, session_file=_MAIN, folder="/synthetic", entry="first", at=_END,
            agent="main", model="alpha", purpose=None, cost=0.1, unpriced=0, calls=0) -> None:
    metadata = (session_file, folder, entry, at, agent, "synthetic", model)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,10,2,7,5,24,?,?,'never-export')
        """, (*metadata, purpose, unpriced, cost))
        for _ in range(calls):
            db.execute("INSERT INTO tool_calls VALUES (?,?,?,?,?,?,?,'private_tool',42,99)", metadata)


def _report(stats: Path, **options) -> dict:
    return review_usage(stats, {**_REQUEST, **options}, as_of=_NOW)


def test_exact_tree_time_boundaries_and_disjoint_usage(stats: Path) -> None:
    _record(stats, at=_END - 600000, calls=2)
    _record(stats, session_file=_WORKER, agent="subagent", model="beta", cost=0.2, calls=1)
    _record(stats, session_file=_ROOT + "/Advisor/__advisor.jsonl", agent="advisor", model="beta", cost=0.3)
    _record(stats, entry="probe", purpose="task-completion-probe", cost=0.4, calls=1)
    _record(stats, entry="before", at=_END - 600001, cost=100)
    _record(stats, entry="after", at=_END + 1, cost=100)
    for path in (
        _ROOT + "0.jsonl", _ROOT + "-other/Worker.jsonl", _ROOT + "/../Other.jsonl",
        _ROOT.replace("deadbeef", "deadbeed") + "/" + _ROOT.rsplit("/", 1)[1] + ".jsonl",
        _ROOT.replace("deadbeef", "deadbeed") + ".jsonl", f"/synthetic/other_{_SESSION}.jsonl",
    ):
        _record(stats, session_file=path, cost=100, calls=2)
    before = stats.read_bytes()
    result = _report(stats)
    assert stats.read_bytes() == before
    assert list(stats.parent.iterdir()) == [stats]
    assert result["blockers"] == []
    assert result["totals"] == {
        "messages": 4, "tool_calls": 4, "input_tokens": 40, "output_tokens": 8,
        "cache_read_tokens": 28, "cache_write_tokens": 20, "total_tokens": 96,
        "unpriced_messages": 0, "cost_usd": "1.0", "known_cost_usd": "1.0",
    }
    assert {key: (row["cost_usd"], row["tool_calls"]) for key, row in result["by_channel"].items()} == {
        "main": ("0.1", 2), "explicit_worker": ("0.2", 1), "automatic_review": ("0.3", 0), "probe": ("0.4", 1),
    }
    assert {key: row["cost_usd"] for key, row in result["by_model"].items()} == {
        "synthetic/alpha": "0.5", "synthetic/beta": "0.5",
    }
    assert result["optional_work"] == "STOP"
    assert result["required_safety_continues"] is True
    assert result["trade_authority"] is result["broker_mutation"] is False
    assert result["duplicates"]["optional_repeats"] == 0  # equal tool sizes are not evidence
    serialized = json.dumps(result, allow_nan=False)
    for private in (_SESSION, _MAIN, "never-export", "private_tool", "task-completion-probe"):
        assert private not in serialized


def test_warn_is_decimal_and_submillisecond_start_rounds_inward(stats: Path) -> None:
    _record(stats, entry="early", at=_END - 2, cost=100)
    _record(stats, entry="a", at=_END - 1, cost=0.1)
    _record(stats, entry="b", cost=0.2)
    start = (_NOW - timedelta(microseconds=1999)).isoformat()
    assert _report(stats, started_at=start)["optional_work"] == "WARN"
    assert _report(stats, started_at=start, warn_usd="0.30000000000000001")["optional_work"] == "OK"
    assert _report(stats, started_at=start, budget_usd="0.30")["optional_work"] == "STOP"


@pytest.mark.parametrize("cost,flag", [(0, 1), (12, 1), (None, 0), (0, None), (-1, 0), (float("inf"), 0)])
def test_unknown_prices_are_not_free(stats: Path, cost, flag) -> None:
    _record(stats, cost=0.125)
    _record(stats, cost=cost, unpriced=flag, entry="unknown")
    report = _report(stats)
    assert report["blockers"] == ["USAGE_UNPRICED"]
    assert report["totals"]["known_cost_usd"] == "0.125"
    assert report["totals"]["cost_usd"] is report["by_channel"]["main"]["cost_usd"] is None
    assert report["totals"]["unpriced_messages"] == 1
    assert report["optional_work"] == "STOP"
    assert report["required_safety_continues"] is True


def test_stale_and_incomplete_metrics_cannot_clear_budget(stats: Path) -> None:
    _record(stats, at=_END - 300000)
    fresh = _report(stats)
    assert fresh["optional_work"] == "OK"
    assert fresh["freshness"]["age_ms"] == 300000
    stale = review_usage(stats, _REQUEST, as_of=_NOW + timedelta(microseconds=1))
    assert stale["blockers"] == ["USAGE_STALE"]
    with closing(sqlite3.connect(stats)) as db, db:
        db.execute("UPDATE messages SET input_tokens=NULL, agent_type='unknown', model=NULL")
    result = _report(stats)
    assert result["blockers"] == ["USAGE_INCOMPLETE_TOKENS", "USAGE_UNKNOWN_CHANNEL", "USAGE_UNKNOWN_MODEL"]
    assert result["optional_work"] == "STOP"
    assert result["totals"]["cost_usd"] is None


@pytest.mark.parametrize("other", [
    {"folder": "/other"}, {"session_file": "/other" + _MAIN}, {"folder": "/other", "at": _END - 700000},
])
def test_ambiguous_root_or_project_never_combines_sessions(stats: Path, other: dict) -> None:
    _record(stats)
    _record(stats, **other)
    result = _report(stats)
    assert "USAGE_AMBIGUOUS_SESSION" in result["blockers"]
    assert result["by_model"] == {}
    assert result["totals"]["cost_usd"] is None
    assert result["optional_work"] == "STOP"


def test_missing_or_unreadable_data_never_creates_a_database(stats: Path) -> None:
    missing = stats.parent / "absent.db"
    damaged = stats.parent / "damaged.db"
    damaged.write_bytes(b"not a database")
    for path in (missing, stats, damaged):
        result = _report(path)
        assert result["optional_work"] == "STOP"
        assert "USAGE_MISSING_MESSAGES" in result["blockers"]
        assert result["totals"]["cost_usd"] is None
        assert result["freshness"]["age_ms"] is None
    assert not missing.exists()


def test_closed_wal_is_read_without_creating_sidecars(stats: Path) -> None:
    with closing(sqlite3.connect(stats)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
    _record(stats)
    before = tuple(stats.parent.iterdir())
    assert _report(stats)["optional_work"] == "OK"
    assert tuple(stats.parent.iterdir()) == before


def test_committed_wal_rows_count_without_writing_the_database(stats: Path) -> None:
    with closing(sqlite3.connect(stats)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("BEGIN")
        writer.execute("SELECT COUNT(*) FROM messages").fetchone()
        _record(stats, cost=1.5)
        wal = Path(f"{stats}-wal")
        before = stats.read_bytes(), wal.read_bytes()
        report = _report(stats)
        assert Decimal(report["totals"]["cost_usd"]) == Decimal("1.5")
        assert (stats.read_bytes(), wal.read_bytes()) == before


def test_missing_tool_data_does_not_discard_recorded_spend(stats: Path) -> None:
    _record(stats)
    with closing(sqlite3.connect(stats)) as writer:
        writer.execute("DROP TABLE tool_calls")
    result = _report(stats)
    assert result["blockers"] == ["USAGE_UNAVAILABLE"]
    assert result["totals"]["known_cost_usd"] == "0.1"
    assert result["totals"]["cost_usd"] is None
    assert result["optional_work"] == "STOP"


def _observation(offset: int, **overrides) -> dict:
    return {
        "tool": "synthetic_read", "actor": "worker", "purpose": "optional",
        "observed_at": (_NOW - timedelta(seconds=offset)).isoformat(),
        "scope_fingerprint": "a" * 64, "arguments_fingerprint": "b" * 64, "result_fingerprint": "c" * 64,
        **overrides,
    }


def test_duplicate_work_requires_equal_fingerprints_and_preserves_mandatory_reads(stats: Path) -> None:
    _record(stats)
    events = [
        _observation(9), _observation(8, actor="second"),
        _observation(7, actor="independent", purpose="independent_refresh"),
        _observation(6, purpose="readback"), _observation(5, purpose="required"),
        _observation(4, scope_fingerprint="d" * 64), _observation(3, arguments_fingerprint="e" * 64),
        _observation(2, result_fingerprint="f" * 64), _observation(1, tool="another"),
    ]
    result = _report(stats, observations=events[::-1])
    assert result["duplicates"] == {"observations": 9, "optional_repeats": 1, "mandatory_repeats": 3}
    assert "synthetic_read" not in json.dumps(result)
    assert result["required_safety_continues"] is True


@pytest.mark.parametrize("options", [
    {"session_id": _SESSION.upper()}, {"session_id": "*"}, {"started_at": "2026-01-01"},
    {"started_at": (_NOW + timedelta(seconds=1)).isoformat()}, {"budget_usd": 1.0},
    {"warn_usd": "1e-1"}, {"budget_usd": "NaN"}, {"budget_usd": "0.2"}, {"max_age_seconds": True},
    {"observations": [_observation(1, args="raw")]}, {"observations": [_observation(-1)]},
    {"observations": [_observation(1, purpose="misc")]}, {"observations": [_observation(1, result_fingerprint="?")]},
    {"observations": [_observation(1)] * 2}, {"prompt": "raw"},
])
def test_invalid_or_unscoped_requests_fail_closed(stats: Path, options: dict) -> None:
    with pytest.raises(ValueError):
        _report(stats, **options)
