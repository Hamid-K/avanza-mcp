"""Synthetic watchlist refresh regressions using conftest's shared Chromium."""

from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[1] / "avanza_mcp" / "web" / "static"

HTML = """<!doctype html><html><head>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles/tokens.css">
<link rel="stylesheet" href="/static/styles/base.css">
<link rel="stylesheet" href="/static/styles/components.css">
<script type="importmap">{"imports":{"vue":"/static/vendor/vue.esm-browser.prod.js"}}</script>
</head><body><div id="app"></div><script type="module">
import {createApp, ref, nextTick} from 'vue';
import TvListsOverlay from '/static/components/TvListsOverlay.js';
import {store} from '/static/store.js';
window.fixtureStore = store;
window.fixtureOpen = ref(window.fixtureInitiallyOpen);
window.fixtureOverlay = ref(null);
window.fixtureAssets = [];
window.fixtureFlush = nextTick;
const app = createApp({
  components: {TvListsOverlay},
  setup() {
    return {open: window.fixtureOpen, overlay: window.fixtureOverlay,
      captureAsset: asset => window.fixtureAssets.push(asset)};
  },
  template: `<TvListsOverlay :open="open" ref="overlay" @close="open = false"
    @select-asset="captureAsset" />`
});
app.mount('#app');
window.fixtureUnmount = () => app.unmount();
</script></body></html>"""

MOCK_FETCH_AND_TIMERS = r"""
(() => {
  let timerId = 0;
  const clock = window.fixtureClock = {
    intervals: new Map(), cleared: [],
    tick() { for (const timer of [...this.intervals.values()]) timer.callback(); },
    fireCleared() { for (const callback of this.cleared) callback(); }
  };
  window.setInterval = (callback, ms) => {
    const id = ++timerId;
    clock.intervals.set(id, {callback, ms});
    return id;
  };
  window.clearInterval = id => {
    const timer = clock.intervals.get(id);
    if (timer) clock.cleared.push(timer.callback);
    clock.intervals.delete(id);
  };
  const fixture = window.fixtureApi = {
    requests: [], pending: new Map(), active: 0, maxActive: 0, unexpected: [],
    respond(index, payload, status = 200) {
      const request = this.pending.get(index);
      this.pending.delete(index);
      request.resolve(new Response(JSON.stringify(payload), {
        status, headers: {'Content-Type': 'application/json'}
      }));
    },
    fail(index) {
      const request = this.pending.get(index);
      this.pending.delete(index);
      request.reject(new Error('Synthetic connection failure'));
    }
  };
  window.fetch = (input, options = {}) => {
    const url = new URL(input, location.href);
    const method = options.method || 'GET';
    if (url.origin !== location.origin || url.pathname !== '/api/tv/lists' || method !== 'GET') {
      fixture.unexpected.push({url: url.href, method});
      return Promise.reject(new Error('Unexpected fixture request'));
    }
    const index = fixture.requests.length;
    fixture.requests.push({listId: url.searchParams.get('list_id') || '',
      revision: window.fixtureStore.contextRevision});
    fixture.active += 1;
    fixture.maxActive = Math.max(fixture.maxActive, fixture.active);
    return new Promise((resolve, reject) => {
      fixture.pending.set(index, {resolve, reject});
    }).finally(() => { fixture.active -= 1; });
  };
})();
"""


@pytest.fixture
def tv_lists_browser(chromium):
    contexts = []

    def open_overlay(*, initially_open=True):
        context = chromium.new_context(
            viewport={"width": 1280, "height": 800}, service_workers="block"
        )
        contexts.append(context)
        context.add_init_script(
            MOCK_FETCH_AND_TIMERS
            + f"\nwindow.fixtureInitiallyOpen = {str(initially_open).lower()};"
        )
        unexpected, errors = [], []

        def route_request(route):
            url = urlsplit(route.request.url)
            if url.hostname != "lists-refresh.invalid":
                unexpected.append(route.request.url)
                route.abort()
            elif url.path == "/":
                route.fulfill(content_type="text/html", body=HTML)
            elif url.path.startswith("/static/"):
                file = (STATIC / url.path.removeprefix("/static/")).resolve()
                assert file.is_relative_to(STATIC.resolve()) and file.is_file()
                route.fulfill(
                    content_type="text/javascript" if file.suffix == ".js" else "text/css",
                    body=file.read_bytes(),
                )
            else:
                unexpected.append(route.request.url)
                route.abort()

        context.route("**/*", route_request)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://lists-refresh.invalid/")
        page.wait_for_function("window.fixtureOverlay && fixtureOverlay.value")
        return SimpleNamespace(page=page, unexpected=unexpected, errors=errors)

    yield open_overlay
    for context in contexts:
        context.close()


