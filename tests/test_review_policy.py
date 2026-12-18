from datetime import datetime

import pytest

from avanza_mcp.review_policy import parse_active_schedule, review_policy


NOW = datetime.fromisoformat("2026-03-12T14:00:00Z")
SCOPE = {"tenant_session_id": "test-tenant", "account_id": "test-account"}
SOURCE = {
    "source_ref": "policy-source",
    "source_sha256": "a" * 64,
    "observed_at": "2026-03-12T12:00:00Z",
    "expires_at": "2026-03-20T12:00:00Z",
}


def mandate(key="m1", **changes):
    return {**SCOPE, **SOURCE, "id": key, "rule": "review", "restriction": "manual_only",
            "effective_at": "2026-03-10T00:00:00Z", **changes}


def scheduled(key="s1", **changes):
    return {**SCOPE, **SOURCE, "source_ref": "schedule-source", "id": key,
            "status": "PENDING", "due_at": "2026-03-13T14:00:00Z", **changes}


def policy(**changes):
    return {**SCOPE, "orderbook_ids": ["X", "Y"], "mandates": [mandate()],
            "schedule": [scheduled()], **changes}


def evaluate(**changes):
    return review_policy(policy(**changes), as_of=NOW)


def test_exact_account_and_global_restrictions_and_source_coverage():
    global_rule = {**SOURCE, "id": "global", "scope": "global", "rule": "oversight",
                   "restriction": "verify", "effective_at": "2026-03-08T12:00:00Z"}
    result = evaluate(mandates=[global_rule, mandate(), mandate("other", account_id="unrelated"),
                                 mandate("specific", orderbook_id="Y", rule="records")],
                      required_source_refs=["policy-source", "schedule-source"])
    assert result["blockers"] == []
    assert result["trade_authority"] is result["broker_mutation"] is result["completion_verified"] is False
    assert [r["id"] for r in result["by_book"]["X"]["restrictions"]] == ["global", "m1"]
    assert [r["id"] for r in result["by_book"]["Y"]["restrictions"]] == ["global", "m1", "specific"]
    assert result["sources"] == [{"source_ref": ref, "source_sha256": "a" * 64}
                                 for ref in ("policy-source", "schedule-source")]
    assert result["by_book"]["X"]["next_review_at"] == "2026-03-13T14:00:00+00:00"


def test_conflicts_and_fingerprints_are_local_order_independent_and_content_sensitive():
    rows = [mandate(), mandate("x", orderbook_id="X", restriction="independent_check")]
    queue = [scheduled(), scheduled("s2", orderbook_id="X", due_at="2026-03-13T13:00:00Z")]
    result = evaluate(mandates=rows, schedule=queue)
    assert result == evaluate(orderbook_ids=["Y", "X"], mandates=rows[::-1], schedule=queue[::-1])
    assert result["conflicts"][0]["ids"] == ["m1", "x"]
    assert result["by_book"]["X"]["blockers"] == ["mandate_conflict"]
    assert result["by_book"]["Y"]["blockers"] == []
    assert result["by_book"]["X"]["next_review_at"] == "2026-03-13T13:00:00+00:00"
    queue[1]["due_at"] = "2026-03-13T13:30:00Z"
    changed = evaluate(mandates=rows, schedule=queue)
    assert result["by_book"]["Y"] == changed["by_book"]["Y"]
    assert (result["by_book"]["X"]["dependency_fingerprint"]
            != changed["by_book"]["X"]["dependency_fingerprint"])


def test_supersession_chain_never_revives_old_rules_and_tracks_future_effective_time():
    rows = [mandate(), mandate("next", restriction="independent_check", supersedes=["m1"],
                               effective_at="2026-03-12T15:00:00Z", expires_at="2026-03-12T16:00:00Z")]
    current = evaluate(mandates=rows)["by_book"]["X"]
    assert [r["id"] for r in current["restrictions"]] == ["m1"]
    assert current["next_review_at"] == "2026-03-12T15:00:00+00:00"
    active = review_policy(policy(mandates=rows), as_of=NOW.replace(hour=15))["by_book"]["X"]
    assert [r["id"] for r in active["restrictions"]] == ["next"]
    assert active["next_review_at"] == "2026-03-12T16:00:00+00:00"
    expired = review_policy(policy(mandates=rows), as_of=NOW.replace(hour=16))["by_book"]["X"]
    assert expired["restrictions"] == []
    assert "mandate_expired" in expired["blockers"]


