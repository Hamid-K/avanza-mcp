"""Browser policy regressions with inert drivers; never start Chrome or a server."""

import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[1]
BROWSER_MODULES = (
    "test_asset_chart_browser.py",
    "test_dashboard_chart_ux.py",
    "test_web_trust_browser.py",
    "test_saved_login_browser.py",
    "test_web_account_authorization_browser.py",
)

FAKE_GUARD = """
@pytest.fixture(scope="session", autouse=True)
def inert_browser_guard():
    from avanza_mcp import browser_runtime
    import json

    def guard():
        with open(os.environ["FAKE_BROWSER_EVENTS"], "a") as stream:
            stream.write(json.dumps({"event": "guard"}) + "\\n")
        if os.environ["FAKE_BROWSER_SCENARIO"] == "blocked":
            raise browser_runtime.BrowserLaunchBlocked("known restricted host")
        if os.environ["FAKE_BROWSER_SCENARIO"] == "latched":
            raise browser_runtime.BrowserLaunchBlocked("prior fatal launch")
        if os.environ["FAKE_BROWSER_SCENARIO"] == "guardfailed":
            raise RuntimeError("synthetic unexpected guard failure")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(browser_runtime, "ensure_browser_launch_allowed", guard)
        yield


@pytest.fixture
def isolated_context(chromium):
    context = chromium.new_context()
    try:
        yield context
    finally:
        context.close()
"""

FAKE_PLAYWRIGHT = """
import json
import os
from types import SimpleNamespace


def record(event, **details):
    with open(os.environ["FAKE_BROWSER_EVENTS"], "a") as stream:
        stream.write(json.dumps({"event": event, **details}) + "\\n")


record("import")
if os.environ["FAKE_BROWSER_SCENARIO"] == "missingdep":
    raise ModuleNotFoundError("synthetic missing playwright.sync_api")


class Context:
    def __init__(self):
        record("context-create")
        self.storage = {}

    def close(self):
        record("context-close")


class Browser:
    def new_context(self):
        return Context()

    def close(self):
        record("browser-close")


class Chromium:
    executable_path = os.environ["FAKE_FULL_CHROMIUM"]

    def launch(self, **kwargs):
        record("launch", **kwargs)
        if os.environ["FAKE_BROWSER_SCENARIO"] == "launchfailed":
            raise RuntimeError("synthetic launch failure")
        return Browser()


class Driver:
    def __enter__(self):
        record("driver-start")
        if os.environ["FAKE_BROWSER_SCENARIO"] == "startupfailed":
            raise RuntimeError("synthetic driver startup failure")
        return SimpleNamespace(chromium=Chromium())

    def __exit__(self, *args):
        record("driver-stop")


def sync_playwright():
    record("driver-create")
    return Driver()
"""


