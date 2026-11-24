"""Offline browser coverage for asset previews; no broker client is constructed."""

from datetime import datetime, timedelta, timezone
import base64
import hashlib
import json
from pathlib import Path
import re
import socket
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from avanza_mcp.asset_chart import build_asset_chart_bundle
from avanza_mcp.web.auth import COOKIE_NAME


pytestmark = pytest.mark.browser
STATIC_DIR = Path(__file__).resolve().parents[1] / "avanza_mcp" / "web" / "static"
AS_OF = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
BOOK = "1234"
VENDORS = {
    "vue.esm-browser.prod.js",
    "lightweight-charts.standalone.production.js",
}


class PreviewApi:
    """Synthetic responses and request audit for every browser API request."""

    def __init__(self):
        self.active = "fixture-tenant-a"
        self.chart_requests = []
        self.unexpected = []
        self.hold_next_chart = False
        self.held_chart = None
        self.sessions = [
            {
                "session_id": f"fixture-tenant-{suffix}",
                "label": f"Fixture {suffix.upper()}",
                "auth_valid": True,
                "color": "#2ecc8f",
                "selected_account_id": f"fixture-account-{suffix}",
                "accounts": [{"id": f"fixture-account-{suffix}", "name": "Synthetic", "type": "ISK"}],
            }
            for suffix in ("a", "b")
        ]
        self.sessions[0]["accounts"].append({"id": "fixture-account-a-second", "name": "Synthetic second", "type": "ISK"})
        self.selected_accounts = {session["session_id"]: session["selected_account_id"] for session in self.sessions}

    def session_payload(self):
        return {"sessions": self.sessions, "active_session_id": self.active}

    def bundle(self, arguments):
        book = arguments.get("orderbook_id")
        symbol = "NASDAQ:PREVIEW" if book else arguments["tv_symbol"]
        name = "Preview fixture" if book else {
            "NASDAQ:TVFIXTURE": "TV fixture",
            "NYSE:RESEARCH": "Research fixture",
        }[symbol]
        period = arguments.get("period", "ONE_MONTH")
        resolution = arguments.get("resolution", "DAY")
        closes = [100, 105, 102, 108, 103, 125 if period == "ONE_WEEK" else 112]
        start = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
        step = timedelta(hours=1) if resolution == "HOUR" else timedelta(days=1)
        points = []
        for index, close in enumerate(closes):
            stamp = start + index * step
            points.append({
                "date": stamp.date().isoformat(), "timestamp": int(stamp.timestamp()),
                "open": close - 2 if index % 2 == 0 else close + 2,
                "high": close + 4, "low": close - 4, "close": close,
                "volume": 1000 + 100 * index,
            })
        private = arguments.get("include_private_markers") == "true"
        account = arguments.get("account_id") if private else None
        tenant = arguments.get("tenant_session_id") if private else None
        transactions = None
        stops = None
        if private:
            assert book == BOOK and tenant == self.active
            session = next(session for session in self.sessions if session["session_id"] == tenant)
            assert account in {row["id"] for row in session["accounts"]}
            scope = {"orderbook_id": book, "account_id": account, "tenant_session_id": tenant}
            transactions = [{
                **scope, "id": "fixture-fill", "type": "BUY", "status": "EXECUTED",
                "tradeDate": "2026-09-29", "price": 105, "volume": 1,
            }]
            stops = [{
                **scope, "stop_loss_id": "fixture-stop", "side": "SELL", "status": "ACTIVE",
                "trigger_type": "LESS_OR_EQUAL", "trigger_value_type": "MONETARY",
                "trigger_value": 90, "currency": "USD",
            }]
        result = build_asset_chart_bundle(
            orderbook_id=book, tv_symbol=symbol,
            chart_payload={"orderbook_id": book, "period": period, "resolution": resolution, "points": points} if book else None,
            metadata={"name": name, "ticker": symbol.split(":")[1], "currency": "USD"},
            public_events=[
                {"event_date": "2026-09-30", "kind": "EARNINGS", "label": "Published report", "verification": "CONFIRMED"},
                {"event_date": "2026-09-30", "kind": "BUYBACK", "label": "Public issuer buyback", "verification": "CONFIRMED"},
                {"event_date": "2026-10-01", "kind": "TRADE_SHOW", "label": "Public industry trade show", "verification": "CONFIRMED"},
                {"event_date": "2026-10-12", "kind": "EARNINGS", "label": "Estimated next report", "estimated": True},
            ],
            transactions=transactions, stoploss_rows=stops,
            account_id=account, tenant_session_id=tenant, as_of=AS_OF,
        )
        for event in result["events"]:
            if event["kind"] == "BUY":
                event["label"] = f"Private fill {account}"
        return result

    def release_held_chart(self):
        held, self.held_chart = self.held_chart, None
        if held is not None:
            held[0].fulfill(json=held[1])

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        arguments = {key: values[0] for key, values in parse_qs(url.query).items()}
        path = url.path
        context_switch = request.method == "POST" and (
            path.startswith("/api/sessions/") and path.endswith("/activate")
            or path.startswith("/api/accounts/") and path.endswith("/select")
        )
        if request.method != "GET" and not context_switch:
            self.unexpected.append(f"{request.method} {request.url}")
            route.fulfill(status=500, json={"error": "unexpected_fixture_mutation"})
            return
        if path == "/api/asset-chart" and request.method == "GET":
            self.chart_requests.append(arguments)
            payload = self.bundle(arguments)
            if self.hold_next_chart:
                self.hold_next_chart = False
                self.held_chart = (route, payload)
                return
        elif path == "/api/meta":
            payload = {"app_version": "browser-fixture", "paper_mode": True, "has_session": True, "update": {}}
        elif path == "/api/sessions" and request.method == "GET":
            payload = self.session_payload()
        elif path.startswith("/api/sessions/") and path.endswith("/activate") and request.method == "POST":
            tenant = path.split("/")[3]
            assert tenant in {session["session_id"] for session in self.sessions}
            self.active = tenant
            payload = {"ok": True, **self.session_payload()}
        elif path.startswith("/api/accounts/") and path.endswith("/select") and request.method == "POST":
            account = path.split("/")[3]
            session = next(session for session in self.sessions if session["session_id"] == self.active)
            assert account in {row["id"] for row in session["accounts"]}
            self.selected_accounts[self.active] = account
            session["selected_account_id"] = account
            payload = {"ok": True, "selected_account_id": account}
        elif path == "/api/portfolio":
            account = self.selected_accounts[self.active]
            payload = {
                "account_id": account, "tenant_session_id": self.active,
                "account": {"id": account, "name": "Synthetic", "status": "Active"},
                "rows": [{"Stock": "Preview fixture", "Order Book ID": BOOK, "Volume": "1", "Real-time": "Real-time"}],
                "metrics": {},
            }
        elif path == "/api/orders/open":
            payload = {"items": []}
        elif path == "/api/stoplosses":
            payload = {"items": [], "paper_items": []}
        elif path == "/api/mcp/status":
            payload = {"running": False, "read_write": False, "live_trading": False}
        elif path == "/api/mcp/log":
            payload = {"entries": []}
        elif path == "/api/performance":
            payload = {"chart_points": [], "cash_events": []}
        elif path == "/api/tv/lists":
            payload = {
                "lists": [{"id": "fixture-list", "name": "Synthetic list"}],
                "selected_list": {"id": "fixture-list"},
                "rows": [{"symbol": "TVFIXTURE", "exchange": "NASDAQ", "name": "TV fixture"}],
            }
        elif path == "/api/recommendations/stocks":
            payload = {
                "sources": ["TradingView technicals"],
                "rows": [{"symbol_full": "NYSE:RESEARCH", "name": "Research fixture", "sources": ["TradingView technicals"]}],
            }
        else:
            self.unexpected.append(f"{request.method} {request.url}")
            route.fulfill(status=500, json={"error": "unexpected_fixture_request"})
            return
        route.fulfill(json=payload)