@pytest.mark.parametrize(("rows", "reason"), [
    ([mandate(), mandate()], "mandate_duplicate_id"),
    ([mandate(supersedes=["m2"]), mandate("m2", supersedes=["m1"])], "supersession_cycle"),
    ([mandate(supersedes=["m1"])], "supersession_cycle"),
    ([mandate(supersedes=["unknown"])], "supersession_invalid"),
    ([mandate(), mandate("m2", supersedes=["m1", "m1"])], "duplicate_supersedes"),
    ([mandate(), mandate("m2", supersedes=["m1"], orderbook_id="X")], "supersession_invalid"),
    ([mandate(scope="global")], "invalid_scope"),
    ([mandate(restriction="this prose says it is fine")], "mandate_unstructured"),
])
def test_ambiguous_mandates_do_not_silently_supersede(rows, reason):
    result = evaluate(mandates=rows)
    assert reason in result["blockers"]
    assert result["ambiguous"] or result["conflicts"]
    if reason == "supersession_invalid" and len(rows) == 1:
        assert result["uncovered_references"] == ["unknown"]
    if len(rows) == 2 and rows[0] == mandate() and rows[1] != rows[0]:
        assert [r["id"] for r in result["by_book"]["X"]["restrictions"]] == ["m1"]


def test_competing_supersessions_are_not_resolved_by_record_order():
    rows = [mandate(), mandate("a", supersedes=["m1"]), mandate("b", supersedes=["m1"])]
    result = evaluate(mandates=rows)
    assert result == evaluate(mandates=rows[::-1])
    assert result["conflicts"][0]["ids"] == ["a", "b"]
    assert "supersession_conflict" in result["blockers"]


def test_invalid_or_uncovered_sources_and_missing_ledgers_block_review():
    empty = review_policy({**SCOPE, "orderbook_ids": ["X"]}, as_of=NOW)
    assert {"mandate_missing", "schedule_missing"} <= set(empty["blockers"])
    assert empty["by_book"]["X"]["next_review_at"] is None
    result = evaluate(required_source_refs=["missing", "policy-source"],
                      mandates=[mandate(source_sha256="not-a-hash")])
    assert result["uncovered_references"] == ["missing", "policy-source"]
    assert {"source_uncovered", "source_hash_invalid"} <= set(result["blockers"])
    conflict = evaluate(mandates=[mandate(), mandate("other", source_sha256="b" * 64)])
    assert "source_hash_conflict" in conflict["blockers"]


def test_due_windows_expiry_and_status_dispositions_are_not_completion():
    result = evaluate(schedule=[
        scheduled("due", due_at="2026-03-12T15:00:00+01:00"),
        scheduled("at-end", due_at="2026-03-12T13:00:00Z", due_until="2026-03-12T14:00:00Z"),
        scheduled("late", due_at="2026-03-12T13:59:59Z", status="WAITING_RELEASE"),
        scheduled("stale", expires_at=NOW.isoformat()),
        scheduled("future", observed_at="2026-03-12T14:01:00Z"),
        scheduled("terminal", status="COMPLETED"), scheduled("contradiction", status="DUE"),
        scheduled("mismatch", disposition="COMPLETED"),
    ])
    assert [row["id"] for row in result["due"]] == ["at-end", "due"]
    assert [row["id"] for row in result["overdue"]] == ["late"]
    assert {row["id"]: row["reason"] for row in result["unknown"]} == {
        "future": "evidence_future", "stale": "schedule_evidence_expired",
        "terminal": "schedule_status_invalid", "contradiction": "schedule_status_conflict",
        "mismatch": "schedule_status_conflict",
    }
    assert {"schedule_due", "schedule_overdue", "schedule_unresolved"} <= set(result["blockers"])
    assert result["completion_verified"] is False


