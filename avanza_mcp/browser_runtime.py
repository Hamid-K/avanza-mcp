"""Prelaunch policy and exclusive ownership for instrumented browsers."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Iterator


LAUNCH_TIMEOUT_MS = 30_000
LAUNCH_FAILURE_COOLDOWN_SECONDS = 300
_state_lock = threading.Lock()
_profile_locks: dict[str, threading.Lock] = {}
_failed_until: dict[str, float] = {}
_fatal_launch_failure = False


class BrowserLaunchBlocked(RuntimeError):
    """The execution environment cannot safely start an instrumented browser."""


class BrowserProfileBusy(RuntimeError):
    """Another operation owns this persistent profile; do not start a browser."""


class BrowserLaunchCoolingDown(RuntimeError):
    """A previous startup failed; automatic requests must not retry yet."""


def ensure_browser_launch_allowed() -> None:
    # Test this in the browser-owning process, not a remote MCP caller.
    if sys.platform == "darwin" and os.environ.get("CODEX_SANDBOX", "").strip():
        raise BrowserLaunchBlocked(
            "Browser launch blocked inside the restricted Codex macOS sandbox. "
            "Run browser coverage or TradingView login from a permitted terminal "
            "or an explicitly approved external execution. No browser was started."
        )
    with _state_lock:
        fatal = _fatal_launch_failure
    if fatal:
        raise BrowserLaunchBlocked(
            "Browser startup previously failed because macOS application registration "
            "was denied. Further launches are blocked until this process is restarted "
            "in a permitted environment."
        )


def _record_launch_failure(profile: str, error: Exception) -> None:
    global _fatal_launch_failure
    message = str(error).lower()
    registration_denied = any(
        marker in message
        for marker in ("launchservicesd", "_registerapplication", "application asn")
    )
    with _state_lock:
        _failed_until[profile] = time.monotonic() + LAUNCH_FAILURE_COOLDOWN_SECONDS
        _fatal_launch_failure = _fatal_launch_failure or registration_denied


@contextmanager
def _exclusive_profile(profile_dir: Path) -> Iterator[None]:
    ensure_browser_launch_allowed()
    key = str(profile_dir.resolve())
    with _state_lock:
        retry_at = _failed_until.get(key, 0.0)
        if retry_at > time.monotonic():
            raise BrowserLaunchCoolingDown(
                "Browser startup is cooling down after a failure; using the existing "
                "data fallback instead of launching again. Retry after five minutes."
            )
        _failed_until.pop(key, None)
        lock = _profile_locks.setdefault(key, threading.Lock())
    if not lock.acquire(blocking=False):
        raise BrowserProfileBusy("TradingView browser profile is busy with another login or refresh.")
    descriptor = None
    try:
        profile_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(
            profile_dir / ".avanza-browser.lock",
            os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        os.fchmod(descriptor, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BrowserProfileBusy("TradingView browser profile is in use by another process.") from exc
        # A different profile's startup may have failed while acquiring ownership.
        ensure_browser_launch_allowed()
        with _state_lock:
            if _failed_until.get(key, 0.0) > time.monotonic():
                raise BrowserLaunchCoolingDown("Browser startup is cooling down after a failure.")
        yield
    finally:
        try:
            if descriptor is not None:
                os.close(descriptor)
        finally:
            lock.release()


@contextmanager
def _preserve_manager_error(manager: Any) -> Iterator[Any]:
    original = None
    try:
        with manager as resource:
            try:
                yield resource
            except BaseException as exc:
                original = exc
                raise
    except BaseException:
        if original is not None:
            raise original from None
        raise


@contextmanager
def persistent_browser_context(profile_dir: Path, **options: Any) -> Iterator[Any]:
    """Launch once with profile ownership; retain the original error on cleanup."""
    with _exclusive_profile(Path(profile_dir)):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is required for instrumented TradingView access. "
                "Install with: uv sync --dev && uv run playwright install chromium"
            ) from exc
        with _preserve_manager_error(sync_playwright()) as driver:
            try:
                context = driver.chromium.launch_persistent_context(
                    str(profile_dir), **{**options, "timeout": LAUNCH_TIMEOUT_MS}
                )
            except Exception as exc:
                _record_launch_failure(str(Path(profile_dir).resolve()), exc)
                raise
            body_failed = False
            try:
                yield context
            except BaseException:
                body_failed = True
                raise
            finally:
                try:
                    context.close()
                except Exception:
                    if not body_failed:
                        raise