@pytest.fixture
def preview_server(monkeypatch, tmp_path, chromium):
    import uvicorn

    from avanza_mcp.web.app import create_web_app
    from avanza_mcp.web.runtime import WebRuntime

    # Keep the real app/auth/event bus, but never initialize a broker kernel or its local ledgers.
    kernel = SimpleNamespace(shutdown_event=threading.Event(), stop_mcp_bridge=lambda **kwargs: None)
    monkeypatch.setattr("avanza_mcp.web.runtime.WebTradingKernel", lambda *args, **kwargs: kernel)
    monkeypatch.setattr("avanza_mcp.config.WEB_SESSION_FILE", tmp_path / "web-session.json")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")
    listener = socket.socket()
    server = None
    thread = None
    failures = []
    try:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        runtime = WebRuntime(port=port)
        monkeypatch.setattr(runtime, "start_background_loops", lambda: None)
        runtime.auth.attempt_login(runtime.auth.login_token)
        app = create_web_app(runtime)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on", timeout_graceful_shutdown=2))

        def serve():
            try:
                server.run(sockets=[listener])
            except BaseException as exc:
                failures.append(exc)

        thread = threading.Thread(target=serve, daemon=True, name="asset-preview-browser-fixture")
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, f"Fixture server did not start: {failures}"
        yield SimpleNamespace(url=runtime.auth.url, cookie=runtime.auth.session_value)
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=6)
            if thread.is_alive():
                server.force_exit = True
                thread.join(timeout=3)
            assert not thread.is_alive(), "Fixture server did not shut down"
        listener.close()
        assert not failures, f"Fixture server errors: {failures}"