def payload(list_id="a", *, name="Cached Alpha", warning="Cached warning"):
    return {
        "lists": [{"id": key, "name": key.upper()} for key in ("a", "b", "c")],
        "selected_list": {"id": list_id},
        "rows": [{"symbol": name, "name": name, "last": 10, "zacks_rank": 2}],
        "warning": warning,
        "warnings": ["Synthetic source notice"],
    }


def respond(page, index, result, status=200):
    page.evaluate(
        "([index, result, status]) => fixtureApi.respond(index, result, status)",
        [index, result, status],
    )


def settled(page):
    page.wait_for_function("fixtureApi.active === 0 && !fixtureOverlay.value.loading")
    page.evaluate("fixtureFlush()")


def seed(page):
    page.wait_for_function("fixtureApi.requests.length === 1")
    respond(page, 0, payload())
    settled(page)


def snapshot(page, view="fixtureOverlay.value"):
    return page.evaluate(
        f"() => {{ const view = {view}; return {{lists: view.lists, rows: view.rows, "
        "selected: view.selected, error: view.error, notice: view.notice}; }"
    )


def assert_clean(fixture):
    assert not fixture.errors and not fixture.unexpected
    assert fixture.page.evaluate("fixtureApi.unexpected.length === 0")
    assert fixture.page.evaluate("fixtureApi.maxActive") <= 1


@pytest.mark.parametrize("server_selection", [True, False])
def test_initial_open_accepts_default_without_duplicate_load(tv_lists_browser, server_selection):
    fixture = tv_lists_browser()
    page = fixture.page
    result = payload()
    if not server_selection:
        result.pop("selected_list")
    respond(page, 0, result)
    settled(page)
    assert page.evaluate("fixtureApi.requests") == [{"listId": "", "revision": 0}]
    assert page.locator("select").input_value() == "a"
    assert page.get_by_role("button", name="Preview Cached Alpha").is_visible()
    assert page.locator(".notice").inner_text() == "Cached warning Synthetic source notice"
    assert page.evaluate("[...fixtureClock.intervals.values()].map(timer => timer.ms)") == [15000]
    assert_clean(fixture)


def test_periodic_and_manual_refreshes_coalesce_while_loading(tv_lists_browser):
    fixture = tv_lists_browser()
    page = fixture.page
    seed(page)
    page.get_by_role("button", name="Refresh TradingView lists").click()
    page.evaluate("() => { for (let i = 0; i < 5; i++) { fixtureClock.tick(); fixtureOverlay.value.load(); } }")
    assert page.evaluate("fixtureApi.requests.length") == 2
    assert page.get_by_role("button", name="Refresh TradingView lists").is_disabled()
    assert page.get_by_role("button", name="Preview Cached Alpha").is_visible()
    respond(page, 1, payload(name="Intermediate Alpha"))
    page.wait_for_function("fixtureApi.requests.length === 3")
    assert page.evaluate("fixtureOverlay.value.loading")
    respond(page, 2, payload(name="Refreshed Alpha"))
    settled(page)
    assert page.evaluate("fixtureApi.requests") == [
        {"listId": "", "revision": 0},
        {"listId": "a", "revision": 0},
        {"listId": "a", "revision": 0},
    ]
    page.get_by_role("button", name="Preview Refreshed Alpha").wait_for()
    page.evaluate("fixtureClock.tick()")
    assert page.evaluate("fixtureApi.requests.length") == 4
    respond(page, 3, payload(name="Periodic Alpha"))
    settled(page)
    assert page.get_by_role("button", name="Refresh TradingView lists").is_enabled()
    assert_clean(fixture)


