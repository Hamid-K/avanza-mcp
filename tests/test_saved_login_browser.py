"""Offline modal/browser checks. Every request is fulfilled from fixtures."""

import base64
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.browser
STATIC_DIR = Path(__file__).resolve().parents[1] / "avanza_mcp" / "web" / "static"


PROFILE_KEY = "avanza.web.onePasswordProfiles.v1"
PROFILES = [
    {"id": "personal-profile", "label": "Personal", "op_item": "Avanza", "op_vault": "Private"},
    {"id": "company-profile", "label": "Company", "op_item": "Avanza", "op_vault": "Company"},
]
HTML = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/styles/tokens.css">
<link rel="stylesheet" href="/static/styles/base.css">
<link rel="stylesheet" href="/static/styles/components.css">
<script type="importmap">{"imports":{"vue":"/static/vendor/vue.esm-browser.prod.js"}}</script></head>
<body><div id="app"></div><script type="module">
import {createApp, ref} from 'vue';
import SessionLoginModal from '/static/components/SessionLoginModal.js';
import {store} from '/static/store.js';
store.sessions = [{session_id:'personal-session',label:'Personal',auth_valid:false,accounts:[]}];
store.activeSessionId = 'personal-session';
window.fixtureStore = store;
createApp({components:{SessionLoginModal}, setup(){
  const open=ref(true); const reauth=window.fixtureReauth || '';
  window.fixtureOpen=open;
  return {open,reauth};
},template:`<SessionLoginModal :open="open" :reauth-session-id="reauth" @close="open=false" />`}).mount('#app');
</script></body></html>"""
SCRIPT_HASHES = " ".join(
    "'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'"
    for script in re.findall(r'<script(?: type="[^"]+")?>(.*?)</script>', HTML, re.S)
)
CSP = f"default-src 'none'; script-src 'self' 'unsafe-eval' {SCRIPT_HASHES}; style-src 'self'; connect-src 'self'"


@pytest.fixture
def modal_browser(chromium, tmp_path):
    contexts = []

    def open_modal(*, reauth="", profiles=PROFILES, viewport=None, stall=False, all_failed=False):
        context = chromium.new_context(viewport=viewport or {"width": 1280, "height": 900}, service_workers="block")
        contexts.append(context)
        context.add_init_script(f"localStorage.setItem({json.dumps(PROFILE_KEY)}, {json.dumps(json.dumps(profiles))}); window.fixtureReauth={json.dumps(reauth)};")
        if stall:
            context.add_init_script("const realTimeout=window.setTimeout; window.setTimeout=(fn,ms,...args)=>realTimeout(fn,ms>=30000?50:ms,...args);")
        writes, unexpected, errors = [], [], []
        sessions = [{"session_id": "personal-session", "label": "Personal", "auth_valid": True,
                     "selected_account_id": "personal-account", "accounts": []}]
        active = "personal-session"

        def route_request(route):
            nonlocal active
            request = route.request
            url = urlsplit(request.url)
            path = url.path
            if url.hostname != "saved-login.invalid":
                unexpected.append(request.url)
                route.abort()
                return
            if path == "/":
                route.fulfill(content_type="text/html", body=HTML, headers={"Content-Security-Policy": CSP})
                return
            if path.startswith("/static/"):
                file = (STATIC_DIR / path.removeprefix("/static/")).resolve()
                assert file.is_relative_to(STATIC_DIR.resolve()) and file.is_file()
                route.fulfill(content_type="text/javascript" if file.suffix == ".js" else "text/css", body=file.read_bytes())
                return
            if request.method == "POST":
                body = request.post_data_json
                writes.append((path, body))
                if path == "/api/sessions/batch":
                    if stall:
                        return
                    payload = {"ok": False, "completed": 1, "failed": 1,
                               "results": [
                                   {"profile_id": PROFILES[0]["id"], "label": "Personal", "status": "authenticated", "session_id": active},
                                   {"profile_id": PROFILES[1]["id"], "label": "Company", "status": "failed", "detail": "1Password authorization declined"},
                               ], "sessions": sessions, "active_session_id": active}
                    if all_failed:
                        payload.update(completed=0, failed=len(profiles), results=[
                            {"profile_id": row["id"], "label": row["label"], "status": "failed", "detail": "1Password item/vault was not found. Check the saved item reference and vault."}
                            for row in profiles
                        ])
                elif path == "/api/sessions":
                    active = body.get("refresh_session_id") or "company-session"
                    sessions.append({"session_id": active, "label": "Synthetic", "auth_valid": True, "accounts": []})
                    payload = {"ok": True, "session_id": active, "sessions": sessions, "active_session_id": active}
                else:
                    unexpected.append(path)
                    route.abort()
                    return
            elif path == "/api/meta":
                payload = {"paper_mode": True, "has_session": True}
            elif path == "/api/sessions":
                payload = {"sessions": sessions, "active_session_id": active}
            elif path == "/api/mcp/status":
                payload = {"running": False, "live_trading": False}
            elif path == "/api/mcp/log":
                payload = {"entries": []}
            elif path == "/api/portfolio":
                payload = {"account_id": "personal-account", "tenant_session_id": active, "rows": []}
            elif path == "/api/orders/open":
                payload = {"items": []}
            elif path == "/api/stoplosses":
                payload = {"items": [], "paper_items": []}
            else:
                unexpected.append(path)
                route.abort()
                return
            route.fulfill(json=payload)

        context.route("**/*", route_request)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://saved-login.invalid/")
        page.get_by_role("dialog").wait_for()
        return SimpleNamespace(page=page, writes=writes, unexpected=unexpected, errors=errors, tmp_path=tmp_path)

    yield open_modal
    for context in contexts:
        context.close()


@pytest.mark.parametrize("viewport", [{"width": 1280, "height": 900}, {"width": 390, "height": 844}])
def test_all_saved_default_is_one_click_and_partial_results_stay_visible(modal_browser, viewport):
    fixture = modal_browser(viewport=viewport)
    page = fixture.page
    assert page.get_by_role("combobox").locator("option:checked").inner_text() == "All Saved"
    assert fixture.writes == []  # Remembered web access never logs broker profiles in automatically.
    assert page.get_by_role("button", name="Forget", exact=True).is_disabled()
    page.get_by_role("button", name="Sign in saved", exact=True).click()
    page.get_by_role("list", name="Saved sign-in results").wait_for()
    assert fixture.writes == [("/api/sessions/batch", {"profiles": PROFILES})]
    assert page.get_by_role("list").inner_text() == "Personal: authenticated\nCompany: failed - 1Password authorization declined"
    assert page.get_by_role("button", name="Done", exact=True).is_enabled()
    assert page.evaluate("window.fixtureStore.activeSessionId") == "personal-session"
    box = page.get_by_role("dialog").bounding_box()
    assert box["x"] >= 0 and box["y"] >= 0
    assert box["x"] + box["width"] <= viewport["width"]
    assert box["y"] + box["height"] <= viewport["height"]
    page.screenshot(path=str(fixture.tmp_path / f"saved-login-{viewport['width']}.png"))
    assert not fixture.errors and not fixture.unexpected


def test_individual_profile_is_exact_and_storage_remains_metadata_only(modal_browser):
    fixture = modal_browser()
    page = fixture.page
    page.get_by_role("combobox").select_option("company-profile")
    page.get_by_role("button", name="Sign in saved", exact=True).click()
    page.get_by_role("dialog").wait_for(state="hidden")
    assert fixture.writes == [("/api/sessions", {"mode": "1password", "label": "Company", "op_item": "Avanza", "op_vault": "Company"})]
    saved = page.evaluate(f"JSON.parse(localStorage.getItem({json.dumps(PROFILE_KEY)}))")
    assert saved == PROFILES
    assert all(set(row) == {"id", "label", "op_item", "op_vault"} for row in saved)
    assert not fixture.errors and not fixture.unexpected


def test_explicit_reauth_never_offers_or_submits_all_saved(modal_browser):
    fixture = modal_browser(reauth="personal-session")
    page = fixture.page
    assert page.get_by_role("combobox").locator("option:checked").inner_text() == "New profile..."
    assert page.get_by_role("combobox").locator("option", has_text="All Saved").count() == 0
    page.get_by_role("combobox").select_option("personal-profile")
    page.get_by_role("button", name="Sign in saved", exact=True).click()
    page.get_by_role("dialog").wait_for(state="hidden")
    assert fixture.writes == [("/api/sessions", {"mode": "1password", "label": "Personal", "refresh_session_id": "personal-session", "op_item": "Avanza", "op_vault": "Private"})]
    assert not fixture.errors and not fixture.unexpected


def test_forget_is_separate_from_login_and_targets_only_selected_profile(modal_browser):
    fixture = modal_browser()
    page = fixture.page
    page.get_by_role("combobox").select_option("company-profile")
    page.get_by_role("button", name="Forget", exact=True).click()
    assert page.evaluate(f"JSON.parse(localStorage.getItem({json.dumps(PROFILE_KEY)}))") == PROFILES[:1]
    assert page.get_by_role("combobox").locator("option:checked").inner_text() == "All Saved"
    assert fixture.writes == []
    assert not fixture.errors and not fixture.unexpected


def test_credentials_mode_is_not_hijacked_by_saved_profiles(modal_browser):
    fixture = modal_browser()
    page = fixture.page
    page.get_by_role("button", name="Credentials", exact=True).click()
    fields = page.locator("form input")
    fields.nth(0).fill("synthetic-user")
    fields.nth(1).fill("synthetic-password")
    fields.nth(2).fill("123456")
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.get_by_role("dialog").wait_for(state="hidden")
    assert fixture.writes == [("/api/sessions", {"mode": "credentials", "label": "", "username": "synthetic-user", "password": "synthetic-password", "totp": "123456"})]
    assert page.evaluate(f"JSON.parse(localStorage.getItem({json.dumps(PROFILE_KEY)}))") == PROFILES
    assert not fixture.errors and not fixture.unexpected


def test_stalled_request_is_bounded_and_releases_modal_spinner(modal_browser):
    fixture = modal_browser(stall=True)
    page = fixture.page
    page.get_by_role("button", name="Sign in saved", exact=True).click()
    page.get_by_role("alert").filter(has_text="timed out").wait_for()
    assert page.get_by_role("button", name="Cancel", exact=True).is_enabled()
    assert page.get_by_role("button", name="Sign in saved", exact=True).is_enabled()
    assert page.locator(".spinner").count() == 0
    assert len(fixture.writes) == 1
    assert not fixture.errors and not fixture.unexpected


def test_oversized_saved_list_fails_before_request(modal_browser):
    profiles = [{**PROFILES[0], "id": f"profile-{index}", "op_item": f"item-{index}"} for index in range(33)]
    fixture = modal_browser(profiles=profiles)
    page = fixture.page
    page.get_by_role("button", name="Sign in saved", exact=True).click()
    page.get_by_role("alert").filter(has_text="at most 32 profiles").wait_for()
    assert page.get_by_role("button", name="Cancel", exact=True).is_enabled()
    assert fixture.writes == []
    assert not fixture.errors and not fixture.unexpected


def test_many_long_profile_results_remain_scrollable_on_mobile(modal_browser):
    profiles = [{**PROFILES[0], "id": f"profile-{index}", "op_item": f"item-{index}", "label": "SyntheticLongLabel" * 8} for index in range(32)]
    fixture = modal_browser(profiles=profiles, viewport={"width": 320, "height": 640}, all_failed=True)
    page = fixture.page
    page.get_by_role("button", name="Sign in saved", exact=True).click()
    page.get_by_role("list", name="Saved sign-in results").wait_for()
    assert page.get_by_role("list").locator("li").count() == 32
    box = page.get_by_role("dialog").bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 640
    assert box["x"] >= 0 and box["x"] + box["width"] <= 320
    assert page.get_by_role("dialog").evaluate("el => el.scrollHeight > el.clientHeight && el.scrollWidth <= el.clientWidth")
    page.get_by_role("button", name="Done", exact=True).click()
    page.get_by_role("dialog").wait_for(state="hidden")
    assert len(fixture.writes) == 1
    assert not fixture.errors and not fixture.unexpected
