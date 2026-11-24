"""Inert scope tests use only the checked-in synthetic account contract."""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from scripts import governance_scope as scope


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "governance-scope.example.json"


@pytest.fixture(autouse=True)
def synthetic_scope(monkeypatch):
    monkeypatch.setenv(scope.SCOPE_ENV, str(EXAMPLE))
    monkeypatch.setattr(scope, "_pinned_scope_path", None)
    scope.clear_governance_scope_cache()
    yield
    scope._pinned_scope_path = None
    scope.clear_governance_scope_cache()


def write_config(tmp_path, payload=None):
    path = tmp_path / "scope.json"
    if payload is None:
        payload = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_example_schema_and_scope():
    loaded = scope.load_governance_scope(EXAMPLE)
    assert loaded.account_pairs == (("primary", "100001"), ("secondary", "200002"))
    assert loaded.primary.display_name == "Account A"
    assert loaded.secondary.display_name == "Account B"


def test_all_six_tokens_and_existing_artifact_key_shapes():
    assert scope.render_scope_text(
        "__PRIMARY_TENANT__:__PRIMARY_ACCOUNT__ (__PRIMARY_LABEL__); "
        "__SECONDARY_TENANT__:__SECONDARY_ACCOUNT__ (__SECONDARY_LABEL__)"
    ) == "primary:100001 (Account A); secondary:200002 (Account B)"
    assert scope.render_scope_text("__SECONDARY_TENANT___rows") == "secondary_rows"
    assert scope.render_scope_text("__PRIMARY_TENANT_____PRIMARY_ACCOUNT__") == "primary_100001"
    values = {scope.render_scope_text("__SECONDARY_TENANT___rows"): 9}
    assert scope.render_scope_text(
        f"__SECONDARY_LABEL__: {values[scope.render_scope_text('__SECONDARY_TENANT___rows')]}"
    ) == "Account B: 9"


