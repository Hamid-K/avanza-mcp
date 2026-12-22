"""Offline Chromium authorization regressions, with mocked fetch and no broker/server."""

import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.browser
STATIC = Path(__file__).resolve().parents[1] / "avanza_mcp" / "web" / "static"

HTML = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles/tokens.css">
<link rel="stylesheet" href="/static/styles/base.css">
<link rel="stylesheet" href="/static/styles/components.css">
<script type="importmap">{"imports":{"vue":"/static/vendor/vue.esm-browser.prod.js"}}</script></head>
<body><main class="main"><div id="app"></div></main><script type="module">
import {createApp} from 'vue';
import McpPanel from '/static/components/McpPanel.js';
import {store, applySessions, handleWsFrame} from '/static/store.js';
import * as actions from '/static/actions.js';
store.auth.authenticated = true;
store.meta.paper_mode = true;
applySessions(window.fixtureApi.sessionPayload());
window.fixtureStore = store;
window.fixtureActions = actions;
window.fixtureWs = handleWsFrame;
createApp(McpPanel).mount('#app');
</script></body></html>"""

MOCK_FETCH = r"""
(() => {
  const clone = value => JSON.parse(JSON.stringify(value));
  const fixture = window.fixtureApi = {
    active: 'tenant-a', running: true, readWrite: true, paper: true, revision: 0,
    authorized: [], requests: [], held: {}, hold: {}, failure: {}, nextStatus: null,
    sessions: ['a', 'b'].map(letter => ({
      session_id: 'tenant-' + letter, label: 'Fixture ' + letter.toUpperCase(),
      auth_valid: true, selected_account_id: 'account-' + letter + '-1',
      accounts: [1, 2].map(number => ({id: 'account-' + letter + '-' + number,
        name: (letter === 'a' ? 'Personal' : 'Company') + (number === 1 ? ' savings' : ' reserve'), type: 'ISK'}))
    })),
    sessionPayload() { return clone({sessions: this.sessions, active_session_id: this.active}); },
    eligible() {
      return this.sessions.filter(session => session.auth_valid).flatMap(session => session.accounts.map(account => ({
        tenant_session_id: session.session_id, account_id: account.id, account_name: account.name
      })));
    },
    status() {
      const session = this.sessions.find(row => row.session_id === this.active);
      const account = session?.accounts.find(row => row.id === session.selected_account_id);
      const eligible = this.eligible();
      const authorized = eligible.filter(row => this.authorized.includes(row.tenant_session_id + '/' + row.account_id));
      const all = eligible.length > 0 && authorized.length === eligible.length;
      return clone({running: this.running, read_write: this.readWrite, paper_mode: this.paper, paper_supported: true,
        proxy_command: 'python avanza_cli.py mcp', url: '', token: '', authorization_scope: 'ACCOUNT',
        active_session_id: this.active, selected_account_id: account?.id || null,
        selected_account_name: account?.name || '',
        live_trading: authorized.some(row => row.tenant_session_id === this.active && row.account_id === account?.id),
        eligible_account_count: eligible.length, authorized_account_count: authorized.length,
        all_accounts_authorized: all, authorization_state: all ? 'ALL' : authorized.length ? 'PARTIAL' : 'NONE',
        authorization_revision: this.revision, eligible_accounts: eligible, authorized_accounts: authorized});
    },
    release(key) { const resolve = this.held[key]; delete this.held[key]; resolve(); }
  };
  window.fetch = async (input, options = {}) => {
    const path = new URL(input, location.href).pathname;
    const method = options.method || 'GET';
    const body = options.body ? JSON.parse(options.body) : null;
    const key = method + ' ' + path;
    fixture.requests.push({path, method, body});
    const delay = fixture.hold[key] ? new Promise(resolve => { fixture.held[key] = resolve; delete fixture.hold[key]; }) : null;
    const failure = fixture.failure[key]; delete fixture.failure[key];
    if (failure) {
      if (delay) await delay;
      return new Response(JSON.stringify({detail: failure.detail}), {status: failure.status, headers: {'Content-Type': 'application/json'}});
    }
    let payload;
    if (key === 'GET /api/mcp/status') {
      payload = fixture.nextStatus || fixture.status(); fixture.nextStatus = null;
    } else if (key === 'GET /api/mcp/log') payload = {entries: [{timestamp: '12:00:00', message: 'Synthetic existing MCP event'}]};
    else if (key === 'GET /api/meta') payload = {paper_mode: fixture.paper, has_session: !!fixture.active};
    else if (key === 'GET /api/sessions') payload = fixture.sessionPayload();
    else if (key === 'POST /api/mcp/live-trading') {
      const targets = body.scope === 'all' ? fixture.eligible() : [{tenant_session_id: body.tenant_session_id, account_id: body.account_id}];
      for (const target of targets) {
        const id = target.tenant_session_id + '/' + target.account_id;
        fixture.authorized = fixture.authorized.filter(value => value !== id);
        if (body.enabled) fixture.authorized.push(id);
      }
      if (body.enabled) fixture.paper = false;
      fixture.revision += 1;
      payload = fixture.status();
    } else if (key === 'POST /api/mcp/read-write') {
      fixture.readWrite = body.enabled;
      if (!body.enabled) fixture.authorized = [];
      fixture.revision += 1;
      payload = fixture.status();
    } else if (key === 'POST /api/mcp/bridge') {
      fixture.running = body.enabled; payload = fixture.status();
    } else if (method === 'POST' && path.endsWith('/activate')) {
      if (delay) await delay;
      fixture.active = decodeURIComponent(path.split('/')[3]);
      payload = fixture.sessionPayload();
      return new Response(JSON.stringify(payload), {status: 200});
    } else if (method === 'POST' && path.endsWith('/select')) {
      const session = fixture.sessions.find(row => row.session_id === fixture.active);
      if (delay) await delay;
      session.selected_account_id = decodeURIComponent(path.split('/')[3]);
      return new Response(JSON.stringify({selected_account_id: session.selected_account_id}), {status: 200});
    } else if (method === 'DELETE' && path.startsWith('/api/sessions/')) {
      fixture.sessions = fixture.sessions.filter(row => row.session_id !== path.split('/')[3]);
      if (!fixture.sessions.some(row => row.session_id === fixture.active)) fixture.active = fixture.sessions[0]?.session_id || null;
      fixture.authorized = fixture.authorized.filter(id => !id.startsWith(path.split('/')[3] + '/'));
      fixture.revision += 1; payload = fixture.sessionPayload();
    } else if (method === 'POST' && ['/api/sessions', '/api/sessions/batch'].includes(path)) {
      fixture.sessions.forEach(session => {session.auth_valid = true;});
      fixture.revision += 1; payload = {...fixture.sessionPayload(), ok: true};
    } else if (key === 'GET /api/portfolio') {
      payload = {account_id: fixture.sessions.find(row => row.session_id === fixture.active)?.selected_account_id, rows: []};
    } else if (key === 'GET /api/orders/open') payload = {items: []};
    else if (key === 'GET /api/stoplosses') payload = {items: [], paper_items: []};
    else throw new Error('Unexpected mock request: ' + key);
    if (delay) await delay;
    return new Response(JSON.stringify(payload), {status: 200, headers: {'Content-Type': 'application/json'}});
  };
})();
"""


@pytest.fixture
def authorization_browser(chromium, tmp_path):
    contexts = []

    def open_panel(*, viewport=None, setup=""):
        context = chromium.new_context(viewport=viewport or {"width": 1280, "height": 800}, service_workers="block")
        contexts.append(context)
        context.add_init_script(MOCK_FETCH + "\n" + setup)
        unexpected, errors, dialogs = [], [], []

        def route_request(route):
            url = urlsplit(route.request.url)
            if url.hostname != "authorization.invalid":
                unexpected.append(route.request.url)
                route.abort()
            elif url.path == "/":
                route.fulfill(content_type="text/html", body=HTML)
            elif url.path.startswith("/static/"):
                file = (STATIC / url.path.removeprefix("/static/")).resolve()
                assert file.is_relative_to(STATIC.resolve()) and file.is_file()
                route.fulfill(content_type="text/javascript" if file.suffix == ".js" else "text/css", body=file.read_bytes())
            else:
                unexpected.append(route.request.url)
                route.abort()

        context.route("**/*", route_request)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.dismiss()))
        page.goto("http://authorization.invalid/")
        page.wait_for_function("window.fixtureStore && !window.fixtureStore.mcpPending")
        return SimpleNamespace(page=page, unexpected=unexpected, errors=errors, dialogs=dialogs, tmp_path=tmp_path)

    yield open_panel
    for context in contexts:
        context.close()


def settled(page):
    page.wait_for_function("!fixtureStore.mcpBusy && !fixtureStore.mcpPending && !fixtureStore.mcpContextPending")


def writes(page, path="/api/mcp/live-trading"):
    return page.evaluate("path => fixtureApi.requests.filter(row => row.method === 'POST' && row.path === path).map(row => row.body)", path)


def assert_clean(fixture):
    assert not fixture.errors and not fixture.unexpected and not fixture.dialogs
    assert not fixture.page.evaluate("fixtureApi.requests.some(row => row.path === '/api/paper/mode')")


def test_order_view_ignores_foreign_frame_and_shows_unavailable_not_empty(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.evaluate("""async () => {
      const {createApp} = await import('vue');
      const {default: panel} = await import('/static/components/OpenOrdersPanel.js');
      createApp(panel).mount(document.body.appendChild(document.createElement('div')));
      window.pushOrders = overrides => fixtureWs({type:'orders', payload:{
        tenant_session_id:'tenant-a', account_id:'account-a-1', available:true,
        last_success_at:'2030-01-03T08:54:01+00:00', items:[], fund_orders_available:true, fund_orders:[],
        paper_items:[], ...overrides
      }});
      pushOrders({fund_orders:[{instrument_name:'Synthetic fund', side:'BUY', status:'PENDING'}]});
    }""")
    page.get_by_text("Synthetic fund", exact=True).wait_for()
    assert page.get_by_role("button", name="Cancel order for Synthetic fund").count() == 0
    page.evaluate("pushOrders({account_id:'account-a-2', items:[{Stock:'Other account order'}]})")
    assert page.get_by_text("Synthetic fund", exact=True).is_visible()
    assert page.get_by_text("Other account order").count() == 0
    page.evaluate("pushOrders({available:false, items:null, fund_orders:null, fund_orders_available:false})")
    page.get_by_text("Live orders unavailable", exact=True).wait_for()
    assert page.get_by_text("Last successful live order read: 2030-01-03T08:54:01+00:00").is_visible()
    assert page.get_by_text("No open orders", exact=True).count() == 0
    assert page.get_by_text("Synthetic fund", exact=True).count() == 0
    page.evaluate("pushOrders({})")
    page.get_by_text("No open orders", exact=True).wait_for()
    assert_clean(fixture)


def test_paper_capability_is_not_paper_mode_or_unknown(authorization_browser):
    fixture = authorization_browser(setup="fixtureApi.paper=false;")
    page = fixture.page
    mode = page.locator("dt", has_text="Paper mode").locator("xpath=following-sibling::dd[1]")
    supported = page.locator("dt", has_text="Paper capability").locator("xpath=following-sibling::dd[1]")
    assert (mode.inner_text(), supported.inner_text()) == ("off", "supported")
    page.evaluate("""() => {
      const payload = fixtureApi.status(); delete payload.paper_mode;
      fixtureWs({type: 'mcp_status', payload});
    }""")
    assert (mode.inner_text(), supported.inner_text()) == ("unknown", "supported")
    assert_clean(fixture)


def test_selected_account_authorize_and_revoke_atomic_paper_mode(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    assert page.locator(".live-auth-label").inner_text() == "Personal savings"
    assert page.locator(".live-auth-count").inner_text() == "0 of 4 authorized"
    assert page.locator(".live-auth-strip").get_by_role("checkbox").count() == 0
    page.locator(".mcp-log-panel").get_by_text("Synthetic existing MCP event", exact=False).wait_for()
    page.get_by_role("button", name="Authorize account", exact=True).click()
    settled(page)
    assert writes(page) == [{"scope": "account", "tenant_session_id": "tenant-a", "account_id": "account-a-1", "enabled": True, "acknowledge": True}]
    assert page.locator(".live-auth-count").inner_text() == "1 of 4 authorized"
    assert page.locator(".live-auth-global").inner_text().startswith("Mixed")
    assert page.evaluate("!fixtureStore.meta.paper_mode && !fixtureStore.mcp.paper_mode")
    page.get_by_role("button", name="Revoke account", exact=True).click()
    settled(page)
    assert writes(page)[-1] == {"scope": "account", "tenant_session_id": "tenant-a", "account_id": "account-a-1", "enabled": False}
    assert page.locator(".live-auth-count").inner_text() == "0 of 4 authorized"
    assert page.evaluate("fixtureStore.mcp.live_trading === false")
    assert_clean(fixture)


def test_all_authorize_single_revoke_restore_all_then_revoke_all(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.get_by_role("button", name="Enable all", exact=True).click()
    settled(page)
    assert writes(page) == [{"scope": "all", "enabled": True, "acknowledge": True}]
    assert page.locator(".live-auth-count").inner_text() == "4 of 4 authorized"
    assert page.get_by_role("button", name="Enable all", exact=True).is_disabled()
    page.get_by_role("button", name="Revoke account", exact=True).click()
    settled(page)
    assert page.locator(".live-auth-count").inner_text() == "3 of 4 authorized"
    assert page.locator(".live-auth-strip").evaluate("el => el.classList.contains('mixed')")
    assert page.get_by_role("button", name="Enable all", exact=True).is_enabled()
    page.get_by_role("button", name="Enable all", exact=True).click()
    settled(page)
    page.get_by_role("button", name="Revoke all", exact=True).click()
    settled(page)
    assert writes(page)[-1] == {"scope": "all", "enabled": False}
    assert page.locator(".live-auth-count").inner_text() == "0 of 4 authorized"
    assert page.get_by_role("button", name="Revoke all", exact=True).is_disabled()
    assert_clean(fixture)


def test_read_write_off_revokes_every_account_without_restoring_on_enable(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.get_by_role("button", name="Enable all", exact=True).click()
    settled(page)
    read_write = page.get_by_role("checkbox", name="Read/Write mode")
    read_write.uncheck()
    settled(page)
    assert page.locator(".live-auth-count").inner_text() == "0 of 4 authorized"
    assert page.get_by_role("button", name="Authorize account", exact=True).is_disabled()
    assert page.get_by_role("button", name="Enable all", exact=True).is_disabled()
    read_write.check()
    settled(page)
    assert page.locator(".live-auth-count").inner_text() == "0 of 4 authorized"
    assert writes(page, "/api/mcp/read-write") == [{"enabled": False}, {"enabled": True}]
    assert_clean(fixture)


@pytest.mark.parametrize("setup,state,count", [
    ("fixtureApi.sessions[0].auth_valid=false;", "Expired", "0 of 2 authorized"),
    ("fixtureApi.sessions[0].accounts=[]; fixtureApi.sessions[0].selected_account_id=null;", "No account", "0 of 2 authorized"),
    ("fixtureApi.sessions=[]; fixtureApi.active=null;", "No account", "0 of 0 authorized"),
])
def test_unavailable_selected_account_does_not_block_eligible_global_enable(authorization_browser, setup, state, count):
    fixture = authorization_browser(setup=setup)
    page = fixture.page
    assert page.locator(".live-auth-account .live-auth-state").inner_text() == state
    assert page.locator(".live-auth-count").inner_text() == count
    assert page.get_by_role("button", name="Authorize account", exact=True).is_disabled()
    if count == "0 of 0 authorized":
        assert page.get_by_role("button", name="Enable all", exact=True).is_disabled()
    else:
        page.get_by_role("button", name="Enable all", exact=True).click()
        settled(page)
        assert page.locator(".live-auth-count").inner_text() == "2 of 2 authorized"
        assert page.get_by_role("button", name="Authorize account", exact=True).is_disabled()
    assert_clean(fixture)


@pytest.mark.parametrize("scope", ["account", "all"])
def test_delayed_command_is_not_optimistic_or_reapplied_to_new_context(authorization_browser, scope):
    fixture = authorization_browser()
    page = fixture.page
    page.evaluate("fixtureApi.hold['POST /api/mcp/live-trading']=true")
    button = page.get_by_role("button", name="Authorize account" if scope == "account" else "Enable all", exact=True)
    button.click()
    page.wait_for_function("!!fixtureApi.held['POST /api/mcp/live-trading']")
    button.dispatch_event("click")
    assert len(writes(page)) == 1
    assert page.evaluate("!fixtureStore.mcp.live_trading && fixtureStore.meta.paper_mode && fixtureStore.mcpPending")
    assert page.get_by_role("button", name="Authorize account", exact=True).is_disabled()
    page.evaluate("fixtureActions.activateSession('tenant-b')")
    page.evaluate("fixtureApi.release('POST /api/mcp/live-trading')")
    settled(page)
    assert page.locator(".live-auth-label").inner_text() == "Company savings"
    assert page.evaluate("fixtureStore.selectedAccountId") == "account-b-1"
    assert page.evaluate("fixtureStore.mcp.live_trading") is (scope == "all")
    assert page.evaluate("fixtureStore.toasts.length") == 0
    assert not page.evaluate("fixtureStore.meta.paper_mode")
    assert_clean(fixture)


def test_account_switch_pending_disables_controls_before_response(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    key = "POST /api/accounts/account-a-2/select"
    page.evaluate("key => {fixtureApi.hold[key]=true; fixtureActions.selectAccount('account-a-2');}", key)
    page.wait_for_function("fixtureStore.mcpContextPending")
    assert page.get_by_role("button", name="Authorize account", exact=True).is_disabled()
    assert page.get_by_role("button", name="Enable all", exact=True).is_disabled()
    page.get_by_role("button", name="Authorize account", exact=True).dispatch_event("click")
    assert writes(page) == []
    page.evaluate("key => fixtureApi.release(key)", key)
    settled(page)
    assert page.evaluate("fixtureStore.selectedAccountId") == "account-a-2"
    assert page.locator(".live-auth-label").inner_text() == "Personal reserve"
    page.get_by_role("button", name="Authorize account", exact=True).click()
    settled(page)
    assert writes(page)[0]["account_id"] == "account-a-2"
    assert_clean(fixture)


def test_late_account_selection_cannot_retarget_new_session(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    key = "POST /api/accounts/account-a-2/select"
    page.evaluate("key => {fixtureApi.hold[key]=true; fixtureActions.selectAccount('account-a-2');}", key)
    page.wait_for_function("!!fixtureApi.held['POST /api/accounts/account-a-2/select']")
    page.evaluate("fixtureActions.activateSession('tenant-b')")
    page.evaluate("key => fixtureApi.release(key)", key)
    settled(page)
    assert page.evaluate("fixtureStore.selectedAccountId") == "account-b-1"
    assert page.locator(".live-auth-label").inner_text() == "Company savings"
    page.get_by_role("button", name="Authorize account", exact=True).click()
    settled(page)
    assert writes(page)[0]["tenant_session_id"] == "tenant-b"
    assert writes(page)[0]["account_id"] == "account-b-1"
    assert_clean(fixture)


def test_late_portfolio_cannot_change_visible_account_after_switch(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.evaluate("() => {fixtureApi.hold['GET /api/portfolio']=true; fixtureActions.hydratePortfolio();}")
    page.wait_for_function("!!fixtureApi.held['GET /api/portfolio']")
    page.evaluate("fixtureActions.selectAccount('account-a-2')")
    settled(page)
    page.evaluate("fixtureApi.release('GET /api/portfolio')")
    assert page.evaluate("fixtureStore.portfolio.account_id") == "account-a-2"
    page.get_by_role("button", name="Authorize account", exact=True).click()
    settled(page)
    assert writes(page)[0]["account_id"] == "account-a-2"
    assert_clean(fixture)


def test_web_logout_invalidates_outstanding_status_before_relogin(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.evaluate("() => {fixtureApi.hold['GET /api/mcp/status']=true; fixtureActions.hydrateMcp(false);}")
    page.wait_for_function("!!fixtureApi.held['GET /api/mcp/status']")
    page.evaluate("fixtureStore.auth.authenticated=false; fixtureApi.release('GET /api/mcp/status')")
    assert page.evaluate("fixtureStore.mcpPending && !fixtureStore.mcp.live_trading")
    page.evaluate("fixtureStore.auth.authenticated=true")
    settled(page)
    assert page.get_by_role("button", name="Authorize account", exact=True).is_enabled()
    assert_clean(fixture)


def test_delayed_status_same_ids_after_roundtrip_is_ignored(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.evaluate("() => {fixtureApi.hold['GET /api/mcp/status']=true; fixtureActions.hydrateMcp(false);}")
    page.wait_for_function("!!fixtureApi.held['GET /api/mcp/status']")
    page.evaluate("fixtureActions.selectAccount('account-a-2')")
    settled(page)
    page.evaluate("fixtureActions.selectAccount('account-a-1')")
    settled(page)
    page.get_by_role("button", name="Authorize account", exact=True).click()
    settled(page)
    page.evaluate("fixtureApi.release('GET /api/mcp/status')")
    page.wait_for_function("fixtureStore.mcp.live_trading && !fixtureStore.mcpPending")
    assert page.locator(".live-auth-count").inner_text() == "1 of 4 authorized"
    assert_clean(fixture)


def test_wrong_context_status_fails_closed_then_recovers(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.evaluate("fixtureApi.nextStatus={...fixtureApi.status(), selected_account_id:'account-b-1', live_trading:true}; fixtureActions.hydrateMcp(false)")
    page.get_by_role("alert").filter(has_text="unavailable").wait_for()
    assert page.get_by_role("button", name="Authorize account", exact=True).is_disabled()
    assert page.evaluate("!fixtureStore.mcp.live_trading && fixtureStore.mcpPending")
    page.evaluate("fixtureActions.hydrateMcp(false)")
    settled(page)
    assert page.get_by_role("button", name="Authorize account", exact=True).is_enabled()
    assert_clean(fixture)


def test_ws_session_expiry_rehydrates_eligible_counts_and_ignores_old_status(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.get_by_role("button", name="Enable all", exact=True).click()
    settled(page)
    page.evaluate("window.oldStatus=fixtureApi.status(); fixtureApi.sessions[0].auth_valid=false; fixtureApi.revision++; fixtureWs({type:'sessions',payload:fixtureApi.sessionPayload()})")
    settled(page)
    assert page.locator(".live-auth-count").inner_text() == "2 of 2 authorized"
    assert page.locator(".live-auth-account .live-auth-state").inner_text() == "Expired"
    page.evaluate("fixtureWs({type:'mcp_status',payload:window.oldStatus})")
    assert page.locator(".live-auth-count").inner_text() == "2 of 2 authorized"
    assert page.get_by_role("button", name="Revoke all", exact=True).is_enabled()
    assert_clean(fixture)


@pytest.mark.parametrize("login", ["addSession", "addSavedSessions"])
def test_mock_login_and_logout_rehydrate_and_preserve_selected_account(authorization_browser, login):
    fixture = authorization_browser(setup="fixtureApi.sessions[0].auth_valid=false;")
    page = fixture.page
    argument = [{"id": "fixture-profile"}] if login == "addSavedSessions" else {"mode": "fixture"}
    page.evaluate("([login,argument]) => fixtureActions[login](argument)", [login, argument])
    settled(page)
    assert page.evaluate("fixtureStore.selectedAccountId") == "account-a-1"
    assert page.locator(".live-auth-count").inner_text() == "0 of 4 authorized"
    page.get_by_role("button", name="Enable all", exact=True).click()
    settled(page)
    page.evaluate("fixtureActions.logoutSession('tenant-a')")
    settled(page)
    assert page.locator(".live-auth-label").inner_text() == "Company savings"
    assert page.locator(".live-auth-count").inner_text() == "2 of 2 authorized"
    page.evaluate("fixtureActions.logoutSession('tenant-b')")
    settled(page)
    assert page.locator(".live-auth-count").inner_text() == "0 of 0 authorized"
    assert page.get_by_role("button", name="Authorize account", exact=True).is_disabled()
    assert_clean(fixture)


def test_error_readback_stays_non_optimistic_and_preserves_command_error(authorization_browser):
    fixture = authorization_browser()
    page = fixture.page
    page.evaluate("fixtureApi.failure['POST /api/mcp/live-trading']={status:409,detail:'Session expired; sign in again.'}")
    page.get_by_role("button", name="Authorize account", exact=True).click()
    settled(page)
    assert page.get_by_role("alert").inner_text() == "Session expired; sign in again."
    assert page.locator(".live-auth-count").inner_text() == "0 of 4 authorized"
    assert page.evaluate("!fixtureStore.mcp.live_trading && fixtureStore.meta.paper_mode")
    assert_clean(fixture)


@pytest.mark.parametrize("viewport,name", [({"width": 1280, "height": 800}, "desktop"), ({"width": 390, "height": 844}, "mobile"), ({"width": 320, "height": 720}, "mobile-small")])
def test_compact_authorization_screenshots_fit_and_do_not_overlap(authorization_browser, viewport, name):
    fixture = authorization_browser(viewport=viewport, setup="fixtureApi.sessions[0].accounts[0].name='Personal savings and long-term investments'; fixtureApi.authorized=['tenant-b/account-b-1'];")
    page = fixture.page
    page.get_by_role("button", name="Authorize account", exact=True).click()
    settled(page)
    strip = page.locator(".live-auth-strip")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert strip.evaluate("el => el.scrollWidth <= el.clientWidth")
    boxes = strip.locator("button").evaluate_all("els => els.map(el => ({x:el.getBoundingClientRect().x,y:el.getBoundingClientRect().y,width:el.offsetWidth,height:el.offsetHeight}))")
    for index, box in enumerate(boxes):
        assert box["x"] >= 0 and box["x"] + box["width"] <= viewport["width"]
        for other in boxes[index + 1:]:
            assert box["x"] + box["width"] <= other["x"] or other["x"] + other["width"] <= box["x"] or box["y"] + box["height"] <= other["y"] or other["y"] + other["height"] <= box["y"]
    destination = Path(os.environ.get("AVANZA_AUTH_SCREENSHOT_DIR", str(fixture.tmp_path)))
    destination.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(destination / f"account-authorization-{name}.png"), full_page=True)
    assert_clean(fixture)