@pytest.mark.parametrize("latest_list", ["a", "c"])
@pytest.mark.parametrize("stale_failure", [False, True])
def test_selection_and_context_reload_latest_only(tv_lists_browser, latest_list, stale_failure):
    fixture = tv_lists_browser()
    page = fixture.page
    seed(page)
    cached = snapshot(page)
    page.get_by_role("button", name="Refresh TradingView lists").click()
    page.evaluate(
        "async latest => { fixtureOverlay.value.selected = 'b'; fixtureStore.contextRevision++; "
        "fixtureOverlay.value.selected = latest; fixtureStore.contextRevision++; await fixtureFlush(); }",
        latest_list,
    )
    assert page.evaluate("fixtureApi.requests.length") == 2
    if stale_failure:
        respond(page, 1, {"detail": "Stale failure"}, 502)
    else:
        respond(page, 1, payload("b", name="Stale Beta", warning="Stale warning"))
    page.wait_for_function("fixtureApi.requests.length === 3")
    expected = {**cached, "selected": latest_list}
    assert snapshot(page) == expected
    assert page.evaluate("fixtureApi.requests[2]") == {"listId": latest_list, "revision": 2}
    respond(page, 2, payload(latest_list, name="Latest selection"))
    settled(page)
    assert page.evaluate("fixtureApi.requests.length") == 3
    page.get_by_role("button", name="Preview Latest selection").wait_for()
    assert_clean(fixture)


@pytest.mark.parametrize("trigger", ["selection", "context"])
def test_each_reload_trigger_queues_latest_during_followup(tv_lists_browser, trigger):
    fixture = tv_lists_browser()
    page = fixture.page
    seed(page)
    cached_rows = snapshot(page)["rows"]

    def change(target):
        if trigger == "selection":
            page.locator("select").select_option(target)
        else:
            page.evaluate("fixtureStore.contextRevision++")

    change("b")
    page.wait_for_function("fixtureApi.requests.length === 2")
    change("c")
    assert page.evaluate("fixtureApi.requests.length") == 2
    respond(page, 1, payload("b", name="Superseded first request"))
    page.wait_for_function("fixtureApi.requests.length === 3")
    assert snapshot(page)["rows"] == cached_rows
    assert page.evaluate("fixtureApi.requests[2]") == {
        "listId": "c" if trigger == "selection" else "a",
        "revision": 0 if trigger == "selection" else 2,
    }
    change("b")
    assert page.evaluate("fixtureApi.requests.length") == 3
    respond(page, 2, payload("c", name="Superseded queued request"))
    page.wait_for_function("fixtureApi.requests.length === 4")
    assert snapshot(page)["rows"] == cached_rows
    assert page.evaluate("fixtureApi.requests[3]") == {
        "listId": "b" if trigger == "selection" else "a",
        "revision": 0 if trigger == "selection" else 3,
    }
    respond(page, 3, payload("b" if trigger == "selection" else "a", name="Final request"))
    settled(page)
    assert page.evaluate("fixtureApi.requests.length") == 4
    page.get_by_role("button", name="Preview Final request").wait_for()
    assert_clean(fixture)


@pytest.mark.parametrize("failure", ["http", "connection"])
def test_refresh_errors_preserve_visible_cache_and_recover(tv_lists_browser, failure):
    fixture = tv_lists_browser()
    page = fixture.page
    seed(page)
    cached = snapshot(page)
    page.get_by_role("button", name="Refresh TradingView lists").click()
    if failure == "http":
        respond(page, 1, {"detail": "Synthetic source failure"}, 502)
        expected_error = "Synthetic source failure"
    else:
        page.evaluate("fixtureApi.fail(1)")
        expected_error = "Synthetic connection failure"
    settled(page)
    assert snapshot(page) == {**cached, "error": expected_error}
    assert page.locator(".error").inner_text() == expected_error
    page.get_by_role("button", name="Preview Cached Alpha").click()
    assert page.evaluate("fixtureAssets[0].name") == "Cached Alpha"
    page.get_by_role("button", name="Refresh TradingView lists").click()
    respond(page, 2, payload(name="Recovered Alpha", warning=""))
    settled(page)
    assert page.locator(".error").count() == 0
    page.get_by_role("button", name="Preview Recovered Alpha").wait_for()
    assert_clean(fixture)