def test_initialized_consumers_reject_refresh_and_scope_switch(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    monkeypatch.setenv(scope.SCOPE_ENV, str(path))
    scope.pin_governance_scope()
    before = scope.governance_expectation("manual_exits")
    changed = json.loads(path.read_text())
    changed["expectations"]["manual_exits"][0]["quantity"] += 1
    path.write_text(json.dumps(changed))
    with pytest.raises(scope.GovernanceScopeError, match="new process"):
        scope.refresh_governance_scope()
    with pytest.raises(scope.GovernanceScopeError, match="new process"):
        scope.clear_governance_scope_cache()
    assert scope.governance_expectation("manual_exits") == before
    monkeypatch.setenv(scope.SCOPE_ENV, str(EXAMPLE))
    with pytest.raises(scope.GovernanceScopeError, match="new process"):
        scope.render_scope_text("__PRIMARY_ACCOUNT__")


def test_missing_default_never_uses_example(tmp_path, monkeypatch):
    monkeypatch.delenv(scope.SCOPE_ENV)
    monkeypatch.setattr(scope, "DEFAULT_SCOPE_FILE", tmp_path / "absent.json")
    with pytest.raises(scope.GovernanceScopeError):
        scope.render_scope_text("__PRIMARY_ACCOUNT__")


@pytest.mark.parametrize("text", ["", "{", "[]", "null", '{"schema_version": NaN}', '{"schema_version": Infinity}'])
def test_invalid_json_fails_closed(tmp_path, text):
    path = tmp_path / "bad.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(scope.GovernanceScopeError):
        scope.load_governance_scope(path)


def test_duplicate_json_fields_fail_closed(tmp_path):
    path = tmp_path / "duplicate.json"
    path.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
    with pytest.raises(scope.GovernanceScopeError):
        scope.load_governance_scope(path)
    text = EXAMPLE.read_text(encoding="utf-8").replace(
        '"account_id": "100001"', '"account_id": "100001", "account_id": "100001"'
    )
    path.write_text(text, encoding="utf-8")
    with pytest.raises(scope.GovernanceScopeError):
        scope.load_governance_scope(path)


@pytest.mark.parametrize("field", ["tenant_session_id", "account_id", "display_name"])
def test_duplicate_scope_fields_fail_closed(tmp_path, field):
    payload = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    payload["accounts"]["secondary"][field] = payload["accounts"]["primary"][field]
    with pytest.raises(scope.GovernanceScopeError):
        scope.load_governance_scope(write_config(tmp_path, payload))


@pytest.mark.parametrize("mutation", [
    lambda p: p.update(schema_version=True),
    lambda p: p.update(schema_version=2),
    lambda p: p["accounts"].pop("secondary"),
    lambda p: p["accounts"].update(extra=copy.deepcopy(p["accounts"]["primary"])),
    lambda p: p["accounts"]["primary"].update(account_id=100001),
    lambda p: p["accounts"]["primary"].update(account_id=""),
    lambda p: p["accounts"]["primary"].update(tenant_session_id="primary:foreign"),
    lambda p: p["accounts"]["primary"].update(display_name=" __PRIMARY_LABEL__"),
    lambda p: p.update(expectations=[]),
    lambda p: p["expectations"]["manual_exits"].append(copy.deepcopy(p["expectations"]["manual_exits"][0])),
    lambda p: p["expectations"]["staged_rebuilds"][0].update(volumes=[True]),
    lambda p: p["expectations"]["manual_exits"][0].update(account=[]),
    lambda p: p["expectations"]["daily_coverage"].update(candidate_rows=99),
    lambda p: p["expectations"]["legacy_buyback"].update(stop_audits={"untrusted": "1/1 recorded"}),
])
def test_malformed_schema_fails_closed(tmp_path, mutation):
    payload = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    mutation(payload)
    with pytest.raises(scope.GovernanceScopeError):
        scope.load_governance_scope(write_config(tmp_path, payload))


def test_accounts_only_config_can_render_but_missing_expectation_fails(tmp_path, monkeypatch):
    payload = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    payload.pop("expectations")
    monkeypatch.setenv(scope.SCOPE_ENV, str(write_config(tmp_path, payload)))
    assert scope.render_scope_text("__PRIMARY_LABEL__") == "Account A"
    with pytest.raises(scope.GovernanceScopeError):
        scope.governance_expectation("manual_exits")


def test_expectations_are_independent_defensive_copies():
    expected = scope.governance_expectation("manual_exits")
    expected[0]["quantity"] = 999
    assert scope.governance_expectation("manual_exits")[0]["quantity"] == 3
    loaded = scope.get_governance_scope()
    loaded.expectations.clear()
    assert scope.governance_expectation("manual_exits")
    assert set(scope.governance_expectation("legacy_buyback")["stop_audits"]) == {"primary", "secondary"}


def test_snapshot_does_not_mix_config_generations(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    monkeypatch.setenv(scope.SCOPE_ENV, str(path))
    assert scope.render_scope_text("__PRIMARY_LABEL__") == "Account A"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["accounts"]["primary"]["display_name"] = "Updated A"
    write_config(tmp_path, payload)
    assert scope.render_scope_text("__PRIMARY_LABEL__") == "Account A"
    assert scope.load_governance_scope(path).primary.display_name == "Updated A"
    assert scope.refresh_governance_scope(path).primary.display_name == "Updated A"
    assert scope.render_scope_text("__PRIMARY_LABEL__") == "Updated A"


def test_failed_refresh_never_falls_back(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    monkeypatch.setenv(scope.SCOPE_ENV, str(path))
    assert scope.render_scope_text("__PRIMARY_ACCOUNT__") == "100001"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(scope.GovernanceScopeError):
        scope.refresh_governance_scope(path)
    with pytest.raises(scope.GovernanceScopeError):
        scope.render_scope_text("__PRIMARY_ACCOUNT__")


def test_cache_is_keyed_by_explicit_path(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    monkeypatch.setenv(scope.SCOPE_ENV, str(path))
    assert scope.render_scope_text("__PRIMARY_ACCOUNT__") == "100001"
    monkeypatch.setenv(scope.SCOPE_ENV, str(tmp_path / "missing.json"))
    with pytest.raises(scope.GovernanceScopeError):
        scope.render_scope_text("__PRIMARY_ACCOUNT__")
    monkeypatch.setenv(scope.SCOPE_ENV, "")
    with pytest.raises(scope.GovernanceScopeError):
        scope.render_scope_text("__PRIMARY_ACCOUNT__")


def test_repeated_render_uses_one_file_read(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    monkeypatch.setenv(scope.SCOPE_ENV, str(path))
    read_text = Path.read_text
    reads = []

    def read_once(selected, *args, **kwargs):
        reads.append(selected)
        return read_text(selected, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_once)
    for _ in range(100):
        assert scope.render_scope_text("__PRIMARY_ACCOUNT__") == "100001"
    assert reads == [path]


def test_owned_scripts_parse_and_support_both_import_styles():
    for name in (
        "enrich_goal_completion_transaction_gate.py", "enrich_r17_economic_classification.py",
        "verify_buyback_ladder_artifact.py", "verify_goal_completion_audit.py",
        "build_buyback_daily_coverage_json.py",
    ):
        source = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert "scripts.governance_scope" in modules
        assert "governance_scope" in modules
        assert any(
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "pin_governance_scope"
            for node in tree.body
        )


def test_builder_uses_configured_rows_and_metric_keys():
    from scripts import build_buyback_daily_coverage_json as builder

    rows = builder.parse_rows(
        "| Account A | AMD | 1 | 100 SEK | none | LEDGER_ONLY | Review |\n"
        "| Account B | Teradyne | 2 | 200 SEK | none | LEDGER_ONLY | Review |"
    )
    assert [(row["tenant_session_id"], row["account_id"]) for row in rows] == [
        ("primary", "100001"), ("secondary", "200002"),
    ]
    assert builder.candidate_metrics(rows)["account_rows"] == {
        "primary_100001": 1, "secondary_200002": 1,
    }
    assert "Exact Account B displacement" in rows[1]["promotion_evidence"]


def test_builder_rejects_crossed_or_unknown_scope():
    from scripts import build_buyback_daily_coverage_json as builder

    for row in (
        {"tenant_session_id": "primary", "account_id": "200002", "ticker": "AMD"},
        {"tenant_session_id": "foreign", "account_id": "100001", "ticker": "AMD"},
    ):
        with pytest.raises(ValueError, match="trusted governance scope"):
            builder.evidence_contract(row)
        with pytest.raises(ValueError, match="trusted governance scope"):
            builder.candidate_metrics([row])
