"""Exercise the actual publication, enrichment and verification readers on synthetic bytes."""

import json
from datetime import datetime, timedelta
from pathlib import Path
import sys

import pytest

from scripts import enrich_goal_completion_transaction_gate as enrichment
from scripts import verify_buyback_ladder_artifact as ladder
from scripts import verify_goal_completion_audit as verifier
from scripts.enrich_r17_economic_classification import publish_five_role_governance_release
from tests.test_goal_completion_audit import complete_payload, pinned_five_role_release
from tests.test_verification_workflow import evidence_hashes


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    root, pinned = pinned_five_role_release(tmp_path)
    original = tmp_path / "historical.json"
    original.write_text(json.dumps(complete_payload()))
    audit = tmp_path / "audit.json"
    pin = ["--publication-root", str(root), "--expected-current-release-id", pinned["release_id"]]
    monkeypatch.setattr(enrichment, "ROOT", tmp_path)
    monkeypatch.setattr(verifier, "ROOT", tmp_path)
    before = evidence_hashes(tmp_path)
    monkeypatch.setattr(sys, "argv", ["enrich", "--audit", str(original), "--output", str(audit), *pin])
    assert enrichment.main() == 0
    after = evidence_hashes(tmp_path)
    assert after.pop("audit.json")
    assert before == after
    return root, pinned, audit, ["verify", "--audit", str(audit), *pin]


def test_readers_preserve_release_inputs_on_pass_and_strict_failure(evidence, tmp_path, monkeypatch, capsys):
    _, _, audit, args = evidence
    before = evidence_hashes(tmp_path)
    monkeypatch.setattr(sys, "argv", args)
    assert verifier.main() == 0, capsys.readouterr().out
    assert evidence_hashes(tmp_path) == before
    monkeypatch.setattr(sys, "argv", [*args, "--require-complete"])
    assert verifier.main() == 1
    assert "objective remains incomplete" in capsys.readouterr().out
    assert evidence_hashes(tmp_path) == before
    # These synthetic snapshots have explicit zero rows but omit the date bounds.
    coverage = json.loads(audit.read_bytes())["transaction_coverage"]
    assert coverage["status"] == "PINNED_SCHEMA3_TRANSACTION_WINDOW_EVIDENCE_INCOMPLETE"
    assert coverage["unproven_current_window_scopes"] == ["primary:100001", "secondary:200002"]


@pytest.mark.parametrize("bad_audit_pin", [False, True])
def test_real_ladder_then_goal_consumers_never_modify_inputs(
    evidence, tmp_path, monkeypatch, capsys, bad_audit_pin,
):
    _, _, audit, verify_args = evidence
    plan = tmp_path / "synthetic-plan.json"
    history = ladder.governance_expectation("legacy_buyback")
    plan.write_text(json.dumps({
        "authority": {"trade_authority": False, "broker_mutation": False},
        "validated_ladders": [],
        "render_guard": {
            "current_source_of_truth": "synthetic", "stale_template_status": "HISTORICAL_METADATA_ONLY",
            "stale_template_count": history["stale_template_count"],
            "table_assertions": ["active broker BUY rows are not printed as ladders",
                                 "sold-slice recovery is a separate queue", "repair-needed floating rows are separate"],
        },
        "presentation_contract": {"main_table_rule": "validated_ladders only"},
        "latest_sold_slice_recovery_refresh": dict.fromkeys(history["recovery_refresh_keys"], True),
        "latest_active_buy_governance_audit": {"active_buy_rows": history["active_buy_rows"], "validated_ladders": 0},
    }))
    table = tmp_path / "synthetic-table.md"
    table.write_text("**Validated ladder:** none.\n## Live sold-slice recovery queue\n"
                     "## Structures requiring repair, not ladder promotion\n## Conditional-row control inventory\n")
    if bad_audit_pin:
        wrong = json.loads(audit.read_bytes())
        wrong["current_five_role_release"]["release_id"] = "0"*64
        audit.write_text(json.dumps(wrong))
    before = evidence_hashes(tmp_path)
    monkeypatch.setattr(sys, "argv", ["ladder", "--plan", str(plan), "--table", str(table), *verify_args[3:]])
    assert ladder.main() == 0, capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", verify_args)
    assert verifier.main() == int(bad_audit_pin), capsys.readouterr().out
    assert evidence_hashes(tmp_path) == before