@pytest.mark.parametrize("closed_failure", [False, True])
def test_close_discards_pending_reload_and_late_response(tv_lists_browser, closed_failure):
    fixture = tv_lists_browser()
    page = fixture.page
    seed(page)
    cached = snapshot(page)
    page.get_by_role("button", name="Refresh TradingView lists").click()
    page.evaluate("fixtureClock.tick()")
    page.get_by_role("button", name="Close", exact=True).click()
    page.wait_for_function("!fixtureOverlay.value.props.open")
    assert page.evaluate("fixtureClock.intervals.size") == 0
    if closed_failure:
        respond(page, 1, {"detail": "Closed failure"}, 502)
    else:
        respond(page, 1, payload("b", name="Closed Beta"))
    settled(page)
    page.evaluate("() => { fixtureOverlay.value.load(); fixtureClock.fireCleared(); }")
    assert snapshot(page) == cached
    assert page.evaluate("fixtureApi.requests.length") == 2
    assert page.get_by_role("dialog").count() == 0
    assert_clean(fixture)


def test_reopen_waits_for_old_request_and_keeps_one_timer(tv_lists_browser):
    fixture = tv_lists_browser()
    page = fixture.page
    seed(page)
    cached = snapshot(page)
    page.get_by_role("button", name="Refresh TradingView lists").click()
    page.evaluate("async () => { fixtureOpen.value = false; await fixtureFlush(); fixtureOpen.value = true; await fixtureFlush(); }")
    assert page.evaluate("fixtureApi.requests.length") == 2
    assert page.evaluate("fixtureClock.intervals.size") == 1
    assert page.evaluate("fixtureOverlay.value.loading")
    respond(page, 1, payload("b", name="Before close"))
    page.wait_for_function("fixtureApi.requests.length === 3")
    assert snapshot(page) == cached
    respond(page, 2, payload("b", name="Reopened Beta"))
    settled(page)
    assert page.locator("select").input_value() == "b"
    assert page.evaluate("fixtureApi.requests.length") == 3
    assert page.evaluate("fixtureClock.intervals.size") == 1
    page.get_by_role("button", name="Preview Reopened Beta").wait_for()
    assert_clean(fixture)


def test_unmount_cleans_timer_and_ignores_queued_and_late_work(tv_lists_browser):
    fixture = tv_lists_browser()
    page = fixture.page
    seed(page)
    cached = snapshot(page)
    page.get_by_role("button", name="Refresh TradingView lists").click()
    page.evaluate("() => { fixtureClock.tick(); window.fixtureDetached = fixtureOverlay.value; fixtureUnmount(); }")
    assert page.evaluate("fixtureClock.intervals.size") == 0
    respond(page, 1, payload("b", name="After unmount"))
    page.wait_for_function("fixtureApi.active === 0 && !fixtureDetached.loading")
    page.evaluate("() => { fixtureDetached.load(); fixtureClock.fireCleared(); }")
    assert snapshot(page, "fixtureDetached") == cached
    assert page.evaluate("fixtureApi.requests.length") == 2
    assert_clean(fixture)


def test_closed_mount_stays_idle_until_open(tv_lists_browser):
    fixture = tv_lists_browser(initially_open=False)
    page = fixture.page
    page.evaluate("async () => { fixtureOverlay.value.selected = 'b'; fixtureStore.contextRevision++; await fixtureFlush(); }")
    assert page.evaluate("fixtureApi.requests.length") == 0
    assert page.evaluate("fixtureClock.intervals.size") == 0
    page.evaluate("async () => { fixtureOpen.value = true; await fixtureFlush(); }")
    assert page.evaluate("fixtureApi.requests") == [{"listId": "b", "revision": 1}]
    respond(page, 0, payload("b", name="Opened Beta"))
    settled(page)
    assert page.evaluate("fixtureClock.intervals.size") == 1
    assert_clean(fixture)
