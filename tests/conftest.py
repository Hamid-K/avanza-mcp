from contextlib import ExitStack
import importlib
import os
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


import pytest  # noqa: E402


PRIVATE_ARTIFACT_MODULES = frozenset({
    "test_catalyst_coverage_artifacts.py",
    "test_forward_kpi_coverage_artifacts.py",
    "test_scheduler_coverage_artifacts.py",
    "test_transaction_coverage_artifacts.py",
})
PRIVATE_BUYBACK_TESTS = frozenset({
    "test_dynamic_buyback_selector_ignores_legacy_recheck_names",
    "test_sold_marker_selector_is_dated_and_current",
    "test_ladder_source_records_the_verified_current_refresh",
    "test_repair_refresh_keeps_account_specific_designs_review_only",
    "test_buyback_validator_accepts_an_explicit_current_live_refresh",
    "test_rendered_ladder_table_is_explicitly_current_but_read_only",
    "test_posted_sale_delta_v8r_full_cli_integration",
})


def pytest_addoption(parser):
    parser.addoption(
        "--private-artifacts",
        action="store_true",
        default=False,
        help="Use explicitly configured private governance context; never fall back to synthetic scope.",
    )
    parser.addoption(
        "--browser-tests",
        choices=("auto", "required", "off"),
        default="auto",
        help="Browser coverage: auto skips known restrictions/missing dependencies; required enforces coverage; off skips.",
    )


def pytest_configure(config):
    # Imported governance modules capture scope during collection, before fixtures run.
    example = PROJECT_ROOT / "governance-scope.example.json"
    if config.getoption("--private-artifacts"):
        configured = os.environ.get(
            "AVANZA_GOVERNANCE_SCOPE_FILE", str(PROJECT_ROOT / ".avanza_governance_scope.json"),
        )
        if not configured or Path(configured).resolve() == example.resolve():
            raise pytest.UsageError("--private-artifacts requires private AVANZA_GOVERNANCE_SCOPE_FILE or .avanza_governance_scope.json")
        os.environ["AVANZA_GOVERNANCE_SCOPE_FILE"] = configured
    else:
        os.environ["AVANZA_GOVERNANCE_SCOPE_FILE"] = str(example)
    from scripts.governance_scope import GovernanceScopeError, load_governance_scope

    try:
        scope = load_governance_scope()
    except GovernanceScopeError as exc:
        raise pytest.UsageError("AVANZA_GOVERNANCE_SCOPE_FILE is unavailable or invalid") from exc
    if config.getoption("--private-artifacts") and scope.account_pairs == (
        ("primary", "100001"), ("secondary", "200002"),
    ):
        raise pytest.UsageError("--private-artifacts cannot use the synthetic example accounts")
    config.addinivalue_line("markers", "browser: requires the guarded session-scoped Chromium browser")
    config.addinivalue_line("markers", "private_artifact: requires explicitly configured private trading evidence")
    config._browser_skipped_cases = set()


def pytest_collection_modifyitems(config, items):
    private_items = []
    for item in items:
        if item.path.name in PRIVATE_ARTIFACT_MODULES or (
            item.path.name == "test_buyback_artifacts.py" and item.originalname in PRIVATE_BUYBACK_TESTS
        ):
            item.add_marker(pytest.mark.private_artifact)
        if item.get_closest_marker("private_artifact") and not config.getoption("--private-artifacts"):
            private_items.append(item)
        if "chromium" in item.fixturenames:
            item.add_marker(pytest.mark.browser)
        if config.getoption("--browser-tests") == "off" and item.get_closest_marker("browser"):
            item.add_marker(pytest.mark.skip(reason="Browser tests deliberately disabled (--browser-tests=off)"))
    if private_items:
        config.hook.pytest_deselected(items=private_items)
        private_set = set(private_items)
        items[:] = [item for item in items if item not in private_set]
    # Sync Playwright keeps its event loop active until the shared driver stops.
    # Complete independent asyncio/TUI cases before starting the browser driver.
    items[:] = [item for item in items if not item.get_closest_marker("browser")] + [
        item for item in items if item.get_closest_marker("browser")
    ]