@pytest.fixture
def policy_run(tmp_path):
    (tmp_path / "avanza_mcp").symlink_to(ROOT / "avanza_mcp", target_is_directory=True)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "conftest.py").write_text((ROOT / "tests/conftest.py").read_text() + FAKE_GUARD)
    (tmp_path / "governance-scope.example.json").write_text((ROOT / "governance-scope.example.json").read_text())
    (tests / "test_one.py").write_text(textwrap.dedent("""
        import pytest

        def test_static():
            assert True

        def test_context_one(isolated_context):
            assert isolated_context.storage == {}
            isolated_context.storage["cookie"] = "first test only"

        @pytest.mark.browser
        def test_marker_without_explicit_browser_fixture():
            assert True
    """))
    (tests / "test_two.py").write_text(textwrap.dedent("""
        def test_context_two(isolated_context, playwright):
            assert callable(playwright.sync_playwright)
            assert isolated_context.storage == {}
            isolated_context.storage["localStorage"] = "second test only"
    """))
    package = tmp_path / "playwright"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "sync_api.py").write_text(FAKE_PLAYWRIGHT)
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    events_file = tmp_path / "events.jsonl"
    executable = tmp_path / "full-chromium"
    # This file is only stat-checked by the fixture; the fake launcher cannot execute it.
    executable.write_text("inert executable placeholder\n")
    executable.chmod(0o755)
    headless_shell = tmp_path / "headless-shell"
    headless_shell.write_text("inert shell placeholder\n")
    headless_shell.chmod(0o755)

    def run(mode=None, scenario="ready", *, real_modules=False, skipped_phase=None, late_async_test=False):
        if scenario == "missingexe":
            executable.unlink()
        elif scenario == "notexecutable":
            executable.chmod(0o644)
        if real_modules:
            for name in BROWSER_MODULES:
                (tests / name).write_text((ROOT / "tests" / name).read_text())
        if late_async_test:
            target = tests / "test_two.py"
            target.write_text(target.read_text() + textwrap.dedent('''

                def test_late_asyncio_case():
                    import asyncio
                    import json
                    import os
                    from pathlib import Path
                    events = Path(os.environ["FAKE_BROWSER_EVENTS"])
                    rows = [json.loads(line) for line in events.read_text().splitlines()] if events.exists() else []
                    assert not any(row["event"] == "driver-start" for row in rows)
                    asyncio.run(asyncio.sleep(0))
            '''))
        if skipped_phase:
            bodies = {
                "call": '''
                    import pytest

                    def test_skipped_browser(chromium):
                        pytest.skip("synthetic call coverage skip")
                ''',
                "fixture": '''
                    import pytest

                    @pytest.fixture
                    def skipped_browser(chromium):
                        pytest.skip("synthetic fixture coverage skip")

                    def test_skipped_browser(skipped_browser):
                        assert False
                ''',
                "mark": '''
                    import pytest

                    @pytest.mark.browser
                    @pytest.mark.skip(reason="synthetic marked coverage skip")
                    def test_skipped_browser():
                        assert False
                ''',
            }
            (tests / "test_skipped.py").write_text(textwrap.dedent(bodies[skipped_phase]))
        env = dict(os.environ)
        env.update(
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
            PYTHONPATH=str(ROOT),
            FAKE_BROWSER_EVENTS=str(events_file),
            FAKE_BROWSER_SCENARIO=scenario,
            FAKE_FULL_CHROMIUM=str(executable),
        )
        env.pop("PYTEST_ADDOPTS", None)
        env.pop("PYTEST_PLUGINS", None)
        command = [sys.executable, "-m", "pytest", "-q", "-rs", "--tb=no"]
        if mode is not None:
            command.extend(["--browser-tests", mode])
        result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30)
        events = [json.loads(line) for line in events_file.read_text().splitlines()] if events_file.exists() else []
        return result, events, executable

    return run


@pytest.mark.parametrize("mode", ["auto", "required"])
def test_one_session_launch_and_isolated_contexts(policy_run, mode):
    result, events, executable = policy_run(mode)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "4 passed" in result.stdout
    names = [row["event"] for row in events]
    assert names[:4] == ["guard", "import", "driver-create", "driver-start"]
    assert names.count("launch") == names.count("browser-close") == names.count("driver-stop") == 1
    assert names.count("context-create") == names.count("context-close") == 2
    assert names[-2:] == ["browser-close", "driver-stop"]
    launch = next(row for row in events if row["event"] == "launch")
    assert launch == {"event": "launch", "headless": True, "executable_path": str(executable), "timeout": 10_000}