@pytest.mark.parametrize("corruption", ["stale", "missing-role", "expected-release", "missing-release-link"])
def test_release_bound_verification_rejects_bad_evidence_without_repairing_it(
    evidence, tmp_path, monkeypatch, capsys, corruption,
):
    _, pinned, audit, args = evidence
    if corruption == "stale":
        future = datetime.fromisoformat(pinned["receipt"]["evaluated_at"]) + timedelta(hours=2)

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return future.astimezone(tz)

        monkeypatch.setattr(verifier, "datetime", Later)
    elif corruption == "missing-role":
        filename = pinned["receipt"]["roles"]["path"]["filename"]
        (Path(pinned["release_dir"]) / filename).unlink()
    elif corruption == "expected-release":
        args[-1] = "b" * 64
    else:
        audit.write_text(json.dumps(complete_payload()))
    before = evidence_hashes(tmp_path)
    monkeypatch.setattr(sys, "argv", args)
    assert verifier.main() != 0
    output = capsys.readouterr().out
    assert "[goal-audit] FAIL:" in output
    if corruption == "stale":
        assert "stale" in output
    assert evidence_hashes(tmp_path) == before


def test_enrichment_rejects_dangling_pointer_before_replacing_audit(evidence, monkeypatch):
    root, _, audit, verify_args = evidence
    (root / "current").unlink()
    (root / "current").symlink_to("releases/" + "e" * 64)
    before = audit.read_bytes()
    monkeypatch.setattr(sys, "argv", ["enrich", *verify_args[1:]])
    with pytest.raises((ValueError, FileNotFoundError)):
        enrichment.main()
    assert audit.read_bytes() == before


def test_regeneration_cannot_write_into_the_immutable_publication(evidence, monkeypatch):
    root, _, _, args = evidence
    before = evidence_hashes(root)
    monkeypatch.setattr(sys, "argv", ["enrich", *args[1:], "--output", str(root / "current" / "audit.json")])
    with pytest.raises(ValueError, match="outside the publication"):
        enrichment.main()
    assert evidence_hashes(root) == before


def test_pointer_moved_after_valid_native_readback_is_not_a_pass(evidence, tmp_path, monkeypatch, capsys):
    root, pinned, audit, args = evidence
    successor_dir = tmp_path / "next"
    successor_dir.mkdir()
    _, successor = pinned_five_role_release(successor_dir, fractional_quantity=True)
    successor_id = successor["release_id"]
    assert pinned["release_id"] != successor_id
    Path(successor["release_dir"]).rename(root / "releases" / successor_id)
    original = enrichment._current_native_review

    def rotate_after_native_read(*args):
        result = original(*args)
        link = root / "successor"
        link.symlink_to(Path("releases") / successor_id)
        link.replace(root / "current")
        return result

    monkeypatch.setattr(enrichment, "_current_native_review", rotate_after_native_read)
    monkeypatch.setattr(sys, "argv", args)
    before = audit.read_bytes()
    assert verifier.main() == 1
    assert "current pointer changed" in capsys.readouterr().out
    assert audit.read_bytes() == before