@pytest.fixture
def preview_browser(chromium, preview_server, tmp_path, playwright):
    from avanza_mcp.web.app import _import_map_hashes

    context = chromium.new_context(viewport={"width": 1440, "height": 1000}, device_scale_factor=1, service_workers="block")
    context.add_cookies([{"name": COOKIE_NAME, "value": preview_server.cookie, "url": preview_server.url}])
    context.add_init_script(f"Date.now = () => {int(AS_OF.timestamp() * 1000)};")
    context.add_init_script("""window.previewCspViolations = [];
        document.addEventListener('securitypolicyviolation', event => {
            window.previewCspViolations.push({
                directive: event.effectiveDirective, blocked_uri: event.blockedURI,
                source: event.sourceFile, line: event.lineNumber, column: event.columnNumber,
                sample: event.sample, target: event.target?.nodeName || '',
            });
        });""")
    api = PreviewApi()
    errors = []
    diagnostics = {"csp": []}
    vendor_requests = set()

    def record_page(page):
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(f"{message.text} {message.location}") if message.type == "error" else None)

    def offline_route(route):
        url = urlsplit(route.request.url)
        if url.netloc == "cdn.jsdelivr.net" and Path(url.path).name in VENDORS:
            filename = Path(url.path).name
            vendor_requests.add(filename)
            route.fulfill(
                path=str(STATIC_DIR / "vendor" / filename), content_type="application/javascript",
                headers={"Access-Control-Allow-Origin": "*", "Cross-Origin-Resource-Policy": "cross-origin"},
            )
        elif f"{url.scheme}://{url.netloc}" == preview_server.url:
            if url.path.startswith("/api/") and url.path != "/api/auth/me":
                api.route(route)
            else:
                route.continue_()
        elif url.netloc == "www.tradingview-widget.com":
            route.fulfill(content_type="text/html", body="<!doctype html><title>Offline widget</title><p>Offline TradingView fixture</p>")
        elif url.netloc == "www.tradingview.com" and (url.path.startswith("/symbols/") or url.path == "/chart/"):
            route.fulfill(content_type="text/html", body="<!doctype html><title>Offline TradingView link</title><p>TradingView link fixture</p>")
        else:
            api.unexpected.append(route.request.url)
            route.abort()

    context.on("page", record_page)
    context.route("**/*", offline_route)
    page = context.new_page()
    page.set_default_timeout(10_000)
    try:
        response = page.goto(preview_server.url)
        assert response is not None and response.ok
        csp = response.headers["content-security-policy"]
        assert _import_map_hashes() and _import_map_hashes() in csp
        assert "'unsafe-inline'" not in csp
        playwright.expect(page.get_by_role("button", name="Preview Preview fixture", exact=True)).to_be_visible()
        assert vendor_requests == VENDORS
        yield SimpleNamespace(page=page, api=api, context=context)
    finally:
        try:
            if not page.is_closed():
                page.screenshot(path=str(tmp_path / "asset-preview-final.png"), full_page=True)
                diagnostics = page.evaluate("""async () => ({
                    csp: window.previewCspViolations,
                    style_nodes: [...document.querySelectorAll('style')].map(node => ({
                        text: node.textContent, html: node.outerHTML,
                        parent: node.parentElement?.className || '',
                    })),
                    style_attributes: await Promise.all([...document.querySelectorAll('[style]')].map(async node => ({
                        tag: node.tagName, class_name: node.className, text: node.getAttribute('style'),
                        sha256: btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest(
                            'SHA-256', new TextEncoder().encode(node.getAttribute('style')))))),
                    }))),
                    switcher_labels: [...document.querySelectorAll('.switcher')].map(node => node.textContent.trim()),
                    preview_geometry: Object.fromEntries(['.asset-chart', '.asset-chart-body', '.asset-chart-footer'].map(selector => {
                        const rect = document.querySelector(selector)?.getBoundingClientRect();
                        return [selector, rect ? {top: rect.top, bottom: rect.bottom, width: rect.width, height: rect.height} : null];
                    })),
                })""")
                for node in diagnostics["style_nodes"]:
                    node["sha256"] = base64.b64encode(hashlib.sha256(node["text"].encode()).digest()).decode()
                diagnostics.update(console_errors=errors, chart_requests=api.chart_requests)
                (tmp_path / "asset-preview-diagnostics.json").write_text(json.dumps(diagnostics, indent=2))
        finally:
            try:
                api.release_held_chart()
            finally:
                context.close()
        assert not api.unexpected, f"Unexpected outbound/API requests: {api.unexpected}"
        assert not errors, f"Browser errors: {errors}"
        assert not diagnostics["csp"], f"CSP violations: {diagnostics['csp']}"


