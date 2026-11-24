"""Offline saved-profile login coverage; no 1Password or broker access."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from avanza_mcp.web.api import sessions as api_sessions
from avanza_mcp.web.app import create_web_app
from avanza_mcp.web.runtime import WebRuntime


def profile(item="Personal", vault="Private", *, id=None, label="Saved"):
    return {"id": id or f"{item}-{vault}", "label": label, "op_item": item, "op_vault": vault}


class OfflineAvanza:
    def __init__(self, credentials):
        self.identity = credentials["username"]

    def get_overview(self):
        return {"accounts": [
            {"id": f"{self.identity}-{index}", "name": "Synthetic", "accountType": "ISK",
             "totalValue": {"value": 100 - index, "unit": "SEK"}}
            for index in (1, 2)
        ]}

    def get_accounts_positions(self):
        return {"withOrderbook": [], "withoutOrderbook": []}

    def get_all_stop_losses(self):
        return []

    def get_orders(self):
        return []


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr("avanza_mcp.config.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("avanza_mcp.config.PAPER_SESSION_FILE", tmp_path / "paper.json")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")
    monkeypatch.setattr(api_sessions, "_LOGIN_LOCK", threading.Lock())
    calls = []

    def credentials(item, vault=None):
        calls.append((item, vault))
        if item == "Failed":
            raise RuntimeError("private-password private-totp should never be returned")
        return {"username": f"{item}|{vault or ''}", "password": "offline", "totpToken": "offline"}

    monkeypatch.setattr(api_sessions.avanza_auth, "onepassword_credentials", credentials)
    monkeypatch.setattr("avanza_mcp.core.login.Avanza", OfflineAvanza)
    runtime = WebRuntime()
    monkeypatch.setattr(runtime, "start_background_loops", lambda: None)
    events = []
    monkeypatch.setattr(runtime.event_bus, "publish", lambda channel, payload=None: events.append((channel, payload)))
    with TestClient(create_web_app(runtime), base_url="http://127.0.0.1:8787") as client:
        login = client.post("/api/auth/login", json={"token": runtime.auth.login_token})
        client.headers["X-Avanza-Web-Token"] = login.json()["csrf_token"]
        yield client, runtime.kernel, calls, events


def batch(client, *profiles):
    response = client.post("/api/sessions/batch", json={"profiles": list(profiles)})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("body", [
    None, [], {}, {"profiles": []}, {"profiles": [profile()] * 33},
    {"profiles": [profile(), profile(id="different")]},
    {"profiles": [profile(), profile("Work", id=profile()["id"])]},
    {"profiles": [profile(id=" ")]}, {"profiles": [{**profile(), "op_item": ""}]},
    {"profiles": [{**profile(), "id": 1}]},
    {"profiles": [{**profile(), "label": "x" * 513}]},
    {"profiles": [{**profile(), "password": "forbidden"}]},
    {"profiles": [profile()], "refresh_session_id": "some-session"},
    {"profiles": [profile()], "mode": "credentials"},
])
def test_invalid_batches_do_not_start_login(offline, body):
    client, kernel, calls, _ = offline
    response = client.post("/api/sessions/batch", json=body)
    assert response.status_code == 400
    assert calls == []
    assert kernel.tenant_sessions == {}


def test_batch_requires_cookie_csrf_and_local_origin(offline):
    client, _, calls, _ = offline
    headers = dict(client.headers)
    client.headers.pop("X-Avanza-Web-Token")
    assert client.post("/api/sessions/batch", json={"profiles": [profile()]}).status_code == 403
    client.headers.update(headers)
    assert client.post("/api/sessions/batch", json={"profiles": [profile()]}, headers={"Origin": "https://example.org"}).status_code == 403
    client.cookies.clear()
    assert client.post("/api/sessions/batch", json={"profiles": [profile()]}).status_code == 401
    assert calls == []


def test_partial_batch_is_sequential_and_preserves_visible_selection(offline, monkeypatch):
    client, kernel, calls, events = offline
    prior = client.post("/api/sessions", json={"username": "prior", "password": "offline"}).json()["session_id"]
    kernel.select_account("prior-2")
    events.clear()
    activations = []
    original = kernel.load_active_state_from_tenant

    def load(context):
        activations.append(context.session_id)
        original(context)

    monkeypatch.setattr(kernel, "load_active_state_from_tenant", load)
    result = batch(client, profile(), profile("Failed"), profile("Company"))
    assert result["ok"] is False
    assert (result["completed"], result["failed"]) == (2, 1)
    assert [row["status"] for row in result["results"]] == ["authenticated", "failed", "authenticated"]
    assert calls == [("Personal", "Private"), ("Failed", "Private"), ("Company", "Private")]
    assert result["active_session_id"] == prior
    assert kernel.selected_account_id == "prior-2"
    assert activations == []
    session_frames = [payload for channel, payload in events if channel == "sessions"]
    assert session_frames
    assert all(payload["active_session_id"] == prior for payload in session_frames)
    assert all(next(row for row in payload["sessions"] if row["session_id"] == prior)["selected_account_id"] == "prior-2" for payload in session_frames)
    assert len(kernel.tenant_sessions) == 3
    assert "private-password" not in str(result)
    assert "private-totp" not in str(events)
    progress = [payload for channel, payload in events if channel == "login_progress" and payload and "profile_id" in payload]
    assert {payload["profile_id"] for payload in progress} == {profile(item)["id"] for item in ("Personal", "Failed", "Company")}
    assert {payload["position"] for payload in progress} == {1, 2, 3}
    assert all(payload["total"] == 3 for payload in progress)
    assert events[-1] == ("login_progress", None)
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


def test_first_success_is_selected_once_without_prior_selection(offline, monkeypatch):
    client, kernel, _, events = offline
    activations = []
    original = kernel.load_active_state_from_tenant
    monkeypatch.setattr(kernel, "load_active_state_from_tenant", lambda context: (activations.append(context.session_id), original(context)))
    result = batch(client, profile("Failed"), profile(), profile("Company"))
    assert result["active_session_id"] == result["results"][1]["session_id"]
    assert activations == [result["active_session_id"]]
    assert all(payload["active_session_id"] in {None, result["active_session_id"]}
               for channel, payload in events if channel == "sessions")


def test_eleven_saved_profiles_are_supported_in_one_finite_batch(offline):
    client, kernel, calls, _ = offline
    result = batch(client, *(profile(f"Item-{index}") for index in range(11)))
    assert result["ok"] is True
    assert result["completed"] == len(kernel.tenant_sessions) == len(calls) == 11


@pytest.mark.parametrize(("message", "category"), [
    ("1Password CLI 'op' is not installed or is not on PATH.", "onepassword_unavailable"),
    ("1Password CLI timed out waiting for authorization.", "onepassword_timeout"),
    ("Could not find a username field in the 1Password item.", "onepassword_missing_username"),
    ("Could not find a password field in the 1Password item.", "onepassword_missing_password"),
    ("Could not get a TOTP code from the 1Password item.", "onepassword_missing_totp"),
    ("1Password CLI failed: multiple items matched private-password", "onepassword_ambiguous_item"),
    ("1Password CLI failed: item not found private-password", "onepassword_item_not_found"),
    ("1Password CLI failed: authorization denied private-password", "onepassword_authorization"),
    ("1Password CLI returned invalid JSON.", "onepassword_invalid_item"),
])
def test_onepassword_errors_are_useful_without_echoing_secrets(offline, monkeypatch, message, category):
    client, kernel, _, events = offline

    def failed(*args):
        raise RuntimeError(message)

    monkeypatch.setattr(api_sessions.avanza_auth, "onepassword_credentials", failed)
    result = batch(client, profile())
    assert result["results"][0]["error"] == category
    assert result["results"][0]["detail"]
    assert "private-password" not in str(result)
    assert "private-password" not in str(events)
    assert kernel.tenant_sessions == {}


def test_exact_references_not_display_labels_determine_identity(offline):
    client, kernel, calls, _ = offline
    result = batch(client, profile(label="Same"), profile(vault="Company", label="Same"))
    assert calls == [("Personal", "Private"), ("Personal", "Company")]
    assert len({row["session_id"] for row in result["results"]}) == 2
    assert len(kernel.tenant_sessions) == 2
    assert len({session.avanza.identity for session in kernel.tenant_sessions.values()}) == 2


def test_second_batch_skips_authenticated_exact_profiles(offline):
    client, kernel, calls, _ = offline
    profiles = (profile(), profile("Company"))
    first = batch(client, *profiles)
    second = batch(client, *profiles)
    assert [row["status"] for row in second["results"]] == ["skipped", "skipped"]
    assert [row["session_id"] for row in first["results"]] == [row["session_id"] for row in second["results"]]
    assert len(calls) == len(kernel.tenant_sessions) == 2
    assert "password" not in str(kernel._web_saved_login_sessions).lower()
    assert "totp" not in str(kernel._web_saved_login_sessions).lower()


@pytest.mark.parametrize("active_expired", [False, True])
def test_only_exact_expired_session_is_refreshed_in_place(offline, active_expired):
    client, kernel, calls, _ = offline
    profiles = (profile(), profile("Company"))
    first = batch(client, *profiles)
    expired, valid = [row["session_id"] for row in first["results"]]
    old_client = kernel.tenant_sessions[expired].avanza
    kernel.mcp_write_enabled = True
    expired_accounts = {str(account["id"]) for account in kernel.tenant_sessions[expired].accounts}
    for account_id in expired_accounts:
        kernel.set_account_live_authorization(True, account_id=account_id, tenant_session_id=expired)
    kernel.tenant_sessions[expired].auth_valid = False
    kernel.live_refresh_auth_blocked_sessions.add(expired)
    target = expired if active_expired else valid
    kernel.activate_tenant_session(target)
    selected = f"{kernel.tenant_sessions[target].avanza.identity}-2"
    kernel.select_account(selected)
    result = batch(client, *profiles)
    assert [row["status"] for row in result["results"]] == ["refreshed", "skipped"]
    assert result["results"][0]["session_id"] == expired
    assert kernel.tenant_sessions[expired].avanza is not old_client
    assert kernel.active_session_id == target
    assert kernel.selected_account_id == selected
    assert len(calls) == 3
    assert not any(key[0] == expired for key in kernel.live_trading_authorized_accounts)
    assert expired not in kernel.live_refresh_auth_blocked_sessions
    assert kernel.paper_mode_enabled is True


def test_individual_login_is_identifiable_to_batch(offline):
    client, kernel, calls, _ = offline
    response = client.post("/api/sessions", json={**profile(), "mode": "1password"})
    assert response.status_code == 200
    first_id = response.json()["session_id"]
    result = batch(client, profile())
    assert result["results"] == [{"profile_id": profile()["id"], "label": "Saved", "status": "skipped", "session_id": first_id}]
    assert len(calls) == len(kernel.tenant_sessions) == 1


def test_reauth_wrong_profile_and_unknown_session_fail_without_credentials(offline):
    client, kernel, calls, _ = offline
    first_id = batch(client, profile())["results"][0]["session_id"]
    for token, saved in [(first_id, profile("Company")), ("missing", profile())]:
        response = client.post("/api/sessions", json={**saved, "mode": "1password", "refresh_session_id": token})
        assert response.status_code == 409
    assert len(calls) == len(kernel.tenant_sessions) == 1


def test_changed_profile_account_identity_cannot_overwrite_session(offline, monkeypatch):
    client, kernel, _, _ = offline
    first_id = batch(client, profile())["results"][0]["session_id"]
    original = kernel.tenant_sessions[first_id].avanza
    kernel.tenant_sessions[first_id].auth_valid = False
    monkeypatch.setattr(api_sessions.avanza_auth, "onepassword_credentials", lambda *args: {"username": "different", "password": "offline"})
    result = batch(client, profile())
    assert result["results"][0]["error"] == "login_conflict"
    assert kernel.tenant_sessions[first_id].avanza is original
    assert kernel.tenant_sessions[first_id].auth_valid is False


def test_logout_removes_stale_binding_instead_of_skipping_new_login(offline):
    client, kernel, calls, _ = offline
    session_id = batch(client, profile())["results"][0]["session_id"]
    assert client.delete(f"/api/sessions/{session_id}").status_code == 200
    result = batch(client, profile())
    assert result["results"][0]["status"] == "authenticated"
    assert len(calls) == len(kernel.tenant_sessions) + 1 == 2


def test_simultaneous_login_is_rejected_without_biometric_race(offline, monkeypatch):
    client, kernel, calls, _ = offline
    entered, release = threading.Event(), threading.Event()
    original = api_sessions.avanza_auth.onepassword_credentials

    def blocked(*args):
        entered.set()
        assert release.wait(3)
        return original(*args)

    monkeypatch.setattr(api_sessions.avanza_auth, "onepassword_credentials", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(batch, client, profile())
        try:
            assert entered.wait(2)
            response = client.post("/api/sessions", json={**profile("Other"), "mode": "1password"})
            assert response.status_code == 409
            result = batch(client, profile("Other"), profile("Third"))
            assert [row["status"] for row in result["results"]] == ["failed", "not_attempted"]
            assert calls == []
        finally:
            release.set()
        assert pending.result(timeout=3)["ok"] is True
    assert len(kernel.tenant_sessions) == len(calls) == 1


def test_timeout_returns_results_and_never_applies_late_login(offline, monkeypatch):
    client, kernel, _, _ = offline
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = api_sessions.perform_login_headless
    lock = api_sessions._LOGIN_LOCK

    def late(*args, **kwargs):
        result = original(*args, **kwargs)
        entered.set()
        try:
            assert release.wait(3)
            return result
        finally:
            finished.set()

    monkeypatch.setattr(api_sessions, "perform_login_headless", late)
    monkeypatch.setattr(api_sessions, "LOGIN_TIMEOUT_SECONDS", 0.05)
    try:
        result = batch(client, profile(), profile("Other"))
        assert entered.is_set()
        assert result["failed"] == 2
        assert [row["status"] for row in result["results"]] == ["failed", "not_attempted"]
        assert result["results"][0]["error"] == "login_timeout"
        assert lock.locked()
        assert client.post("/api/sessions", json={**profile(), "mode": "1password"}).status_code == 409
        assert kernel.tenant_sessions == {}
    finally:
        release.set()
        assert finished.wait(2)
        deadline = time.monotonic() + 2
        while lock.locked() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not lock.locked()
    assert kernel.tenant_sessions == {}
    assert kernel.active_session_id is None