def test_consistent_role_hashes_do_not_hide_a_false_zero_sell_target_summary(evidence):
    root, pinned, _, _ = evidence
    # Stage a fully rehashed successor: a mismatching digest would not exercise
    # the semantic check. The original published release must remain current.
    roles = pinned["roles"]
    roles["canonical"].pop("normalized_governance_graph")
    accounts = []
    for row in roles["dynamic"]["rows"]:
        row.update(live_holding=2, active_sell_volume=0, protection_target_antal=1, retained_core_antal=1)
        accounts.append({
            "tenant_session_id": row["tenant_session_id"], "account_id": row["account_id"],
            "assessment_status": "ASSESSED", "coverage_status": "BROKER_SELL_PROTECTION_ABSENT",
            "review_status": "PROTECTION_REVIEW_REQUIRED", "coverage_semantics": "POSITION_COUNT_AND_PER_ORDERBOOK_ANTAL_ONLY",
            "cross_instrument_antal_aggregated": False, "active_sell_row_count": 0, "eligible_position_count": 1,
            "covered_position_count": 0, "zero_sell_material_positions": [row["orderbook_id"]],
            "strategy_target_mismatch_position_count": 0, "verified_non_stop_eligible_position_count": 0,
            "verified_non_stop_eligible_positions": [], "per_instrument": [{
                "orderbook_id": row["orderbook_id"], "holding_antal": 2, "active_sell_row_count": 0,
                "active_sell_antal": 0, "protected_antal": 0, "active_sell_rows": [],
                "protection_target_antal": 1, "retained_core_antal": 1, "strategy_target_coverage_status": "UNDERCOVERED",
            }],
        })
    roles["dynamic"]["broker_sell_protection"] = {"assessment_status": "ASSESSED", "accounts": accounts}
    before = evidence_hashes(root)
    with pytest.raises(ValueError, match="target mismatch count differs from per-instrument evidence"):
        publish_five_role_governance_release(
            root, pinned["normalized_graph"], roles, expected_current_release_id=pinned["release_id"],
            publication_evidence=pinned["receipt"]["publication_evidence"],
        )
    assert evidence_hashes(root) == before


def test_compact_recovery_roles_without_broker_sell_assessment_never_prove_protection(evidence):
    _, pinned, _, _ = evidence
    errors = []
    ladder.validate_pinned_sell_assessment(pinned["dynamic"], errors, require_clean=True)
    assert "pinned broker SELL protection is NOT_ASSESSED" in errors


@pytest.mark.parametrize("label", ["PASSED", "PENDING", "BLOCKED", "UNAVAILABLE"])
def test_strict_sections_reject_unproven_completion_labels(label):
    sections = {name: {"status": label} for name in verifier.CURRENT_REVIEW_SECTIONS}
    errors = []
    verifier._validate_current_review_sections({"current_review_sections": sections}, errors, require_complete=True)
    assert all(any(name in error for error in errors) for name in sections)


@pytest.mark.parametrize("change,expected", [
    ({}, True), ({"transaction_window_end": None}, False),
    ({"transaction_window_end": "2026-03-28"}, False), ({"transaction_window_start": "2026-03-30"}, False),
    ({"transaction_chronology_nontruncated": None}, False), ({"transaction_chronology_nontruncated": False}, False),
    ({"transaction_count": False}, False),
])
def test_readback_window_distinguishes_dated_empty_from_unknown(change, expected):
    # UTC March 28, but already the next Stockholm calendar day.
    now = datetime.fromisoformat("2026-03-28T23:15:00+00:00")
    facts = {"transaction_window_start": "2026-03-22", "transaction_window_end": "2026-03-29",
             "transaction_count": 0, "transaction_chronology_nontruncated": True, **change}
    assert enrichment.transaction_window_current(facts, now) is expected


@pytest.mark.parametrize("fields,off", [
    ({}, True), ({"paper_trading": True}, False),
    ({"paper_supported": True}, False), ({"paper_supported": True, "paper_trading_enabled": True}, False),
    ({"paper_supported": True, "paper_trading_enabled": False}, True), ({"paper_trading_enabled": 0}, False),
    ({"capabilities": {}}, False),
])
def test_snapshot_needs_effective_paper_toggle_not_just_support(fields, off):
    snapshot = {"capabilities": {"paper_trading_enabled": False}, **fields}
    assert enrichment.snapshot_paper_mode_off(snapshot) is off
