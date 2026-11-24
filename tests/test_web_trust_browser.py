"""Real Chromium cookie/bootstrap coverage, using offline account fixtures only."""

from contextlib import contextmanager
from pathlib import Path
import socket
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from avanza_mcp.web.auth import REMEMBER_COOKIE_NAME
from test_asset_chart_browser import PreviewApi, STATIC_DIR, VENDORS


pytestmark = pytest.mark.browser


@contextmanager
def server(port=0):
    import uvicorn

    from avanza_mcp.web.app import create_web_app
    from avanza_mcp.web.runtime import WebRuntime

    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", port))
    listener.listen(128)
    runtime = WebRuntime(port=listener.getsockname()[1])
    runtime.start_background_loops = lambda: None
    app = create_web_app(runtime)
    http = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=2))
    thread = threading.Thread(target=http.run, kwargs={"sockets": [listener]}, daemon=True)
    try:
        thread.start()
        deadline = time.monotonic() + 10
        while not http.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.01)
        assert http.started
        yield runtime
    finally:
        http.should_exit = True
        thread.join(timeout=6)
        if thread.is_alive():
            http.force_exit = True
            thread.join(timeout=3)
        listener.close()
        assert not thread.is_alive(), "Trust test server did not stop"


def test_pair_restart_forget_restart_without_manual_token(chromium, monkeypatch, tmp_path, playwright):
    # This server never constructs an Avanza client, loads private ledgers or calls op.
    monkeypatch.setattr("avanza_mcp.config.WEB_SESSION_FILE", tmp_path / "web.json")
    monkeypatch.setattr("avanza_mcp.web.runtime.WebTradingKernel", lambda *args, **kwargs: SimpleNamespace(
        shutdown_event=threading.Event(), stop_mcp_bridge=lambda **kwargs: None))
    context = chromium.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.set_default_timeout(10_000)
    api = PreviewApi()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    csp = []
    context.add_init_script("""window.trustCsp = [];
        document.addEventListener('securitypolicyviolation', e => window.trustCsp.push(e.effectiveDirective));""")

    def offline(route):
        url = urlsplit(route.request.url)
        if url.netloc == "cdn.jsdelivr.net" and Path(url.path).name in VENDORS:
            route.fulfill(path=str(STATIC_DIR / "vendor" / Path(url.path).name), content_type="application/javascript",
                          headers={"Access-Control-Allow-Origin": "*"})
        elif url.hostname == "127.0.0.1":
            if url.path.startswith("/api/") and not url.path.startswith("/api/auth/"):
                api.route(route)
            else:
                route.continue_()
        else:
            api.unexpected.append(route.request.url)
            route.abort()

    context.route("**/*", offline)
    try:
        with server() as first:
            port = first.port
            page.goto(first.auth.url)
            playwright.expect(page.get_by_role("checkbox", name="Remember this browser for 30 days")).to_be_checked()
            page.get_by_label("Access token").fill(first.auth.login_token)
            page.get_by_role("button", name="Unlock", exact=True).click()
            playwright.expect(page.get_by_role("button", name="Forget Browser", exact=True)).to_be_visible()
            device = next(cookie for cookie in context.cookies() if cookie["name"] == REMEMBER_COOKIE_NAME)
            assert device["httpOnly"] and device["sameSite"] == "Strict"
            assert device["path"] == "/api/auth" and device["expires"] > time.time() + 29 * 86400
            csp.extend(page.evaluate("window.trustCsp"))
        with server(port) as second:
            page.reload()
            playwright.expect(page.get_by_role("button", name="Forget Browser", exact=True)).to_be_visible()
            playwright.expect(page.get_by_label("Access token")).to_have_count(0)
            # Exercise the restored CSRF value with a real protected request, without any broker side effects.
            page.get_by_role("button", name="Forget Browser", exact=True).click()
            playwright.expect(page.get_by_role("button", name="Remember Browser", exact=True)).to_be_visible()
            assert not second.auth.trusted.lookup(device["value"])
            assert all(cookie["name"] != REMEMBER_COOKIE_NAME for cookie in context.cookies())
            page.screenshot(path=str(tmp_path / "remembered-browser.png"), full_page=True)
            csp.extend(page.evaluate("window.trustCsp"))
        with server(port) as third:
            page.reload()
            playwright.expect(page.get_by_label("Access token")).to_be_visible()
            assert not third.auth.cookie_ok(next((c["value"] for c in context.cookies() if c["name"] == "avanza_web_auth"), None))
            csp.extend(page.evaluate("window.trustCsp"))
    finally:
        context.close()
    assert not api.unexpected
    assert not errors
    assert not csp
