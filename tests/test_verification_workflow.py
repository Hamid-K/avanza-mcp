"""Exercise verification entry points with synthetic scope and inert commands."""

import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCOPE_ENV = "AVANZA_GOVERNANCE_SCOPE_FILE"
PRIVATE_MODULES = (
    "test_catalyst_coverage_artifacts.py",
    "test_forward_kpi_coverage_artifacts.py",
    "test_scheduler_coverage_artifacts.py",
    "test_transaction_coverage_artifacts.py",
)
PRIVATE_BUYBACK_FUNCTIONS = (
    "test_dynamic_buyback_selector_ignores_legacy_recheck_names",
    "test_sold_marker_selector_is_dated_and_current",
    "test_ladder_source_records_the_verified_current_refresh",
    "test_repair_refresh_keeps_account_specific_designs_review_only",
    "test_buyback_validator_accepts_an_explicit_current_live_refresh",
    "test_rendered_ladder_table_is_explicitly_current_but_read_only",
    "test_posted_sale_delta_v8r_full_cli_integration",
)
PRIVATE_PIPELINE = (
    "verify_governance_review_streak.py",
    "build_buyback_daily_coverage_json.py",
    "verify_buyback_ladder_artifact.py",
    "build_forward_kpi_coverage_audit.py",
    "verify_forward_kpi_coverage_artifacts.py",
    "build_transaction_coverage_audit.py",
    "verify_transaction_coverage_artifacts.py",
    "build_scheduler_coverage_audit.py",
    "verify_scheduler_coverage_artifacts.py",
    "build_catalyst_coverage_audit.py",
    "verify_catalyst_coverage_artifacts.py",
    "enrich_instrument_strategy_scope.py",
    "enrich_portfolio_artifact_scope.py",
    "enrich_goal_completion_transaction_gate.py",
    "verify_portfolio_scope_artifacts.py",
    "verify_instrument_strategy_master.py",
    "verify_portfolio_control_artifacts.py",
    "verify_goal_completion_audit.py",
)


def private_scope_payload():
    return {
        "schema_version": 1,
        "accounts": {
            "primary": {"tenant_session_id": "review_a", "account_id": "300003", "display_name": "Review A"},
            "secondary": {"tenant_session_id": "review_b", "account_id": "400004", "display_name": "Review B"},
        },
        "expectations": {},
    }