def pytest_terminal_summary(terminalreporter):
    reason = getattr(terminalreporter.config, "_browser_unavailable_reason", None)
    if reason:
        mode = terminalreporter.config.getoption("--browser-tests")
        terminalreporter.write_sep("-", f"Browser tests ({mode}): {reason}")
    skipped = terminalreporter.config._browser_skipped_cases
    if skipped:
        mode = terminalreporter.config.getoption("--browser-tests")
        suffix = "; required coverage incomplete" if mode == "required" else ""
        terminalreporter.write_sep("-", f"Browser coverage skipped ({mode}): {len(skipped)} case(s){suffix}")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.skipped and item.get_closest_marker("browser"):
        item.config._browser_skipped_cases.add(item.nodeid)


def pytest_sessionfinish(session, exitstatus):
    if (
        session.config.getoption("--browser-tests") == "required"
        and session.config._browser_skipped_cases
        and exitstatus == pytest.ExitCode.OK
    ):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def _browser_unavailable(config, reason):
    config._browser_unavailable_reason = reason
    if config.getoption("--browser-tests") == "required":
        pytest.fail(f"Required browser tests unavailable: {reason}", pytrace=False)
    pytest.skip(f"Browser tests unavailable (--browser-tests=auto): {reason}")


def _browser_startup_failed(config, exc):
    reason = f"Unexpected browser startup failure: {type(exc).__name__}: {exc}"
    config._browser_unavailable_reason = reason
    pytest.fail(reason, pytrace=False)


@pytest.fixture(scope="session")
def chromium(request):
    if request.config.getoption("--browser-tests") == "off":
        pytest.skip("Browser tests deliberately disabled (--browser-tests=off)")
    # Session fixture outcomes cache failures as well as success: never retry a launch.
    with ExitStack() as stack:
        from avanza_mcp import browser_runtime

        try:
            browser_runtime.ensure_browser_launch_allowed()
        except browser_runtime.BrowserLaunchBlocked as exc:
            _browser_unavailable(request.config, f"{type(exc).__name__}: {exc}")
        except Exception as exc:
            _browser_startup_failed(request.config, exc)
        try:
            playwright = importlib.import_module("playwright.sync_api")
        except ImportError as exc:
            _browser_unavailable(request.config, f"{type(exc).__name__}: {exc}")
        try:
            driver = stack.enter_context(playwright.sync_playwright())
            executable = Path(driver.chromium.executable_path)
            if not executable.is_file() or not os.access(executable, os.X_OK):
                _browser_unavailable(
                    request.config,
                    f"Playwright full Chromium executable is missing or not executable: {executable}",
                )
            browser = driver.chromium.launch(
                headless=True, executable_path=str(executable), timeout=10_000,
            )
        except Exception as exc:
            _browser_startup_failed(request.config, exc)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture(scope="session")
def playwright(chromium):
    return importlib.import_module("playwright.sync_api")


@pytest.fixture(autouse=True)
def _require_browser_for_marker(request):
    if request.node.get_closest_marker("browser"):
        request.getfixturevalue("chromium")


@pytest.fixture(autouse=True)
def _isolate_ui_lock(monkeypatch, tmp_path):
    """Tests must never observe or mutate the workstation's real UI lock or
    web session file (issue #2: suite failed when a local web UI was running)."""
    monkeypatch.setattr("avanza_mcp.config.UI_LOCK_FILE", tmp_path / "ui.lock")
    monkeypatch.setattr("avanza_mcp.config.WEB_SESSION_FILE", tmp_path / "web-session.json")
    monkeypatch.setattr(
        "avanza_mcp.config.STOPLOSS_STRATEGY_REGISTRY_FILE",
        tmp_path / "stoploss-strategy.json",
    )
    monkeypatch.setattr(
        "avanza_mcp.config.POSITION_STRATEGY_REGISTRY_FILE",
        tmp_path / "position-strategy.json",
    )
