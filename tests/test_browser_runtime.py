"""Browser launch regression tests use inert drivers, never Chrome or credentials."""

import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from avanza_mcp import browser_runtime as runtime
from avanza_mcp.external import tradingview_data, tradingview_session


@pytest.fixture(autouse=True)
def isolated_launch_state(monkeypatch):
    monkeypatch.delenv("CODEX_SANDBOX", raising=False)
    monkeypatch.setattr(runtime, "_profile_locks", {})
    monkeypatch.setattr(runtime, "_failed_until", {})
    monkeypatch.setattr(runtime, "_fatal_launch_failure", False)


@pytest.fixture
def inert_driver(monkeypatch):
    context = Mock()
    driver = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=Mock(return_value=context)))
    manager = Mock()
    manager.__enter__ = Mock(return_value=driver)
    manager.__exit__ = Mock(return_value=False)
    starter = Mock(return_value=manager)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=starter))
    return starter, driver, context


def test_known_restricted_macos_stops_before_driver_or_profile_creation(monkeypatch, tmp_path, inert_driver):
    monkeypatch.setattr(runtime.sys, "platform", "darwin")
    monkeypatch.setenv("CODEX_SANDBOX", "seatbelt")
    profile = tmp_path / "never-created"
    with pytest.raises(runtime.BrowserLaunchBlocked, match="No browser was started"):
        with runtime.persistent_browser_context(profile, headless=True):
            pytest.fail("restricted launch reached browser body")
    assert not profile.exists()
    inert_driver[0].assert_not_called()


@pytest.mark.parametrize("function", [
    tradingview_session.tradingview_auto_login_and_capture_session,
    tradingview_data.tradingview_custom_watchlists_from_profile,
])
def test_tradingview_entrypoints_guard_before_browser_or_profile_io(function, monkeypatch, tmp_path, inert_driver):
    monkeypatch.setattr(runtime.sys, "platform", "darwin")
    monkeypatch.setenv("CODEX_SANDBOX", "seatbelt")
    profile = tmp_path / "not-created"
    for _ in range(3):
        with pytest.raises(runtime.BrowserLaunchBlocked):
            function(profile_dir=profile)
    assert not profile.exists()
    inert_driver[0].assert_not_called()


def test_ordinary_macos_execution_is_not_blanket_disabled(monkeypatch, tmp_path, inert_driver):
    monkeypatch.setattr(runtime.sys, "platform", "darwin")
    with runtime.persistent_browser_context(tmp_path / "profile", headless=False, timeout=999999) as context:
        assert context is inert_driver[2]
    inert_driver[1].chromium.launch_persistent_context.assert_called_once_with(
        str(tmp_path / "profile"), headless=False, timeout=runtime.LAUNCH_TIMEOUT_MS
    )
    inert_driver[2].close.assert_called_once()
    assert (tmp_path / "profile/.avanza-browser.lock").stat().st_mode & 0o777 == 0o600


def test_other_platform_sandbox_marker_is_not_macos_policy(monkeypatch):
    monkeypatch.setattr(runtime.sys, "platform", "linux")
    monkeypatch.setenv("CODEX_SANDBOX", "linux")
    runtime.ensure_browser_launch_allowed()


def test_same_profile_cannot_launch_concurrently(tmp_path, inert_driver):
    profile = tmp_path / "profile"
    with runtime.persistent_browser_context(profile, headless=True):
        with pytest.raises(runtime.BrowserProfileBusy):
            with runtime.persistent_browser_context(profile, headless=False):
                pytest.fail("second browser acquired the same profile")
    with runtime.persistent_browser_context(profile, headless=True):
        pass
    assert inert_driver[1].chromium.launch_persistent_context.call_count == 2