def preview_panel(page):
    from playwright.sync_api import expect

    page.get_by_role("button", name="Preview Preview fixture", exact=True).click()
    panel = page.get_by_role("region", name="Asset preview", exact=True)
    panel.scroll_into_view_if_needed()
    expect(panel.get_by_role("heading", name="Preview fixture (PREVIEW)", exact=True)).to_be_visible()
    expect(panel).to_have_attribute("aria-busy", "false")
    return panel


def assert_nonblank_chart(page, panel):
    from playwright.sync_api import expect

    expect(panel.locator(".asset-chart-host canvas").first).to_be_visible()
    # Count series-colored pixels, not grid/text pixels that an empty canvas can still contain.
    page.wait_for_function("""() => [...document.querySelectorAll('.asset-chart-host canvas')].some(canvas => {
        if (canvas.width < 100 || canvas.height < 80) return false;
        const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
        let colored = 0;
        const pricePixels = Math.floor(canvas.height * 0.75) * canvas.width * 4;
        for (let i = 0; i < pricePixels; i += 4) {
            const [r, g, b, a] = pixels.subarray(i, i + 4);
            if (a > 100 && ((g > 90 && g > r * 1.2 && g > b * 1.1) ||
                (r > 100 && r > g * 1.2 && r > b * 1.1) ||
                (b > 120 && b > r * 1.2 && b > g))) colored++;
        }
        return colored > 30;
    })""")
    bounds = panel.locator(".asset-chart-host").bounding_box()
    assert bounds and bounds["width"] >= 150 and bounds["height"] >= 140


def assert_preview_layout(panel):
    body = panel.locator(".asset-chart-body").bounding_box()
    footer = panel.locator(".asset-chart-footer").bounding_box()
    assert body and footer
    bottom = body["y"] + body["height"]
    assert bottom <= footer["y"] + 1, (
        f"Asset event timeline overlaps the footer by {bottom - footer['y']:.2f}px "
        f"(body bottom {bottom:.2f}px; footer top {footer['y']:.2f}px)"
    )
    assert panel.evaluate("node => node.scrollWidth <= node.clientWidth + 1"), "Asset preview overflows horizontally"


