"""Synthetic Web account grants; no broker, MCP bridge, or credential access."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from avanza_mcp import config
from avanza_mcp.core.login import LoginResult
from avanza_mcp.web.api import mcp as api_mcp, sessions as api_sessions
from avanza_mcp.web.app import create_web_app
from avanza_mcp.web.runtime import WebRuntime
from avanza_mcp.web.serializers import mcp_status_web_payload


class InertBroker:
    def __getattr__(self, name):
        raise AssertionError(f"Unexpected broker access: {name}")


def login_result(*ids):
    return LoginResult(
        avanza=InertBroker(),
        overview={"accounts": [
            {"id": account_id, "name": f"Synthetic {account_id}", "accountType": "ISK",
             "totalValue": {"value": 100 - index, "unit": "SEK"}}
            for index, account_id in enumerate(ids)
        ]},
        portfolio={"withOrderbook": [], "withoutOrderbook": []},
        stoplosses=[], orders=[],
    )


def add_session(kernel, label, *ids, activate=False):
    return api_sessions._apply_login_result(
        kernel, login_result(*ids), refresh_session_id=None, label=label,
        activate=activate,
    )


@pytest.fixture
def offline(monkeypatch, tmp_path):
    for name in (
        "PAPER_SESSION_FILE", "WEB_SESSION_FILE", "MCP_SESSION_FILE",
        "STOPLOSS_STRATEGY_REGISTRY_FILE", "POSITION_STRATEGY_REGISTRY_FILE",
    ):
        monkeypatch.setattr(config, name, tmp_path / f"{name.lower()}.json")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")
    monkeypatch.setenv("AVANZA_MCP_SESSION_BACKEND", "file")

    def forbidden(*args, **kwargs):
        raise AssertionError("Real broker, MCP, network, and credential calls are forbidden.")

    monkeypatch.setattr("requests.sessions.Session.request", forbidden)
    monkeypatch.setattr("avanza_mcp.core.login.Avanza", forbidden)
    monkeypatch.setattr(api_sessions.avanza_auth, "onepassword_credentials", forbidden)
    monkeypatch.setattr(api_sessions, "perform_login_headless", forbidden)
    runtime = WebRuntime(port=8787)
    monkeypatch.setattr(runtime, "start_background_loops", lambda: None)
    kernel = runtime.kernel
    monkeypatch.setattr(kernel, "start_mcp_bridge", forbidden)
    monkeypatch.setattr(kernel, "stop_mcp_bridge", lambda **kwargs: None)
    monkeypatch.setattr(kernel, "execute_mcp_tool", forbidden)
    monkeypatch.setattr(kernel, "refresh_selected_account_live", lambda: None)
    monkeypatch.setattr(kernel, "update_mcp_session_file", lambda: None)
    first = add_session(kernel, "Tenant One", "shared", "one-extra", activate=True)
    second = add_session(kernel, "Tenant Two", "shared", "two-extra")
    kernel.mcp_write_enabled = True
    with TestClient(create_web_app(runtime), base_url="http://127.0.0.1:8787") as client:
        response = client.post("/api/auth/login", json={"token": runtime.auth.login_token})
        client.headers["X-Avanza-Web-Token"] = response.json()["csrf_token"]
        yield client, kernel, first, second


def account_request(kernel, enabled=True, **overrides):
    return {
        "enabled": enabled, "acknowledge": enabled,
        "tenant_session_id": kernel.active_session_id,
        "account_id": kernel.selected_account_id, **overrides,
    }


def grant(client, body):
    return client.post("/api/mcp/live-trading", json=body)


@pytest.mark.parametrize("body", [
    {}, {"enabled": "false", "acknowledge": True},
    {"enabled": False, "acknowledge": 1},
    {"enabled": False, "acknowledge": "true"},
])
def test_paper_mode_requires_real_booleans(offline, body):
    client, kernel, _, _ = offline
    response = client.post("/api/paper/mode", json=body)
    assert response.status_code == 400
    assert kernel.paper_mode_enabled
    assert not kernel.live_trading_authorized_accounts


def test_paper_mode_serializes_with_authorization_transactions(offline):
    client, kernel, _, _ = offline
    original_lock = kernel.state_lock
    attempted = threading.Event()

    class ObservedLock:
        def __enter__(self):
            attempted.set()
            return original_lock.__enter__()

        def __exit__(self, *args):
            return original_lock.__exit__(*args)

    kernel.state_lock = ObservedLock()
    with ThreadPoolExecutor(max_workers=1) as executor:
        with original_lock:
            future = executor.submit(client.post, "/api/paper/mode", json={"enabled": False, "acknowledge": True})
            assert attempted.wait(3), "Paper mode did not acquire the shared state lock."
            assert not future.done()
            assert kernel.paper_mode_enabled
        response = future.result(timeout=3)
    assert response.status_code == 200
    assert not kernel.paper_mode_enabled


def test_notification_failure_rolls_back_new_grants_and_advances_revision(offline, monkeypatch):
    client, kernel, _, _ = offline
    before = kernel.live_authorization_revision

    def fail_notification(*args, **kwargs):
        raise RuntimeError("Synthetic notification failure")

    monkeypatch.setattr(kernel, "on_state_changed", fail_notification)
    response = grant(client, account_request(kernel))
    assert response.status_code == 502
    assert kernel.paper_mode_enabled
    assert not kernel.live_trading_authorized_accounts
    assert kernel.live_authorization_revision > before
    assert client.get("/api/mcp/status").json()["live_trading"] is False


def test_account_grant_is_tenant_and_account_specific(offline):
    client, kernel, first, second = offline
    response = grant(client, account_request(kernel))
    assert response.status_code == 200, response.text
    status = response.json()
    assert status["authorization_scope"] == "ACCOUNT"
    assert status["active_session_id"] == first
    assert status["selected_account_id"] == "shared"
    assert status["selected_account_name"] == "Synthetic shared"
    assert status["live_trading"] is True
    assert status["paper_mode"] is False
    assert status["authorization_state"] == "PARTIAL"
    assert status["eligible_account_count"] == 4
    assert status["authorized_account_count"] == 1
    assert status["authorization_revision"] > 0
    assert kernel.live_trading_authorized_accounts == {(first, "shared")}
    assert client.post("/api/accounts/one-extra/select").status_code == 200
    assert client.get("/api/mcp/status").json()["live_trading"] is False
    assert client.post(f"/api/sessions/{second}/activate").status_code == 200
    assert client.get("/api/mcp/status").json()["live_trading"] is False
    assert kernel.live_mutations_allowed() is False
    assert not hasattr(kernel, "live_trading_authorized_session_ids")


def test_account_revoke_preserves_other_grants(offline):
    client, kernel, first, second = offline
    assert grant(client, {"enabled": True, "acknowledge": True, "scope": "all"}).status_code == 200
    response = grant(client, account_request(kernel, False))
    assert response.status_code == 200
    assert response.json()["live_trading"] is False
    assert response.json()["authorized_account_count"] == 3
    assert (first, "shared") not in kernel.live_trading_authorized_accounts
    assert (second, "shared") in kernel.live_trading_authorized_accounts


@pytest.mark.parametrize("unhealthy", ["expired", "blocked", "missing_client"])
def test_all_grants_only_current_eligible_accounts(offline, unhealthy):
    client, kernel, first, second = offline
    context = kernel.tenant_sessions[second]
    if unhealthy == "expired":
        context.auth_valid = False
    elif unhealthy == "blocked":
        kernel.live_refresh_auth_blocked_sessions.add(second)
    else:
        context.avanza = None
    response = grant(client, {"enabled": True, "acknowledge": True, "scope": "all"})
    assert response.status_code == 200, response.text
    status = response.json()
    assert status["authorization_state"] == "ALL"
    assert status["all_accounts_authorized"] is True
    assert status["eligible_account_count"] == status["authorized_account_count"] == 2
    assert kernel.live_trading_authorized_accounts == {(first, "shared"), (first, "one-extra")}
    context.auth_valid = True
    context.avanza = InertBroker()
    kernel.live_refresh_auth_blocked_sessions.discard(second)
    assert client.get("/api/mcp/status").json()["authorization_state"] == "PARTIAL"
    assert (second, "shared") not in kernel.live_trading_authorized_accounts


def test_all_never_grants_future_login_or_account(offline):
    client, kernel, first, _ = offline
    assert grant(client, {"enabled": True, "acknowledge": True, "scope": "all"}).status_code == 200
    before = set(kernel.live_trading_authorized_accounts)
    third = add_session(kernel, "Future Tenant", "future", activate=True)
    assert (third, "future") not in kernel.live_trading_authorized_accounts
    assert kernel.live_trading_authorized_accounts == before
    assert client.get("/api/mcp/status").json()["live_trading"] is False
    with kernel.state_lock:
        kernel.update_tenant_session_accounts(
            first, kernel.tenant_sessions[first].accounts + [{"id": "future-account", "name": "Future"}],
        )
    status = client.get("/api/mcp/status").json()
    assert status["eligible_account_count"] == 6
    assert status["authorized_account_count"] == 4
    assert status["all_accounts_authorized"] is False


def test_revoke_all_clears_even_ineligible_and_stale_grants(offline):
    client, kernel, _, second = offline
    assert grant(client, {"enabled": True, "acknowledge": True, "scope": "all"}).status_code == 200
    kernel.tenant_sessions[second].auth_valid = False
    kernel.live_trading_authorized_accounts.add(("removed-tenant", "removed-account"))
    response = grant(client, {"enabled": False, "scope": "all"})
    assert response.status_code == 200
    assert kernel.live_trading_authorized_accounts == set()
    assert response.json()["authorization_state"] == "NONE"


@pytest.mark.parametrize("scope", ["account", "all"])
def test_revoke_failure_never_restores_revoked_grants(offline, monkeypatch, scope):
    client, kernel, first, _ = offline
    assert grant(client, {"enabled": True, "acknowledge": True, "scope": "all"}).status_code == 200

    def persist_failed():
        raise RuntimeError("Synthetic persistence failure")

    monkeypatch.setattr(kernel, "update_mcp_session_file", persist_failed)
    response = grant(client, account_request(kernel, False, scope=scope))
    assert response.status_code == 502
    assert (first, "shared") not in kernel.live_trading_authorized_accounts
    if scope == "all":
        assert not kernel.live_trading_authorized_accounts
    else:
        assert len(kernel.live_trading_authorized_accounts) == 3


@pytest.mark.parametrize("field", ["enabled", "acknowledge"])
@pytest.mark.parametrize("value", [None, "false", "true", 0, 1, [], {}])
def test_invalid_boolean_never_changes_modes_or_grants(offline, field, value):
    client, kernel, _, _ = offline
    response = grant(client, account_request(kernel, **{field: value}))
    assert response.status_code == 400
    assert kernel.paper_mode_enabled is True
    assert kernel.live_trading_authorized_accounts == set()


@pytest.mark.parametrize("body", [None, [], "live", {}, {"enabled": True, "scope": None},
                                 {"enabled": True, "scope": "ACCOUNT"}, {"enabled": True, "scope": []}])
def test_invalid_request_shape_or_scope(offline, body):
    client, kernel, _, _ = offline
    assert grant(client, body).status_code == 400
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


def test_malformed_json_is_rejected(offline):
    client, kernel, _, _ = offline
    response = client.post("/api/mcp/live-trading", content="{", headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    assert kernel.paper_mode_enabled is True


@pytest.mark.parametrize("field", ["tenant_session_id", "account_id"])
@pytest.mark.parametrize("value", [None, "", " ", 1, True])
def test_account_scope_requires_explicit_string_ids(offline, field, value):
    client, kernel, _, _ = offline
    body = account_request(kernel, **{field: value})
    assert grant(client, body).status_code == 400
    body.pop(field)
    assert grant(client, body).status_code == 400
    assert not kernel.live_trading_authorized_accounts


@pytest.mark.parametrize("scope", ["account", "all"])
def test_acknowledgement_and_rw_are_required(offline, scope):
    client, kernel, _, _ = offline
    body = account_request(kernel, scope=scope, acknowledge=False)
    assert grant(client, body).status_code == 403
    body.pop("acknowledge")
    assert grant(client, body).status_code == 403
    kernel.mcp_write_enabled = False
    body["acknowledge"] = True
    assert grant(client, body).status_code == 409
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("mismatch", ["tenant", "account", "unknown"])
def test_stale_or_mismatched_scope_is_409(offline, enabled, mismatch):
    client, kernel, _, second = offline
    body = account_request(kernel, enabled)
    if mismatch == "tenant":
        body["tenant_session_id"] = second
    else:
        body["account_id"] = "one-extra" if mismatch == "account" else "unknown"
    assert grant(client, body).status_code == 409
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


@pytest.mark.parametrize("switch", ["account", "tenant"])
def test_selection_race_is_checked_inside_transaction(offline, monkeypatch, switch):
    client, kernel, _, second = offline
    entered, release = threading.Event(), threading.Event()
    original_run = api_mcp._run

    async def delayed_run(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return await original_run(*args, **kwargs)

    monkeypatch.setattr(api_mcp, "_run", delayed_run)
    body = account_request(kernel)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(grant, client, body)
        try:
            assert entered.wait(2)
            with kernel.state_lock:
                if switch == "account":
                    kernel.select_account("one-extra")
                else:
                    kernel.activate_tenant_session(second)
        finally:
            release.set()
        assert pending.result(timeout=3).status_code == 409
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


@pytest.mark.parametrize("scope", ["account", "all"])
@pytest.mark.parametrize("failure", ["paper", "grant", "persist", "log"])
@pytest.mark.parametrize("paper_before", [True, False])
def test_enable_failure_rolls_back_paper_and_existing_grants(offline, monkeypatch, scope, failure, paper_before):
    client, kernel, _, second = offline
    kernel.set_account_live_authorization(True, account_id="two-extra", tenant_session_id=second)
    before = set(kernel.live_trading_authorized_accounts)
    revision_before = kernel.live_authorization_status()["authorization_revision"]
    published = []
    monkeypatch.setattr(kernel.event_bus, "publish", lambda kind, payload=None: published.append((kind, payload)))
    kernel.paper_mode_enabled = paper_before

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic failure")

    if failure == "paper":
        monkeypatch.setattr(kernel, "record_event", fail)
    elif failure == "grant":
        name = "set_account_live_authorization" if scope == "account" else "authorize_all_live_accounts"
        original = getattr(kernel, name)

        def partial_grant(*args, **kwargs):
            original(*args, **kwargs)
            fail()

        monkeypatch.setattr(kernel, name, partial_grant)
    else:
        monkeypatch.setattr(kernel, "update_mcp_session_file" if failure == "persist" else "write_mcp_log", fail)
    response = grant(client, account_request(kernel, scope=scope))
    assert response.status_code == 502, response.text
    assert kernel.paper_mode_enabled is paper_before
    assert kernel.live_trading_authorized_accounts == before
    status = client.get("/api/mcp/status").json()
    assert status["authorized_account_count"] == 1
    assert status["live_trading"] is False
    pushed = [payload for kind, payload in published if kind == "mcp_status"][-1]
    assert pushed == status
    assert pushed["authorization_revision"] >= revision_before
    if failure != "paper":
        assert pushed["authorization_revision"] > revision_before


@pytest.mark.parametrize("raise_error", [False, True])
def test_paper_off_rejection_leaves_no_new_grant(offline, monkeypatch, raise_error):
    client, kernel, _, _ = offline

    def set_paper(instance, value):
        if value is False:
            if raise_error:
                raise PermissionError("Synthetic paper-off rejection")
            return
        instance.__dict__["paper_mode_enabled"] = value

    monkeypatch.setattr(type(kernel), "paper_mode_enabled", property(
        lambda instance: instance.__dict__["paper_mode_enabled"], set_paper,
    ), raising=False)
    assert grant(client, account_request(kernel)).status_code == 403
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


def test_no_eligible_accounts_rolls_back_paper_off(offline):
    client, kernel, _, _ = offline
    for context in kernel.tenant_sessions.values():
        context.auth_valid = False
    response = grant(client, {"enabled": True, "acknowledge": True, "scope": "all"})
    assert response.status_code == 409
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


def test_account_health_failure_rolls_back_paper_off(offline):
    client, kernel, first, _ = offline
    kernel.tenant_sessions[first].auth_valid = False
    assert grant(client, account_request(kernel)).status_code == 403
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


def test_paper_off_and_grant_are_not_observable_separately(offline, monkeypatch):
    client, kernel, _, _ = offline
    entered, release, status_entered, status_done = [threading.Event() for _ in range(4)]
    original_grant = kernel.set_account_live_authorization

    def wait_after_paper_off(*args, **kwargs):
        assert kernel.state_lock._is_owned()
        assert kernel.paper_mode_enabled is False
        assert not kernel.live_trading_authorized_accounts
        entered.set()
        assert release.wait(3)
        return original_grant(*args, **kwargs)

    def read_status():
        status_entered.set()
        value = mcp_status_web_payload(kernel)
        status_done.set()
        return value

    monkeypatch.setattr(kernel, "set_account_live_authorization", wait_after_paper_off)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(grant, client, account_request(kernel))
        try:
            assert entered.wait(2)
            reading = pool.submit(read_status)
            assert status_entered.wait(2)
            assert not status_done.wait(0.05)
        finally:
            release.set()
        assert pending.result(timeout=3).status_code == 200
        status = reading.result(timeout=3)
    assert status["live_trading"] is True
    assert status["paper_mode"] is False


@pytest.mark.parametrize("scope", ["account", "all"])
@pytest.mark.parametrize("failure", ["health", "persist", "log"])
def test_failed_enable_does_not_record_paper_off(offline, monkeypatch, scope, failure):
    client, kernel, _, _ = offline
    events = []
    monkeypatch.setattr(kernel, "record_event", lambda *args: events.append(args))

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic failure")

    if failure == "health":
        for context in kernel.tenant_sessions.values():
            context.auth_valid = False
    else:
        monkeypatch.setattr(kernel, "update_mcp_session_file" if failure == "persist" else "write_mcp_log", fail)
    assert grant(client, account_request(kernel, scope=scope)).status_code != 200
    assert not any(event[1] == "paper_mode_toggled_from_web" for event in events)
    assert kernel.paper_mode_enabled is True
    assert not kernel.live_trading_authorized_accounts


@pytest.mark.parametrize("paper_before", [True, False])
def test_paper_off_audit_only_records_committed_transition(offline, monkeypatch, paper_before):
    client, kernel, _, _ = offline
    kernel.paper_mode_enabled = paper_before
    events = []

    def record(category, event, details=None):
        if event == "paper_mode_toggled_from_web":
            assert kernel.state_lock._is_owned()
            assert kernel.live_trading_authorized_accounts
        events.append((category, event, details))

    monkeypatch.setattr(kernel, "record_event", record)
    monkeypatch.setattr(kernel, "update_mcp_session_file", lambda: events.append(("synthetic", "persisted", None)))
    assert grant(client, account_request(kernel)).status_code == 200
    toggles = [event for event in events if event[1] == "paper_mode_toggled_from_web"]
    if paper_before:
        assert len(toggles) == 1
        assert toggles[0][2] == {"paper_mode": False, "previous_paper_mode": True, "acknowledged": True}
        assert events.index(toggles[0]) > next(index for index, event in enumerate(events) if event[1] == "persisted")
    else:
        assert toggles == []


def test_global_rw_off_clears_all_grants(offline):
    client, kernel, _, _ = offline
    assert grant(client, {"enabled": True, "acknowledge": True, "scope": "all"}).status_code == 200
    response = client.post("/api/mcp/read-write", json={"enabled": False})
    assert response.status_code == 200
    assert response.json()["read_write"] is False
    assert response.json()["authorization_state"] == "NONE"
    assert kernel.live_trading_authorized_accounts == set()
    assert kernel.live_mutations_allowed() is False


@pytest.mark.parametrize("value", [None, "false", 0, 1, [], {}])
def test_rw_rejects_non_boolean_without_changing_authorizations(offline, value):
    client, kernel, _, _ = offline
    assert grant(client, {"enabled": True, "acknowledge": True, "scope": "all"}).status_code == 200
    before = set(kernel.live_trading_authorized_accounts)
    assert client.post("/api/mcp/read-write", json={"enabled": value}).status_code == 400
    assert kernel.mcp_write_enabled is True
    assert kernel.live_trading_authorized_accounts == before


@pytest.mark.parametrize("saved", [False, True])
def test_reauth_reusing_session_id_revokes_before_and_after_login(offline, monkeypatch, saved):
    client, kernel, first, second = offline
    assert grant(client, {"enabled": True, "acknowledge": True, "scope": "all"}).status_code == 200
    calls = []
    body = {"mode": "credentials", "username": "synthetic", "password": "inert", "refresh_session_id": first}
    if saved:
        body = {"mode": "1password", "op_item": "synthetic-item", "op_vault": "synthetic-vault"}
        kernel._web_saved_login_sessions = {("synthetic-item", "synthetic-vault"): first}
        kernel.tenant_sessions[first].auth_valid = False
        kernel.live_refresh_auth_blocked_sessions.add(first)

        def synthetic_credentials(*args):
            assert not any(key[0] == first for key in kernel.live_trading_authorized_accounts)
            calls.append("synthetic-credentials")
            return {"username": "synthetic", "password": "inert"}

        monkeypatch.setattr(api_sessions.avanza_auth, "onepassword_credentials", synthetic_credentials)

    def synthetic_login(*args, **kwargs):
        assert not any(key[0] == first for key in kernel.live_trading_authorized_accounts)
        # A concurrent grant during sign-in must not survive the refreshed login.
        kernel.live_trading_authorized_accounts.add((first, "one-extra"))
        calls.append("synthetic-login")
        return login_result("shared", "one-extra")

    monkeypatch.setattr(api_sessions, "perform_login_headless", synthetic_login)
    assert api_sessions._login_worker(kernel, body) == first
    assert not any(key[0] == first for key in kernel.live_trading_authorized_accounts)
    assert {key for key in kernel.live_trading_authorized_accounts if key[0] == second} == {
        (second, "shared"), (second, "two-extra"),
    }
    assert kernel.tenant_sessions[first].auth_valid is True
    assert calls[-1] == "synthetic-login"


def test_failed_reauth_does_not_keep_old_grants(offline, monkeypatch):
    client, kernel, first, second = offline
    assert grant(client, {"enabled": True, "acknowledge": True, "scope": "all"}).status_code == 200

    def rejected_login(*args, **kwargs):
        assert not any(key[0] == first for key in kernel.live_trading_authorized_accounts)
        kernel.live_trading_authorized_accounts.add((first, "one-extra"))
        raise RuntimeError("Synthetic reauthentication failure")

    monkeypatch.setattr(api_sessions, "perform_login_headless", rejected_login)
    with pytest.raises(RuntimeError, match="Synthetic"):
        api_sessions._login_worker(kernel, {"refresh_session_id": first, "username": "synthetic", "password": "inert"})
    assert {key[0] for key in kernel.live_trading_authorized_accounts} == {second}


def test_saved_valid_login_skip_keeps_existing_grants(offline):
    client, kernel, first, _ = offline
    assert grant(client, account_request(kernel)).status_code == 200
    before = set(kernel.live_trading_authorized_accounts)
    kernel._web_saved_login_sessions = {("synthetic-item", "synthetic-vault"): first}
    assert api_sessions._login_worker(kernel, {
        "mode": "1password", "op_item": "synthetic-item", "op_vault": "synthetic-vault",
    }) == first
    assert kernel.live_trading_authorized_accounts == before


def test_reauth_identity_mismatch_revokes_without_replacing_client(offline):
    client, kernel, first, _ = offline
    assert grant(client, account_request(kernel)).status_code == 200
    old_client = kernel.tenant_sessions[first].avanza
    with pytest.raises(api_sessions.SavedProfileConflict):
        api_sessions._apply_login_result(
            kernel, login_result("different"), refresh_session_id=first, label=None,
        )
    assert kernel.tenant_sessions[first].avanza is old_client
    assert not kernel.live_trading_authorized_accounts


def test_logout_and_same_label_login_do_not_restore_grants(offline):
    client, kernel, first, _ = offline
    assert grant(client, account_request(kernel)).status_code == 200
    assert client.delete(f"/api/sessions/{first}").status_code == 200
    replacement = add_session(kernel, "Tenant One", "shared", "one-extra", activate=True)
    assert replacement == first
    assert client.get("/api/mcp/status").json()["live_trading"] is False
    assert not kernel.live_trading_authorized_accounts


def test_status_waits_for_temporary_scope_to_restore_visible_selection(offline):
    _, kernel, first, second = offline
    entered = threading.Event()

    def read_status():
        entered.set()
        return mcp_status_web_payload(kernel)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with kernel.state_lock, kernel.temporary_tenant_scope(second):
            pending = pool.submit(read_status)
            assert entered.wait(2)
            assert not pending.done()
        status = pending.result(timeout=3)
    assert status["active_session_id"] == first
    assert status["selected_account_id"] == "shared"


def test_status_preserves_bridge_and_paper_fields(offline):
    client, kernel, _, _ = offline
    status = client.get("/api/mcp/status").json()
    assert status["running"] is False
    assert status["url"] == status["token"] == ""
    assert status["read_write"] is True
    assert status["paper_mode"] is True
    assert status["proxy_command"] == "python avanza_cli.py mcp"
    assert status["authorization_state"] == "NONE"


@pytest.mark.parametrize("channel", ["sessions", "accounts", "portfolio"])
def test_context_change_pushes_mcp_status_under_lock(offline, monkeypatch, channel):
    _, kernel, first, _ = offline
    published = []

    def capture(kind, payload=None):
        assert kernel.state_lock._is_owned()
        published.append((kind, payload))

    monkeypatch.setattr(kernel.event_bus, "publish", capture)
    kernel.on_state_changed(channel, {"synthetic": True})
    assert [kind for kind, _ in published] == [channel, "mcp_status"]
    assert published[-1][1]["active_session_id"] == first
    assert published[-1][1]["selected_account_id"] == kernel.selected_account_id


def test_ws_selection_status_is_visible_and_not_inherited(offline):
    client, kernel, first, _ = offline
    assert grant(client, account_request(kernel)).status_code == 200
    csrf = client.headers["X-Avanza-Web-Token"]
    headers = {"host": "127.0.0.1:8787", "cookie": f"avanza_web_auth={csrf}"}
    with client.websocket_connect("/ws", headers=headers) as websocket:
        assert websocket.receive_json()["type"] == "hello"
        assert client.post("/api/accounts/one-extra/select").status_code == 200
        for _ in range(8):
            frame = websocket.receive_json()
            if frame["type"] == "mcp_status":
                break
        else:
            pytest.fail("No selection status push")
        assert frame["payload"]["active_session_id"] == first
        assert frame["payload"]["selected_account_id"] == "one-extra"
        assert frame["payload"]["live_trading"] is False