def test_asyncio_cases_complete_before_session_browser_driver_starts(policy_run):
    result, events, _ = policy_run("required", late_async_test=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "5 passed" in result.stdout
    assert [row["event"] for row in events].count("driver-start") == 1


@pytest.mark.parametrize("mode", [None, "auto", "required"])
@pytest.mark.parametrize("scenario,reason", [
    ("blocked", "BrowserLaunchBlocked: known restricted host"),
    ("latched", "BrowserLaunchBlocked: prior fatal launch"),
    ("missingdep", "ModuleNotFoundError: synthetic missing playwright.sync_api"),
    ("missingexe", "full Chromium executable is missing or not executable"),
    ("notexecutable", "full Chromium executable is missing or not executable"),
    ("guardfailed", "synthetic unexpected guard failure"),
    ("startupfailed", "synthetic driver startup failure"),
    ("launchfailed", "synthetic launch failure"),
])
def test_unavailable_browser_is_cached_and_required_never_passes(policy_run, mode, scenario, reason):
    result, events, _ = policy_run(mode, scenario)
    failed = mode == "required" or scenario in {"guardfailed", "startupfailed", "launchfailed"}
    assert result.returncode == (1 if failed else 0), result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert ("3 errors" if failed else "3 skipped") in result.stdout
    assert reason in result.stdout
    assert f"Browser tests ({mode or 'auto'})" in result.stdout
    names = [row["event"] for row in events]
    assert names.count("guard") == 1
    assert names.count("import") <= 1
    assert names.count("driver-create") <= 1
    assert names.count("launch") == (1 if scenario == "launchfailed" else 0)
    if scenario in {"blocked", "latched", "guardfailed"}:
        assert names == ["guard"]
    if scenario in {"missingexe", "notexecutable", "launchfailed"}:
        assert names[-1] == "driver-stop"
    assert "browser-close" not in names


@pytest.mark.parametrize("scenario", ["ready", "blocked", "missingdep", "launchfailed"])
def test_off_is_deliberate_and_starts_nothing(policy_run, scenario):
    result, events, _ = policy_run("off", scenario)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed, 3 skipped" in result.stdout
    assert "deliberately disabled (--browser-tests=off)" in result.stdout
    assert "Browser coverage skipped (off): 3 case(s)" in result.stdout
    assert events == []


@pytest.mark.parametrize("mode", ["auto", "required"])
@pytest.mark.parametrize("phase", ["call", "fixture", "mark"])
def test_required_browser_skips_cannot_produce_success(policy_run, mode, phase):
    result, events, _ = policy_run(mode, skipped_phase=phase)
    assert result.returncode == (1 if mode == "required" else 0), result.stdout + result.stderr
    assert "4 passed, 1 skipped" in result.stdout
    assert f"Browser coverage skipped ({mode}): 1 case(s)" in result.stdout
    assert ("required coverage incomplete" in result.stdout) == (mode == "required")
    assert sum(row["event"] == "launch" for row in events) == 1
    assert sum(row["event"] == "browser-close" for row in events) == 1


@pytest.mark.parametrize("mode", ["auto", "required", "off"])
def test_real_browser_modules_keep_static_tests_without_playwright(policy_run, mode):
    result, events, _ = policy_run(mode, "missingdep", real_modules=True)
    assert result.returncode == (1 if mode == "required" else 0), result.stdout + result.stderr
    # The mixed dashboard module's static test and our synthetic static test both run.
    assert re.search(r"\b2 passed\b", result.stdout), result.stdout
    assert ("errors" if mode == "required" else "skipped") in result.stdout
    names = [row["event"] for row in events]
    assert names == ([] if mode == "off" else ["guard", "import"])


def test_browser_launcher_lives_only_in_session_conftest():
    shared = ast.parse((ROOT / "tests/conftest.py").read_text())
    fixture = next(node for node in shared.body if isinstance(node, ast.FunctionDef) and node.name == "chromium")
    assert any(
        isinstance(decorator, ast.Call) and any(
            keyword.arg == "scope" and isinstance(keyword.value, ast.Constant) and keyword.value.value == "session"
            for keyword in decorator.keywords
        )
        for decorator in fixture.decorator_list
    )
    for name in BROWSER_MODULES:
        tree = ast.parse((ROOT / "tests" / name).read_text())
        assert not any(isinstance(node, ast.FunctionDef) and node.name == "chromium" for node in ast.walk(tree)), name
        assert not any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"launch", "sync_playwright"}
            for node in ast.walk(tree)
        ), name


def test_verify_propagates_required_public_pytest_failure(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    verify = scripts / "verify.sh"
    verify.write_text((ROOT / "scripts/verify.sh").read_text())
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "commands.txt"
    stub = tools / "python3"
    stub.write_text(
        '#!/bin/sh\nprintf "%s\\n" "python3 $*" >> "$FAKE_VERIFY_LOG"\n'
        'if [ "$2" = pytest ]; then exit 7; fi\n'
    )
    stub.chmod(0o755)
    env = dict(os.environ, PATH=f"{tools}{os.pathsep}{os.defpath}", FAKE_VERIFY_LOG=str(log))
    result = subprocess.run(["bash", str(verify)], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 7, result.stdout + result.stderr
    assert "pytest failed with status 7" in result.stderr
    commands = log.read_text().splitlines()
    assert len(commands) == 3
    assert commands[0].startswith("python3 -m py_compile ")
    assert commands[1].startswith("python3 -m compileall ")
    assert commands[2] == "python3 -m pytest -q --browser-tests required -m not private_artifact"
    assert "[verify] buyback ladder artifacts" not in result.stdout
    assert "code gate OK" not in result.stdout


def test_ci_installs_full_chromium_and_requires_browser_coverage():
    workflow = (ROOT / ".github/workflows/tests.yml").read_text()
    install = "uv run --locked --extra dev --group dev playwright install --with-deps chromium"
    suite = "uv run --locked --extra dev --group dev scripts/verify.sh"
    assert "uv sync --locked --extra dev --group dev" in workflow
    assert install in workflow
    assert suite in workflow
    assert workflow.index(install) < workflow.index(suite)
    assert "--ignore" not in workflow
    assert "--deselect" not in workflow
    assert "uv run pytest" not in workflow
    verify = (ROOT / "scripts/verify.sh").read_text()
    assert "--browser-tests required -m 'not private_artifact'" in verify