@pytest.mark.parametrize("viewport", [{"width": 1440, "height": 1000}, {"width": 390, "height": 844}], ids=["desktop", "mobile"])
def test_portfolio_preview_canvas_controls_and_links(preview_browser, tmp_path, viewport, playwright):
    page, api = preview_browser.page, preview_browser.api
    page.set_viewport_size(viewport)
    panel = preview_panel(page)
    assert_nonblank_chart(page, panel)
    playwright.expect(panel.get_by_text("112 USD", exact=True)).to_be_visible()
    playwright.expect(panel.get_by_text("+12.00%", exact=True)).to_be_visible()
    playwright.expect(panel.get_by_label("My trades & stops", exact=True)).not_to_be_checked()
    playwright.expect(panel.get_by_text("Public issuer buyback", exact=True)).to_be_visible()
    playwright.expect(panel.get_by_text("Public industry trade show", exact=True)).to_be_visible()
    assert all(request["include_private_markers"] == "false" for request in api.chart_requests)
    playwright.expect(panel.get_by_text(re.compile("Private fill"))).to_have_count(0)
    playwright.expect(panel.locator(".asset-chart-timeline.upcoming time")).to_have_text("2026-10-12")
    playwright.expect(panel.get_by_text("Estimated next report", exact=True)).to_be_visible()

    symbol_link = panel.get_by_title("TradingView symbol page", exact=True)
    full_link = panel.get_by_title("Open full TradingView chart", exact=True)
    playwright.expect(symbol_link).to_have_attribute("href", "https://www.tradingview.com/symbols/NASDAQ-PREVIEW/")
    playwright.expect(full_link).to_have_attribute("href", "https://www.tradingview.com/chart/?symbol=NASDAQ%3APREVIEW")
    if viewport["width"] > 900:
        for link in (symbol_link, full_link):
            with page.expect_popup() as opened:
                link.click()
            popup = opened.value
            playwright.expect(popup.get_by_text("TradingView link fixture", exact=True)).to_be_visible()
            assert popup.url == link.get_attribute("href")
            popup.close()

    panel.get_by_role("group", name="Price scale").get_by_role("button", name="%", exact=True).click()
    playwright.expect(panel.get_by_role("button", name="%", exact=True)).to_have_attribute("aria-pressed", "true")
    playwright.expect(panel.get_by_text("From 100", exact=True)).to_be_visible()
    assert_nonblank_chart(page, panel)
    panel.get_by_role("button", name="Price", exact=True).click()
    playwright.expect(panel.get_by_role("button", name="Price", exact=True)).to_have_attribute("aria-pressed", "true")

    with page.expect_response(lambda response: "/api/asset-chart?" in response.url and "period=ONE_WEEK" in response.url):
        panel.get_by_label("Chart period", exact=True).select_option("ONE_WEEK")
    playwright.expect(panel.get_by_text("125 USD", exact=True)).to_be_visible()
    with page.expect_response(lambda response: "/api/asset-chart?" in response.url and "resolution=HOUR" in response.url):
        panel.get_by_label("Chart resolution", exact=True).select_option("HOUR")
    playwright.expect(panel).to_have_attribute("aria-busy", "false")
    assert api.chart_requests[-1]["period"] == "ONE_WEEK"
    assert api.chart_requests[-1]["resolution"] == "HOUR"
    assert_nonblank_chart(page, panel)
    panel.get_by_label("Chart style", exact=True).select_option("line")
    assert_nonblank_chart(page, panel)
    panel.screenshot(path=str(tmp_path / f"asset-preview-{viewport['width']}.png"))
    assert_preview_layout(panel)


@pytest.mark.parametrize("source", ["TradingView lists", "Research candidates"], ids=["tv-list", "research"])
def test_unmapped_list_selection_and_public_tradingview_embed(preview_browser, tmp_path, source, playwright):
    page, api = preview_browser.page, preview_browser.api
    page.get_by_role("button", name=source, exact=True).click()
    name, symbol = ("TV fixture", "NASDAQ:TVFIXTURE") if source == "TradingView lists" else ("Research fixture", "NYSE:RESEARCH")
    dialog = page.locator(".overlay[role='dialog']")
    dialog.get_by_role("button", name=f"Preview {name}", exact=True).click()
    playwright.expect(dialog).to_have_count(0)
    panel = page.get_by_role("region", name="Asset preview", exact=True)
    panel.scroll_into_view_if_needed()
    playwright.expect(panel.get_by_role("heading", name=f"{name} ({symbol.split(':')[1]})", exact=True)).to_be_visible()
    playwright.expect(panel.get_by_text("No native price history", exact=True)).to_be_visible()
    playwright.expect(panel.get_by_label("My trades & stops", exact=True)).to_be_disabled()
    assert api.chart_requests[-1]["tv_symbol"] == symbol
    assert api.chart_requests[-1]["include_private_markers"] == "false"
    assert not {"orderbook_id", "account_id", "tenant_session_id"} & api.chart_requests[-1].keys()
    panel.get_by_role("group", name="Chart provider").get_by_role("button", name="TradingView", exact=True).click()
    frame = panel.locator("iframe")
    playwright.expect(frame).to_be_visible()
    playwright.expect(page.frame_locator(".asset-chart-embed iframe").get_by_text("Offline TradingView fixture")).to_be_visible()
    url = urlsplit(frame.get_attribute("src"))
    configuration = json.loads(unquote(url.fragment))
    assert url.hostname == "www.tradingview-widget.com"
    assert configuration["symbol"] == symbol
    assert not {"account_id", "tenant_session_id", "token", "transactions", "levels"} & configuration.keys()
    assert "fixture-account" not in frame.get_attribute("src")
    playwright.expect(frame).to_have_attribute("referrerpolicy", "no-referrer")
    panel.screenshot(path=str(tmp_path / f"asset-preview-{source.split()[0].lower()}-embed.png"))