def test_duplicate_schedule_ids_and_future_mandate_evidence_fail_closed():
    result = evaluate(schedule=[scheduled(), scheduled(status="BLOCKED")],
                      mandates=[mandate(observed_at="2026-03-13T00:00:00Z")])
    assert {"schedule_duplicate_id", "evidence_future"} <= set(result["blockers"])
    assert result["by_book"]["X"]["schedule_ids"] == []
    assert result["by_book"]["X"]["restrictions"] == []


@pytest.mark.parametrize(("time", "valid"), [
    ("2026-11-01T01:30:00", False),  # repeated hour requires an explicit offset
    ("2026-11-01T01:30:00-04:00", True),
    ("2026-11-01T01:30:00-05:00", True),
    ("2026-03-08T02:30:00-05:00", False),  # spring gap, not a local instant
    ("2026-03-13T10:00:00-05:00", False),
    ("2026-03-13T10:00:00-03:60", False),
])
def test_explicit_timezone_and_dst_fold(time, valid):
    result = evaluate(schedule=[scheduled(due_at=time, timezone="America/New_York")])
    assert (not result["unknown"]) is valid


@pytest.mark.parametrize(("time", "valid"), [
    ("2026-03-12T13:30:00Z", True),  # US and Europe switch on different weekends
    ("2026-11-27T17:59:00Z", True),
    ("2026-11-27T18:00:00Z", False),
    ("2026-12-25T16:00:00Z", False),
    ("2027-01-04T16:00:00Z", False),  # no frozen calendar
])
def test_market_specific_windows_use_the_supported_venue_calendar(time, valid):
    result = evaluate(schedule=[scheduled(due_at=time, market="NYSE")])
    assert ("schedule_session_unverified" not in result["blockers"]) is valid


MARKDOWN = """# Synthetic schedule
## Active Schedule
| ID | Due window | Trigger | Account | Instrument | Planned review | Status | Last checked | Next check |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `s1` | 2026-03-13T14:00:00Z | check | test-account | all | review | `PENDING` | 2026-03-12T12:00:00Z | 2026-03-13T14:00:00Z |
## Completed Archive
| `old` | archive | not | part | of | the | `COMPLETED` | active | queue |
"""


def test_markdown_only_imports_active_section_and_requires_exact_evidence_binding():
    parsed = parse_active_schedule(MARKDOWN, as_of=NOW)
    assert [r["id"] for r in parsed["rows"]] == ["s1"]
    assert parsed["rows"][0]["status"] == "PENDING"
    result = evaluate(schedule_markdown=MARKDOWN, schedule=[])
    assert result["unknown"][0]["reason"] == "schedule_binding_missing"
    binding = scheduled(source_sha256=parsed["source_sha256"])
    assert evaluate(schedule_markdown=MARKDOWN, schedule=[binding])["blockers"] == []
    for key, value, reason in [("source_sha256", "0" * 64, "schedule_source_mismatch"),
                               ("status", "BLOCKED", "schedule_status_conflict"),
                               ("due_at", "2026-03-13T15:00:00Z", "schedule_time_conflict")]:
        result = evaluate(schedule_markdown=MARKDOWN, schedule=[{**binding, key: value}])
        assert reason in result["blockers"]


def test_schedule_prose_malformed_rows_and_missing_archive_do_not_disappear():
    prose = MARKDOWN.replace("2026-03-13T14:00:00Z", "at the next open")
    binding = scheduled(source_sha256=parse_active_schedule(prose, as_of=NOW)["source_sha256"])
    result = evaluate(schedule_markdown=prose, schedule=[binding])
    assert result["unknown"][0]["reason"] == "invalid_due_window"
    malformed = MARKDOWN.replace("## Completed Archive", "| `broken` |\n## Completed Archive")
    assert "schedule_row_malformed" in parse_active_schedule(malformed, as_of=NOW)["blockers"]
    assert "schedule_sections_invalid" in parse_active_schedule("## Active Schedule", as_of=NOW)["blockers"]
    with pytest.raises(ValueError, match="Aware as_of"):
        review_policy(policy(), as_of=NOW.replace(tzinfo=None))