@pytest.fixture
def workflow_project(tmp_path):
    for name in (
        "scripts/verify.sh", "scripts/verify_governance.sh", "scripts/governance_scope.py",
        "tests/conftest.py", "governance-scope.example.json", ".githooks/pre-commit", ".githooks/pre-push",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((ROOT / name).read_text())
    package = tmp_path / "avanza_mcp"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "config.py").write_text(
        "UI_LOCK_FILE = WEB_SESSION_FILE = STOPLOSS_STRATEGY_REGISTRY_FILE = POSITION_STRATEGY_REGISTRY_FILE = None\n"
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    (tmp_path / "real-scope.json").write_text(json.dumps(private_scope_payload()))
    return tmp_path


def isolated_env(project):
    env = dict(os.environ)
    for name in (SCOPE_ENV, "PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(name, None)
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=str(project))
    return env


@pytest.fixture
def gate_run(workflow_project):
    project = workflow_project
    tools = project / "bin"
    tools.mkdir()
    log = project / "commands.jsonl"
    stub = tools / "python3"
    stub.write_text(f"#!{sys.executable}\n" + textwrap.dedent("""
        import json
        import os
        from pathlib import Path
        import sys

        args = sys.argv[1:]
        with Path(os.environ["FAKE_VERIFY_LOG"]).open("a") as stream:
            stream.write(json.dumps({"args": args, "scope": os.environ.get("AVANZA_GOVERNANCE_SCOPE_FILE"),
                                     "addopts": os.environ.get("PYTEST_ADDOPTS")}) + "\\n")
        if args == ["-"]:
            os.execv(sys.executable, [sys.executable, *args])
        if args[:2] == ["-m", "pytest"]:
            sys.exit(int(os.environ.get("FAKE_PYTEST_STATUS", "0")))
        if args and args[0] == os.environ.get("FAKE_FAIL_SCRIPT"):
            sys.exit(9)
    """))
    stub.chmod(0o755)

    def run(script="verify.sh", *, scope="real-scope.json", pytest_status=0, fail_script=None, hook=False):
        log.unlink(missing_ok=True)
        env = isolated_env(project)
        env.update(
            PATH=f"{tools}{os.pathsep}{os.defpath}", FAKE_VERIFY_LOG=str(log),
            FAKE_PYTEST_STATUS=str(pytest_status), PYTEST_ADDOPTS="--private-artifacts -k accidental_filter",
        )
        if scope is not None:
            env[SCOPE_ENV] = str(project / scope) if scope else ""
        if fail_script:
            env["FAKE_FAIL_SCRIPT"] = f"scripts/{fail_script}"
        target = project / (".githooks" if hook else "scripts") / script
        result = subprocess.run(["bash", str(target)], cwd=project, env=env, text=True, capture_output=True, timeout=15)
        rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return result, rows

    return run


def test_code_gate_runs_only_compile_and_required_public_pytest(gate_run):
    result, rows = gate_run(scope="missing-workstation-config.json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert [row["args"] for row in rows] == [
        ["-m", "py_compile", "avanza_cli.py", "tests/test_cli.py", "tests/test_tui_helpers.py"],
        ["-m", "compileall", "-q", "avanza_cli.py", "avanza_mcp", "scripts", "tests"],
        ["-m", "pytest", "-q", "--browser-tests", "required", "-m", "not private_artifact"],
    ]
    assert rows[-1]["addopts"] == ""
    assert "code gate OK" in result.stdout


def test_code_gate_propagates_pytest_failure_without_private_commands(gate_run):
    result, rows = gate_run(pytest_status=7)
    assert result.returncode == 7
    assert len(rows) == 3
    assert "pytest failed with status 7" in result.stderr
    assert "code gate OK" not in result.stdout


@pytest.mark.parametrize("default_scope", [False, True])
def test_private_gate_preflights_then_runs_private_pytest_and_unchanged_pipeline(workflow_project, gate_run, default_scope):
    if default_scope:
        (workflow_project / ".avanza_governance_scope.json").write_text(json.dumps(private_scope_payload()))
    result, rows = gate_run("verify_governance.sh", scope=None if default_scope else "real-scope.json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert rows[0]["args"] == ["-"]
    assert rows[1]["args"] == [
        "-m", "pytest", "-q", "--private-artifacts", "--browser-tests", "off", "-m", "private_artifact",
    ]
    assert rows[1]["addopts"] == ""
    assert [row["args"] for row in rows[2:]] == [[f"scripts/{name}"] for name in PRIVATE_PIPELINE]
    assert all(row["scope"] == rows[0]["scope"] for row in rows)
    assert "no trade authority granted" in result.stdout


@pytest.mark.parametrize("failure", ["pytest", "freshness"])
def test_private_gate_stops_before_builders_on_failure(gate_run, failure):
    result, rows = gate_run(
        "verify_governance.sh", pytest_status=7 if failure == "pytest" else 0,
        fail_script="verify_governance_review_streak.py" if failure == "freshness" else None,
    )
    assert result.returncode == (7 if failure == "pytest" else 9)
    assert len(rows) == (2 if failure == "pytest" else 3)
    assert not any(row["args"][0].startswith("scripts/build_") for row in rows)
    assert "gate OK" not in result.stdout


BAD_SCOPES = (
    "unset", "empty", "missing", "directory", "malformed", "duplicate_key", "schema", "identity",
    "expectations", "example", "copied_example", "symlink_example",
)


def invalid_scope(project, scenario):
    if scenario == "unset":
        return None
    if scenario == "empty":
        return ""
    if scenario == "missing":
        return "missing.json"
    if scenario == "directory":
        return "tests"
    if scenario == "example":
        return "governance-scope.example.json"
    path = project / "bad-scope.json"
    if scenario == "symlink_example":
        path.symlink_to(project / "governance-scope.example.json")
    elif scenario == "copied_example":
        path.write_text((project / "governance-scope.example.json").read_text())
    elif scenario == "malformed":
        path.write_text("{not json")
    elif scenario == "duplicate_key":
        path.write_text('{"schema_version": 1, "schema_version": 1, "accounts": {}}')
    else:
        payload = private_scope_payload()
        if scenario == "schema":
            payload["schema_version"] = True
        elif scenario == "identity":
            payload["accounts"]["secondary"]["account_id"] = "300003"
        elif scenario == "expectations":
            payload["expectations"] = {"daily_coverage": {"candidate_rows": "6"}}
        path.write_text(json.dumps(payload))
    return path.name


@pytest.mark.parametrize("scenario", BAD_SCOPES)
def test_private_gate_rejects_bad_scope_before_pytest_or_builders(workflow_project, gate_run, scenario):
    result, rows = gate_run("verify_governance.sh", scope=invalid_scope(workflow_project, scenario))
    assert result.returncode != 0, result.stdout + result.stderr
    assert all(row["args"] == ["-"] for row in rows)
    assert "gate OK" not in result.stdout


@pytest.mark.parametrize("hook", ["pre-commit", "pre-push"])
def test_hooks_run_locked_test_extras_without_bypass(workflow_project, gate_run, hook):
    tools = workflow_project / "bin"
    git = tools / "git"
    git.write_text(f'#!/bin/sh\nprintf "%s\\n" "{workflow_project}"\n')
    git.chmod(0o755)
    uv = tools / "uv"
    uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$FAKE_VERIFY_LOG"\nexit 7\n')
    uv.chmod(0o755)
    # Use a separate invocation because this stub logs argv rather than JSON rows.
    env = isolated_env(workflow_project)
    log = workflow_project / "hook-args.txt"
    env.update(PATH=f"{tools}{os.pathsep}{os.defpath}", FAKE_VERIFY_LOG=str(log))
    result = subprocess.run(
        ["bash", str(workflow_project / ".githooks" / hook)], cwd=workflow_project,
        env=env, text=True, capture_output=True, timeout=10,
    )
    assert result.returncode == 7
    assert log.read_text().splitlines() == [
        "run", "--locked", "--extra", "dev", "--group", "dev", str(workflow_project / "scripts/verify.sh"),
    ]


@pytest.fixture
def collection_run(workflow_project):
    project = workflow_project
    tests = project / "tests"
    (tests / "test_context.py").write_text(textwrap.dedent("""
        import json
        import os
        from pathlib import Path
        from scripts.governance_scope import load_governance_scope

        Path("collected.txt").write_text("collection started")
        assert os.environ["AVANZA_GOVERNANCE_SCOPE_FILE"] == os.environ["EXPECTED_SCOPE_FILE"]
        assert load_governance_scope().account_pairs == tuple(map(tuple, json.loads(os.environ["EXPECTED_PAIRS"])))

        def test_public_context():
            assert True
    """))
    private_body = '    assert __import__("os").environ.get("ALLOW_PRIVATE_CASES") == "1"\n'
    for name in PRIVATE_MODULES:
        (tests / name).write_text("def test_private_module():\n" + private_body)
    (tests / "test_buyback_artifacts.py").write_text(
        "def test_public_buyback():\n    assert True\n\n" + "\n".join(
            f"def {name}():\n{private_body}" for name in PRIVATE_BUYBACK_FUNCTIONS
        )
    )
    (tests / "test_explicit_marker.py").write_text(
        "import pytest\n\n@pytest.mark.private_artifact\ndef test_explicit_private_case():\n" + private_body
    )

    def run(*args, scope=None, private=False):
        env = isolated_env(project)
        if scope is not None:
            env[SCOPE_ENV] = str(project / scope) if scope else ""
        expected = (scope or ".avanza_governance_scope.json") if private else "governance-scope.example.json"
        env.update(
            EXPECTED_SCOPE_FILE=str(project / expected),
            EXPECTED_PAIRS=json.dumps(
                [("review_a", "300003"), ("review_b", "400004")] if private
                else [("primary", "100001"), ("secondary", "200002")]
            ),
            ALLOW_PRIVATE_CASES="1" if private else "0",
        )
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--browser-tests", "off", *args],
            cwd=project, env=env, text=True, capture_output=True, timeout=15,
        )

    return run


@pytest.mark.parametrize("marker", [(), ("-m", "not private_artifact")])
@pytest.mark.parametrize("workstation_scope", [None, "real-scope.json", "missing-workstation.json", ""])
def test_public_pytest_forces_synthetic_scope_before_collection_and_never_runs_private_cases(
    workflow_project, collection_run, marker, workstation_scope,
):
    (workflow_project / ".avanza_governance_scope.json").write_text("workstation config must not be read")
    result = collection_run(*marker, scope=workstation_scope)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed, 12 deselected" in result.stdout


def test_public_pytest_cannot_fall_back_to_private_config_if_example_is_missing(workflow_project, collection_run):
    (workflow_project / "governance-scope.example.json").unlink()
    (workflow_project / ".avanza_governance_scope.json").write_text(json.dumps(private_scope_payload()))
    result = collection_run(scope="real-scope.json")
    assert result.returncode == 4, result.stdout + result.stderr
    assert not (workflow_project / "collected.txt").exists()


@pytest.mark.parametrize("default_scope", [False, True])
def test_private_pytest_selects_all_private_functions_modules_and_explicit_marker(
    workflow_project, collection_run, default_scope,
):
    if default_scope:
        (workflow_project / ".avanza_governance_scope.json").write_text(json.dumps(private_scope_payload()))
    result = collection_run(
        "--private-artifacts", "-m", "private_artifact",
        scope=None if default_scope else "real-scope.json", private=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "12 passed, 2 deselected" in result.stdout


@pytest.mark.parametrize("scenario", BAD_SCOPES)
def test_private_pytest_rejects_invalid_context_before_collection(workflow_project, collection_run, scenario):
    result = collection_run("--private-artifacts", scope=invalid_scope(workflow_project, scenario), private=True)
    assert result.returncode == 4, result.stdout + result.stderr
    assert not (workflow_project / "collected.txt").exists()


def test_public_example_scope_contains_only_documented_synthetic_accounts():
    example = json.loads((ROOT / "governance-scope.example.json").read_text())
    assert example["schema_version"] == 1
    assert example["accounts"] == {
        "primary": {"tenant_session_id": "primary", "account_id": "100001", "display_name": "Account A"},
        "secondary": {"tenant_session_id": "secondary", "account_id": "200002", "display_name": "Account B"},
    }