def test_session_switch_discards_held_private_response(preview_browser, tmp_path, playwright):
    page, api = preview_browser.page, preview_browser.api
    panel = preview_panel(page)
    panel.get_by_label("My trades & stops", exact=True).check()
    playwright.expect(panel.get_by_text("Private fill fixture-account-a", exact=True)).to_be_visible()
    api.hold_next_chart = True
    panel.get_by_role("button", name="Refresh chart", exact=True).click()
    playwright.expect(panel).to_have_attribute("aria-busy", "true")
    assert api.held_chart is not None
    _, old_payload = api.held_chart
    old_payload["instrument"]["name"] = "STALE PRIVATE RESPONSE"

    page.locator(".switcher select").first.select_option("fixture-tenant-b")
    panel.scroll_into_view_if_needed()
    playwright.expect(panel.get_by_text("Private fill fixture-account-b", exact=True)).to_be_visible()
    api.release_held_chart()
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    playwright.expect(panel.get_by_text("Private fill fixture-account-a", exact=True)).to_have_count(0)
    playwright.expect(panel.get_by_role("heading", name=re.compile("STALE PRIVATE RESPONSE"))).to_have_count(0)
    assert api.chart_requests[-1]["tenant_session_id"] == "fixture-tenant-b"
    assert api.chart_requests[-1]["account_id"] == "fixture-account-b"
    assert_nonblank_chart(page, panel)
    panel.screenshot(path=str(tmp_path / "asset-preview-session-switch.png"))


def test_same_session_account_switch_uses_new_scope_and_discards_held_response(preview_browser, tmp_path, playwright):
    page, api = preview_browser.page, preview_browser.api
    panel = preview_panel(page)
    page.evaluate("""async () => {
        const { store } = await import('/static/store.js');
        store.selectedAccountId = store.portfolio.account_id;
    }""")
    panel.get_by_label("My trades & stops", exact=True).check()
    playwright.expect(panel.get_by_text("Private fill fixture-account-a", exact=True)).to_be_visible()
    api.hold_next_chart = True
    panel.get_by_role("button", name="Refresh chart", exact=True).click()
    playwright.expect(panel).to_have_attribute("aria-busy", "true")
    assert api.held_chart is not None
    api.held_chart[1]["instrument"]["name"] = "STALE ACCOUNT RESPONSE"

    with page.expect_request(lambda request: "/api/asset-chart?" in request.url):
        page.locator(".switcher select").nth(1).select_option("fixture-account-a-second")
    panel.scroll_into_view_if_needed()
    playwright.expect(page.locator(".switcher select").nth(1)).to_have_value("fixture-account-a-second")
    assert api.chart_requests[-1]["account_id"] == "fixture-account-a-second"
    assert api.chart_requests[-1]["tenant_session_id"] == "fixture-tenant-a"
    playwright.expect(panel.get_by_text("Private fill fixture-account-a-second", exact=True)).to_be_visible()
    api.release_held_chart()
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    playwright.expect(panel.get_by_text("Private fill fixture-account-a", exact=True)).to_have_count(0)
    playwright.expect(panel.get_by_role("heading", name=re.compile("STALE ACCOUNT RESPONSE"))).to_have_count(0)
    assert_nonblank_chart(page, panel)
    panel.screenshot(path=str(tmp_path / "asset-preview-account-switch.png"))