def test_other_process_profile_lock_prevents_launch(tmp_path, inert_driver):
    profile = tmp_path / "profile"
    profile.mkdir()
    script = (
        "import fcntl, sys; "
        "fd = open(sys.argv[1], 'a'); "
        "fcntl.flock(fd, fcntl.LOCK_EX); "
        "print('ready', flush=True); sys.stdin.readline()"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(profile / ".avanza-browser.lock")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert child.stdout.readline().strip() == "ready"
        with pytest.raises(runtime.BrowserProfileBusy, match="another process"):
            with runtime.persistent_browser_context(profile, headless=True):
                pytest.fail("cross-process profile lock was ignored")
        inert_driver[0].assert_not_called()
    finally:
        child.communicate("release\n", timeout=5)
    with runtime.persistent_browser_context(profile, headless=True):
        pass


def test_launch_failure_cools_down_without_restarting_driver(monkeypatch, tmp_path, inert_driver):
    clock = [100.0]
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    launch = inert_driver[1].chromium.launch_persistent_context
    launch.side_effect = RuntimeError("inert launch timeout")
    profile = tmp_path / "profile"
    with pytest.raises(RuntimeError, match="inert launch timeout"):
        with runtime.persistent_browser_context(profile, headless=True):
            pass
    for _ in range(5):
        with pytest.raises(runtime.BrowserLaunchCoolingDown):
            with runtime.persistent_browser_context(profile, headless=True):
                pass
    assert inert_driver[0].call_count == launch.call_count == 1
    clock[0] += runtime.LAUNCH_FAILURE_COOLDOWN_SECONDS + 1
    launch.side_effect = None
    with runtime.persistent_browser_context(profile, headless=True):
        pass
    assert launch.call_count == 2


def test_registration_failure_blocks_all_further_profiles(tmp_path, inert_driver):
    launch = inert_driver[1].chromium.launch_persistent_context
    launch.side_effect = RuntimeError("_RegisterApplication unable to get application ASN from launchservicesd")
    with pytest.raises(RuntimeError, match="application ASN"):
        with runtime.persistent_browser_context(tmp_path / "first", headless=True):
            pass
    with pytest.raises(runtime.BrowserLaunchBlocked, match="previously failed"):
        with runtime.persistent_browser_context(tmp_path / "second", headless=True):
            pass
    assert not (tmp_path / "second").exists()
    assert launch.call_count == 1


def test_cleanup_failure_does_not_mask_original_body_error(tmp_path, inert_driver):
    inert_driver[2].close.side_effect = RuntimeError("inert cleanup failed")
    with pytest.raises(ValueError, match="original navigation failure"):
        with runtime.persistent_browser_context(tmp_path / "profile", headless=True):
            raise ValueError("original navigation failure")
    inert_driver[0].return_value.__exit__.assert_called_once()
    with runtime._exclusive_profile(tmp_path / "profile"):
        pass


def test_successful_body_does_not_hide_cleanup_failure(tmp_path, inert_driver):
    inert_driver[2].close.side_effect = RuntimeError("inert cleanup failed")
    with pytest.raises(RuntimeError, match="inert cleanup failed"):
        with runtime.persistent_browser_context(tmp_path / "profile", headless=True):
            pass


@pytest.mark.parametrize("phase", ["launch", "navigation", "context-close"])
def test_driver_shutdown_failure_preserves_original_error(tmp_path, inert_driver, phase):
    original = ValueError(f"original {phase} failure")
    inert_driver[0].return_value.__exit__.side_effect = RuntimeError("inert driver shutdown failed")
    if phase == "launch":
        inert_driver[1].chromium.launch_persistent_context.side_effect = original
    elif phase == "context-close":
        inert_driver[2].close.side_effect = original
    with pytest.raises(ValueError, match=f"original {phase} failure") as caught:
        with runtime.persistent_browser_context(tmp_path / "profile", headless=True):
            if phase == "navigation":
                raise original
    assert caught.value is original
    if phase != "launch":
        with runtime._exclusive_profile(tmp_path / "profile"):
            pass


def test_successful_operation_does_not_hide_driver_shutdown_failure(tmp_path, inert_driver):
    inert_driver[0].return_value.__exit__.side_effect = RuntimeError("inert driver shutdown failed")
    with pytest.raises(RuntimeError, match="inert driver shutdown failed"):
        with runtime.persistent_browser_context(tmp_path / "profile", headless=True):
            pass


def test_missing_playwright_releases_profile_ownership(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(RuntimeError, match="Playwright is required"):
        with runtime.persistent_browser_context(tmp_path / "profile", headless=True):
            pass
    with runtime._exclusive_profile(tmp_path / "profile"):
        pass


def test_tradingview_login_retains_interactive_timeout_and_closes_context(monkeypatch, tmp_path, inert_driver):
    monkeypatch.setattr(tradingview_session, "save_tradingview_session", lambda *_args, **_kwargs: {"saved": True})
    monkeypatch.setattr(tradingview_session, "tradingview_session_status", lambda: {"configured": True})
    context = inert_driver[2]
    context.pages = [Mock()]
    context.cookies.return_value = [{"name": "sessionid", "value": "synthetic", "domain": ".tradingview.com"}]
    result = tradingview_session.tradingview_auto_login_and_capture_session(
        profile_dir=tmp_path / "profile", timeout_seconds=600
    )
    assert result["captured"] is True
    assert result["timeout_seconds"] == 600
    assert inert_driver[1].chromium.launch_persistent_context.call_args.kwargs["headless"] is False
    context.close.assert_called_once()


def test_login_startup_does_not_consume_interactive_2fa_budget(monkeypatch, tmp_path, inert_driver):
    clock = [0.0]
    monkeypatch.setattr(tradingview_session, "time", SimpleNamespace(
        monotonic=lambda: clock[0],
        sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    ))
    monkeypatch.setattr(tradingview_session, "save_tradingview_session", lambda *_args, **_kwargs: {"saved": True})
    monkeypatch.setattr(tradingview_session, "tradingview_session_status", lambda: {"configured": True})
    context = inert_driver[2]
    context.pages = [Mock()]
    context.pages[0].goto.side_effect = lambda *_args, **_kwargs: clock.__setitem__(0, clock[0] + 30)
    context.cookies.side_effect = [[], [{"name": "sessionid", "value": "synthetic", "domain": ".tradingview.com"}]]
    result = tradingview_session.tradingview_auto_login_and_capture_session(
        profile_dir=tmp_path / "profile", timeout_seconds=30
    )
    assert result["captured"] is True
    assert context.cookies.call_count == 2
    context.close.assert_called_once()


def test_watchlist_navigation_failure_releases_profile_and_retains_error(tmp_path, inert_driver):
    profile = tmp_path / "profile"
    profile.mkdir()
    context = inert_driver[2]
    context.pages = [Mock()]
    context.pages[0].goto.side_effect = ValueError("synthetic navigation failed")
    context.close.side_effect = RuntimeError("synthetic close failed")
    with pytest.raises(ValueError, match="synthetic navigation failed"):
        tradingview_data.tradingview_custom_watchlists_from_profile(profile_dir=profile)
    context.close.assert_called_once()
    with runtime._exclusive_profile(profile):
        pass
