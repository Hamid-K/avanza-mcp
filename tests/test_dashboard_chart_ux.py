"""Dashboard sizing and log-follow regressions using only the offline UI fixture."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from test_asset_chart_browser import (
    assert_nonblank_chart,
    assert_preview_layout,
    preview_browser,  # noqa: F401
    preview_panel,
    preview_server,  # noqa: F401
)


STATIC = Path(__file__).resolve().parents[1] / "avanza_mcp/web/static"
VIEWPORTS = [{"width": 1440, "height": 1000}, {"width": 390, "height": 844}]


def settle(page):
    page.evaluate("""async () => {
        const {nextTick} = await import('vue');
        await nextTick();
        await new Promise(requestAnimationFrame);
        await new Promise(requestAnimationFrame);
    }""")


def log_geometry(page):
    return page.evaluate("""() => {
        const main = document.querySelector('.dashboard-grid');
        const charts = document.querySelector('.dashboard-charts');
        const logs = document.querySelector('.log-panel');
        const mainTop = main.getBoundingClientRect().top;
        const offset = node => node.getBoundingClientRect().top - mainTop + main.scrollTop;
        return {
            chartTop: offset(charts), chartBottom: offset(charts) + charts.getBoundingClientRect().height,
            logTop: offset(logs), logHeight: logs.getBoundingClientRect().height,
            logWidth: logs.clientWidth, logScrollWidth: logs.scrollWidth,
            panes: [...logs.querySelectorAll('.log-scroll')].map(node => ({
                height: node.clientHeight, scrollHeight: node.scrollHeight, top: node.scrollTop,
                tailGap: node.scrollHeight - node.clientHeight - node.scrollTop,
            })),
        };
    }""")


def fill_logs(page):
    page.evaluate("""async () => {
        const {store, handleWsFrame} = await import('/static/store.js');
        store.activityLog = [];
        store.mcpLog = [];
        for (let i = 0; i < 500; i++) handleWsFrame({type: 'mcp_log', payload: {
            timestamp: '12:00:00', message: `Synthetic MCP line ${i}`,
        }});
        for (let i = 0; i < 300; i++) handleWsFrame({type: 'notice', payload: {
            timestamp: '12:00:00', message: `Synthetic Activity line ${i}`, severity: 'information',
        }});
    }""")
    settle(page)


def append_logs(page):
    page.evaluate("""async () => {
        const {handleWsFrame} = await import('/static/store.js');
        const message = 'Synthetic wrapped diagnostic '.repeat(60);
        handleWsFrame({type: 'mcp_log', payload: {timestamp: '12:00:01', message}});
        handleWsFrame({type: 'notice', payload: {timestamp: '12:00:01', message, severity: 'information'}});
    }""")
    settle(page)


def set_height(page, label, value):
    field = page.get_by_role("spinbutton", name=label, exact=True)
    field.fill(str(value))
    field.press("Tab")
    settle(page)


def test_dashboard_sizing_and_follow_contract_is_wired():
    shell = (STATIC / "components/AppShell.js").read_text()
    logs = (STATIC / "components/ActivityLog.js").read_text()
    asset = (STATIC / "components/AssetChart.js").read_text()
    css = (STATIC / "styles/components.css").read_text()
    assert shell.index('class="dashboard-charts"') < shell.index("<ActivityLog")
    assert "performanceChartWidth" in shell and "performanceChartHeight" in shell
    assert shell.index('event.key === "Escape" && maximizedChart.value') < shell.index('event.target.matches("input, select, textarea")')
    assert "avanza.web.layout.logHeight" in logs
    assert "Resize log height" in logs and "max-height: 800px" in css
    assert "requested_resolution" in asset and "available_resolutions" in asset
    assert "assetChartHeight" in asset and "toggle-maximize" in asset


@pytest.mark.parametrize("viewport", VIEWPORTS, ids=["desktop", "mobile"])
def test_logs_stay_below_graphs_with_bounded_independent_scroll(preview_browser, tmp_path, viewport, playwright):
    page = preview_browser.page
    page.set_viewport_size(viewport)
    panel = preview_panel(page)
    assert_nonblank_chart(page, panel)
    set_height(page, "Log height", 340)
    before = log_geometry(page)
    fill_logs(page)
    after = log_geometry(page)
    assert after["logHeight"] == pytest.approx(340, abs=1)
    assert after["logTop"] >= after["chartBottom"]
    assert after["chartTop"] == pytest.approx(before["chartTop"], abs=1)
    assert after["logScrollWidth"] <= after["logWidth"] + 1
    assert all(pane["scrollHeight"] > pane["height"] > 0 for pane in after["panes"])
    assert all(pane["tailGap"] <= 1 for pane in after["panes"])
    append_logs(page)
    assert all(pane["tailGap"] <= 1 for pane in log_geometry(page)["panes"])
    assert page.evaluate("""async () => {
        const {store} = await import('/static/store.js');
        return [store.activityLog.length, store.mcpLog.length];
    }""") == [300, 500]

    page.locator(".log-panel .log-scroll").first.evaluate("node => node.scrollTop = 100")
    append_logs(page)
    reading = log_geometry(page)
    assert reading["panes"][0]["tailGap"] > 24
    assert reading["panes"][1]["tailGap"] <= 1
    page.locator(".log-panel .log-scroll").first.evaluate("node => node.scrollTop = node.scrollHeight")
    append_logs(page)
    assert all(pane["tailGap"] <= 1 for pane in log_geometry(page)["panes"])

    assert_preview_layout(panel)
    panel.screenshot(path=str(tmp_path / f"dashboard-asset-{viewport['width']}.png"))
    page.locator(".performance-chart-pane").screenshot(path=str(tmp_path / f"dashboard-performance-{viewport['width']}.png"))
    page.locator(".log-panel").screenshot(path=str(tmp_path / f"dashboard-logs-{viewport['width']}.png"))
    for remembered in (False, True):
        page.evaluate("""async remembered => {
            const {store} = await import('/static/store.js');
            store.auth.remembered = remembered;
        }""", remembered)
        settle(page)
        trust = page.get_by_role("button", name="Forget Browser" if remembered else "Remember Browser", exact=True)
        playwright.expect(trust).to_be_visible()
        assert trust.evaluate("node => node.getBoundingClientRect().right <= innerWidth + 1")
        assert page.locator(".topbar").evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    page.locator(".topbar").screenshot(path=str(tmp_path / f"dashboard-toolbar-{viewport['width']}.png"))


def test_graph_dimensions_native_resize_maximize_escape_and_reload(preview_browser, tmp_path):
    page = preview_browser.page
    page.set_viewport_size({"width": 1440, "height": 1200})
    panel = preview_panel(page)
    set_height(page, "Asset chart height", 560)
    set_height(page, "Performance chart height", 520)
    assert panel.bounding_box()["height"] == pytest.approx(560, abs=1)
    performance = page.locator(".performance-chart-pane")
    assert performance.bounding_box()["height"] == pytest.approx(520, abs=1)
    before_width = performance.bounding_box()["width"]
    splitter = page.get_by_role("separator", name="Resize graph widths", exact=True)
    splitter.scroll_into_view_if_needed()
    split = splitter.bounding_box()
    page.mouse.move(split["x"] + split["width"] / 2, split["y"] + 40)
    page.mouse.down()
    page.mouse.move(split["x"] + 124, split["y"] + 40, steps=8)
    page.mouse.up()
    settle(page)
    assert performance.bounding_box()["width"] > before_width + 80
    splitter.focus()
    width = float(page.evaluate("localStorage.getItem('avanza.web.layout.performanceChartWidth')"))
    splitter.press("ArrowLeft")
    settle(page)
    assert float(page.evaluate("localStorage.getItem('avanza.web.layout.performanceChartWidth')")) < width

    panel.scroll_into_view_if_needed()
    bounds = panel.bounding_box()
    page.mouse.move(bounds["x"] + bounds["width"] - 4, bounds["y"] + bounds["height"] - 4)
    page.mouse.down()
    page.mouse.move(bounds["x"] + bounds["width"] - 4, bounds["y"] + bounds["height"] + 76, steps=8)
    page.mouse.up()
    page.wait_for_function("document.querySelector('.asset-chart').getBoundingClientRect().height > 600")
    settle(page)
    saved_height = panel.bounding_box()["height"]
    assert float(page.evaluate("localStorage.getItem('avanza.web.layout.assetChartHeight')")) == pytest.approx(saved_height, abs=1)
    assert_nonblank_chart(page, panel)

    panel.get_by_role("button", name="Maximize asset chart", exact=True).click()
    settle(page)
    maximized = panel.bounding_box()
    assert maximized["x"] == pytest.approx(12, abs=1)
    assert maximized["height"] == pytest.approx(1176, abs=1)
    assert maximized["width"] == pytest.approx(1416, abs=1)
    assert_nonblank_chart(page, panel)
    panel.screenshot(path=str(tmp_path / "dashboard-asset-maximized.png"))
    panel.get_by_label("Chart period", exact=True).focus()
    panel.get_by_label("Chart period", exact=True).press("Escape")
    settle(page)
    assert panel.bounding_box()["height"] == pytest.approx(saved_height, abs=1)
    assert float(page.evaluate("localStorage.getItem('avanza.web.layout.assetChartHeight')")) == pytest.approx(saved_height, abs=1)
    page.get_by_role("button", name="Maximize performance chart", exact=True).click()
    settle(page)
    assert performance.bounding_box()["height"] == pytest.approx(1176, abs=1)
    page.get_by_role("button", name="Restore performance chart", exact=True).click()
    settle(page)
    assert performance.bounding_box()["height"] == pytest.approx(520, abs=1)

    set_height(page, "Log height", 380)
    page.get_by_role("separator", name="Resize log height", exact=True).press("ArrowDown")
    settle(page)
    assert log_geometry(page)["logHeight"] == pytest.approx(400, abs=1)
    saved_width = float(page.evaluate("localStorage.getItem('avanza.web.layout.performanceChartWidth')"))
    page.reload()
    panel = preview_panel(page)
    assert panel.bounding_box()["height"] == pytest.approx(saved_height, abs=1)
    assert page.locator(".performance-chart-pane").bounding_box()["height"] == pytest.approx(520, abs=1)
    assert log_geometry(page)["logHeight"] == pytest.approx(400, abs=1)
    assert float(page.get_by_role("separator", name="Resize graph widths").get_attribute("aria-valuenow")) == saved_width
    assert_preview_layout(panel)


def test_all_period_interval_controls_issue_canonical_requests(preview_browser, playwright):
    page, api = preview_browser.page, preview_browser.api
    panel = preview_panel(page)
    period = panel.get_by_label("Chart period", exact=True)
    interval = panel.get_by_label("Chart resolution", exact=True)
    periods = period.locator("option").evaluate_all("nodes => nodes.map(node => node.value)")
    intervals = interval.locator("option").evaluate_all("nodes => nodes.map(node => node.value)")
    assert periods == ["ONE_WEEK", "ONE_MONTH", "THREE_MONTHS", "YEAR_TO_DATE", "ONE_YEAR", "THREE_YEARS", "SINCE_START"]
    assert len(intervals) == 7
    for selected_period in periods:
        for selected_interval in intervals:
            for control, name, value in ((period, "period", selected_period), (interval, "resolution", selected_interval)):
                if control.input_value() != value:
                    with page.expect_response(lambda response, key=name, expected=value: "/api/asset-chart?" in response.url and parse_qs(urlsplit(response.url).query).get(key) == [expected]):
                        control.select_option(value)
                    playwright.expect(panel).to_have_attribute("aria-busy", "false")
            assert_nonblank_chart(page, panel)
    requested_pairs = {(request["period"], request["resolution"]) for request in api.chart_requests}
    assert {(p, r) for p in periods for r in intervals} <= requested_pairs
    assert not any(request["include_private_markers"] != "false" for request in api.chart_requests)


def test_effective_interval_and_period_switch_clear_previous_availability(preview_browser, playwright):
    page, api = preview_browser.page, preview_browser.api
    original_bundle = api.bundle

    def provider_bundle(arguments):
        result = original_bundle(arguments)
        result["chart"]["requested_resolution"] = arguments.get("resolution", "DAY")
        result["chart"]["resolution"] = "DAY"
        result["chart"]["available_resolutions"] = ["DAY", "HOUR"] if arguments["period"] == "ONE_MONTH" else ["DAY", "WEEK"]
        return result

    api.bundle = provider_bundle
    panel = preview_panel(page)
    interval = panel.get_by_label("Chart resolution", exact=True)
    interval.select_option("HOUR")
    playwright.expect(panel).to_have_attribute("aria-busy", "false")
    playwright.expect(panel.locator(".asset-chart-effective-interval")).to_have_text("Interval: Daily (requested 1 hour)")
    assert interval.input_value() == "HOUR"
    unavailable = interval.locator("option[value='FIVE_MINUTES']")
    # Playwright's disabled-state helper follows the enclosing label to the enabled select.
    playwright.expect(unavailable).to_have_attribute("disabled", "")
    assert unavailable.evaluate("node => node.disabled")
    before_requests = len(api.chart_requests)
    interval.focus()
    interval.press("5")
    page.wait_for_timeout(150)
    assert interval.input_value() == "HOUR"
    assert len(api.chart_requests) == before_requests
    # Let the native typeahead buffer expire before the enabled-option positive control.
    page.wait_for_timeout(1200)
    with page.expect_response(lambda response: "/api/asset-chart?" in response.url and parse_qs(urlsplit(response.url).query).get("resolution") == ["DAY"]):
        interval.press("d")
    playwright.expect(panel).to_have_attribute("aria-busy", "false")
    assert interval.input_value() == "DAY"
    with page.expect_response(lambda response: "/api/asset-chart?" in response.url and parse_qs(urlsplit(response.url).query).get("resolution") == ["HOUR"]):
        interval.select_option("HOUR")
    playwright.expect(panel).to_have_attribute("aria-busy", "false")

    api.hold_next_chart = True
    panel.get_by_label("Chart period", exact=True).select_option("ONE_WEEK")
    page.wait_for_function("document.querySelector('.asset-chart').getAttribute('aria-busy') === 'true'")
    assert interval.locator("option:disabled").count() == 0
    assert panel.locator(".asset-chart-effective-interval").count() == 0
    api.release_held_chart()
    playwright.expect(panel).to_have_attribute("aria-busy", "false")
    playwright.expect(panel.locator(".asset-chart-effective-interval")).to_have_text("Interval: Daily (requested 1 hour unavailable)")
    assert interval.input_value() == "HOUR"
    assert interval.locator("option[value='HOUR']").evaluate("node => !node.disabled")
    assert interval.locator("option[value='WEEK']").evaluate("node => !node.disabled")
    assert_nonblank_chart(page, panel)


@pytest.mark.parametrize("viewport", VIEWPORTS, ids=["desktop", "mobile"])
def test_mcp_log_order_and_auto_scroll_across_views(preview_browser, tmp_path, playwright, viewport):
    page = preview_browser.page
    page.set_viewport_size(viewport)
    with page.expect_response(lambda response: urlsplit(response.url).path == "/api/mcp/log"):
        page.get_by_role("tab", name="MCP", exact=True).click()
    panel = page.locator(".mcp-log-panel")
    playwright.expect(panel.get_by_role("heading", name="MCP Log", exact=True)).to_be_visible()
    newest = panel.get_by_role("checkbox", name="Newest first")
    follow = panel.get_by_role("checkbox", name="Auto-scroll")
    host = panel.locator(".log-scroll")
    lines = host.locator(".log-line")
    fill_logs(page)
    assert host.evaluate("node => node.scrollHeight > node.clientHeight")
    assert host.evaluate("node => node.scrollHeight - node.clientHeight - node.scrollTop <= 1")
    assert lines.first.inner_text().endswith("line 0")
    assert lines.last.inner_text().endswith("line 499")
    host.evaluate("node => node.scrollTop = 100")
    append_logs(page)
    assert host.evaluate("node => node.scrollHeight - node.clientHeight - node.scrollTop <= 1")

    # New rows and evicted rows have different heights. Pausing must preserve
    # the visible event, not just the numeric scroll offset or the buffer size.
    def reading_position():
        return host.evaluate("""node => {
            const top = node.getBoundingClientRect().top;
            const row = [...node.children].find(el => el.getBoundingClientRect().bottom > top + 2);
            return [row.textContent, row.getBoundingClientRect().top - top];
        }""")

    for reverse in (False, True):
        newest.set_checked(reverse)
        settle(page)
        if reverse:
            assert host.evaluate("node => node.scrollTop") == 0
            assert "wrapped diagnostic" in lines.first.inner_text()
        follow.uncheck()
        host.evaluate("node => node.scrollTop = node.scrollHeight / 2")
        before = reading_position()
        append_logs(page)
        after = reading_position()
        assert after[0] == before[0] and after[1] == pytest.approx(before[1], abs=1)
        assert lines.count() == 500
        follow.check()
        settle(page)
        if reverse:
            assert host.evaluate("node => node.scrollTop") == 0
        else:
            assert host.evaluate("node => node.scrollHeight - node.clientHeight - node.scrollTop <= 1")

    host.evaluate("node => node.scrollTop = 100")
    append_logs(page)
    assert host.evaluate("node => node.scrollTop") == 0
    assert page.evaluate("""async () => {
        const {store} = await import('/static/store.js');
        return store.mcpLog[0].message;
    }""") == "Synthetic MCP line 4"
    assert panel.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    panel.screenshot(path=str(tmp_path / "standalone-mcp-log.png"))

    follow.uncheck()
    page.get_by_role("tab", name="Dashboard", exact=True).click()
    live = page.locator(".mcp-pane")
    playwright.expect(live.get_by_role("checkbox", name="Newest first")).to_be_checked()
    playwright.expect(live.get_by_role("checkbox", name="Auto-scroll")).not_to_be_checked()
    assert "wrapped diagnostic" in live.locator(".log-line").first.inner_text()
    assert log_geometry(page)["panes"][0]["tailGap"] <= 1
    page.reload()
    playwright.expect(live.get_by_role("checkbox", name="Newest first")).to_be_checked()
    playwright.expect(live.get_by_role("checkbox", name="Auto-scroll")).not_to_be_checked()
    fill_logs(page)
    assert live.locator(".log-line").first.inner_text().endswith("line 499")
    live.get_by_role("checkbox", name="Auto-scroll").check()
    newest_live = live.locator(".log-scroll")
    newest_live.evaluate("node => node.scrollTop = 100")
    append_logs(page)
    assert newest_live.evaluate("node => node.scrollTop") == 0
    live.get_by_role("checkbox", name="Newest first").uncheck()
    settle(page)
    assert log_geometry(page)["panes"][1]["tailGap"] <= 1
