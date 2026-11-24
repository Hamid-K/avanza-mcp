"""Offline browser-pairing tests. No broker or credential store is accessed."""

import json
import os
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from avanza_mcp.web.app import create_web_app
from avanza_mcp.web.auth import COOKIE_NAME, REMEMBER_COOKIE_NAME, REMEMBER_SECONDS, TrustedBrowsers, WebAuth
from avanza_mcp.web.runtime import WebRuntime


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setattr("avanza_mcp.config.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("avanza_mcp.config.PAPER_SESSION_FILE", tmp_path / "paper.json")
    monkeypatch.setattr("avanza_mcp.config.WEB_SESSION_FILE", tmp_path / "web.json")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")
    monkeypatch.setattr(WebRuntime, "start_background_loops", lambda self: None)


def client_for(runtime):
    return TestClient(create_web_app(runtime), base_url=f"http://127.0.0.1:{runtime.port}")


def pair(client, runtime, remember=True):
    result = client.post("/api/auth/login", json={"token": runtime.auth.login_token, "remember": remember})
    assert result.status_code == 200, result.text
    client.headers["X-Avanza-Web-Token"] = result.json()["csrf_token"]
    return result


def test_remembered_browser_restores_after_server_restart_without_terminal_token():
    first = WebRuntime()
    with client_for(first) as browser:
        pair(browser, first)
        old_session = browser.cookies.get(COOKIE_NAME)
        device = browser.cookies.get(REMEMBER_COOKIE_NAME)
    second = WebRuntime()
    assert first.auth.login_token != second.auth.login_token
    with client_for(second) as browser:
        browser.cookies.set(COOKIE_NAME, old_session)
        browser.cookies.set(REMEMBER_COOKIE_NAME, device)
        me = browser.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["authenticated"] is True
        assert me.json()["remembered"] is True
        assert me.json()["csrf_token"] != old_session
        fresh = me.json()["csrf_token"]
        browser.cookies.clear()
        browser.cookies.set(COOKIE_NAME, fresh)
        browser.headers["X-Avanza-Web-Token"] = fresh
        assert browser.post("/api/paper/mode", json={"enabled": True}).status_code == 200
        assert second.kernel.paper_mode_enabled is True
        assert not second.kernel.tenant_sessions
        assert second.kernel.live_trading_allowed_for_session is False


def test_trust_storage_has_only_hashes_and_private_permissions():
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        result = pair(browser, runtime)
        text = runtime.auth.trusted.path.read_text()
        assert runtime.auth.login_token not in text
        assert result.json()["csrf_token"] not in text
        assert browser.cookies.get(REMEMBER_COOKIE_NAME) not in text
        assert set(json.loads(text)["devices"][0]) == {"digest", "expires_at", "port"}
        assert stat.S_IMODE(runtime.auth.trusted.path.stat().st_mode) == 0o600
        cookies = result.headers.get_list("set-cookie")
        remembered = next(item for item in cookies if item.startswith(REMEMBER_COOKIE_NAME + "="))
        assert "HttpOnly" in remembered and "SameSite=strict" in remembered
        assert "Path=/api/auth" in remembered and f"Max-Age={REMEMBER_SECONDS}" in remembered


def test_untrusted_browser_requires_pairing_even_after_someone_remembered():
    runtime = WebRuntime()
    with client_for(runtime) as first:
        pair(first, runtime)
    with client_for(WebRuntime()) as stranger:
        assert stranger.get("/api/auth/me").json()["authenticated"] is False
        assert stranger.get("/api/meta").status_code == 401
        stranger.cookies.set(REMEMBER_COOKIE_NAME, "invented")
        assert stranger.get("/api/auth/me").json()["authenticated"] is False


def test_opt_out_does_not_survive_restart():
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime, remember=False)
        cookie = browser.cookies.get(COOKIE_NAME)
        assert not browser.cookies.get(REMEMBER_COOKIE_NAME)
    with client_for(WebRuntime()) as browser:
        browser.cookies.set(COOKIE_NAME, cookie)
        assert browser.get("/api/auth/me").json()["authenticated"] is False


def test_expired_and_port_mismatched_devices_do_not_restore(monkeypatch):
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime)
        device = browser.cookies.get(REMEMBER_COOKIE_NAME)
    with client_for(WebRuntime(port=9000)) as other_port:
        other_port.cookies.set(REMEMBER_COOKIE_NAME, device)
        assert other_port.get("/api/auth/me").json()["authenticated"] is False
    import time
    future = time.time() + REMEMBER_SECONDS + 1
    monkeypatch.setattr("avanza_mcp.web.auth.time.time", lambda: future)
    with client_for(WebRuntime()) as browser:
        browser.cookies.set(REMEMBER_COOKIE_NAME, device)
        assert browser.get("/api/auth/me").json()["authenticated"] is False


def test_forgetting_browser_requires_csrf_and_revokes_restart_access():
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime)
        device = browser.cookies.get(REMEMBER_COOKIE_NAME)
        csrf = browser.headers.pop("X-Avanza-Web-Token")
        assert browser.delete("/api/auth/remember").status_code == 403
        browser.headers["X-Avanza-Web-Token"] = csrf
        assert browser.delete("/api/auth/remember").json()["remembered"] is False
        assert browser.get("/api/auth/me").json()["authenticated"] is True
    with client_for(WebRuntime()) as browser:
        browser.cookies.set(REMEMBER_COOKIE_NAME, device)
        assert browser.get("/api/auth/me").json()["authenticated"] is False


def test_logout_revokes_trust_and_current_session():
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime)
        device = browser.cookies.get(REMEMBER_COOKIE_NAME)
        csrf = browser.headers["X-Avanza-Web-Token"]
        assert browser.post("/api/auth/logout").status_code == 200
        assert browser.get("/api/auth/me").json()["authenticated"] is False
        browser.cookies.set(COOKIE_NAME, csrf)
        assert browser.get("/api/meta").status_code == 401
    with client_for(WebRuntime()) as browser:
        browser.cookies.set(REMEMBER_COOKIE_NAME, device)
        assert browser.get("/api/auth/me").json()["authenticated"] is False


def test_remember_existing_authenticated_browser_and_separate_sessions():
    runtime = WebRuntime()
    with client_for(runtime) as first, client_for(runtime) as second:
        pair(first, runtime, remember=False)
        pair(second, runtime, remember=False)
        assert first.post("/api/auth/remember").json()["remembered"] is True
        assert first.post("/api/paper/mode", json={"enabled": True}).status_code == 200
        assert second.post("/api/paper/mode", json={"enabled": True}).status_code == 200
        assert second.post("/api/auth/logout").status_code == 200
        assert first.get("/api/auth/me").json()["authenticated"] is True


@pytest.mark.parametrize("headers", [{"origin": "https://untrusted.example"}, {"host": "untrusted.example:8787"}])
def test_auth_bootstrap_rejects_foreign_origin_or_host(headers):
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime)
        response = browser.get("/api/auth/me", headers=headers)
        assert response.status_code == 403
        assert "csrf_token" not in response.json()
        assert not response.headers.get("set-cookie")


def test_unsafe_corrupt_or_symlinked_storage_fails_closed(tmp_path):
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime)
        device = browser.cookies.get(REMEMBER_COOKIE_NAME)
    store = runtime.auth.trusted
    os.chmod(store.path, 0o644)
    assert store.lookup(device) is None
    os.chmod(store.path, 0o600)
    store.path.write_text("{not json")
    assert store.lookup(device) is None
    store.path.unlink()
    target = tmp_path / "not-a-device-store.json"
    target.write_text("{}")
    store.path.symlink_to(target)
    assert store.lookup(device) is None
    with client_for(WebRuntime()) as browser:
        response = browser.get("/api/auth/me")
        assert response.json()["authenticated"] is False
    assert target.read_text() == "{}"


def test_bad_unicode_pairing_token_does_not_crash(monkeypatch):
    runtime = WebRuntime()
    monkeypatch.setattr("avanza_mcp.web.auth._FAILURE_DELAY_SECONDS", 0)
    with client_for(runtime) as browser:
        assert browser.post("/api/auth/login", json={"token": "invalid-\u2603"}).status_code == 401


def test_remembered_cookie_alone_cannot_mutate_or_connect_websocket():
    from starlette.websockets import WebSocketDisconnect

    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime)
        device = browser.cookies.get(REMEMBER_COOKIE_NAME)
    with client_for(WebRuntime()) as browser:
        browser.cookies.set(REMEMBER_COOKIE_NAME, device)
        assert browser.post("/api/paper/mode", json={"enabled": True}).status_code == 401
        with pytest.raises(WebSocketDisconnect):
            with browser.websocket_connect("/ws", headers={"host": "127.0.0.1:8787", "cookie": f"{REMEMBER_COOKIE_NAME}={device}"}):
                pass


def test_failed_trust_save_is_visible_and_does_not_create_authenticated_session(monkeypatch):
    runtime = WebRuntime()

    def fail(*args):
        raise OSError("synthetic filesystem failure")

    monkeypatch.setattr(runtime.auth.trusted, "issue", fail)
    with client_for(runtime) as browser:
        result = browser.post("/api/auth/login", json={"token": runtime.auth.login_token, "remember": True})
        assert result.status_code == 503
        assert result.json()["error"] == "remember_failed"
        assert not runtime.auth._sessions
        assert not browser.cookies.get(COOKIE_NAME)
        # The user can explicitly opt out rather than being silently remembered.
        pair(browser, runtime, remember=False)


def test_csrf_from_another_browser_is_not_accepted():
    runtime = WebRuntime()
    with client_for(runtime) as first, client_for(runtime) as second:
        pair(first, runtime, remember=False)
        pair(second, runtime, remember=False)
        first.headers["X-Avanza-Web-Token"] = second.headers["X-Avanza-Web-Token"]
        assert first.post("/api/auth/remember").status_code == 403


def test_trust_requires_authenticated_web_session():
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        assert browser.post("/api/auth/remember").status_code == 401
        assert browser.delete("/api/auth/remember").status_code == 401


def test_logout_stops_existing_websocket_before_more_account_data():
    from starlette.websockets import WebSocketDisconnect

    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime)
        csrf = browser.headers["X-Avanza-Web-Token"]
        headers = {"host": "127.0.0.1:8787", "cookie": f"{COOKIE_NAME}={csrf}"}
        with browser.websocket_connect("/ws", headers=headers) as websocket:
            assert websocket.receive_json()["type"] == "hello"
            assert browser.post("/api/auth/logout").status_code == 200
            runtime.event_bus.publish("notice", {"message": "Synthetic private event"})
            with pytest.raises(WebSocketDisconnect) as closed:
                websocket.receive_json()
            assert closed.value.code == 4401


@pytest.mark.parametrize("body", [["not-an-object"], {"token": "irrelevant", "remember": "false"}])
def test_invalid_pairing_body_is_rejected(body):
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        assert browser.post("/api/auth/login", json=body).status_code == 400


def test_logout_closes_session_and_cookies_even_if_persisted_revocation_fails(monkeypatch):
    runtime = WebRuntime()
    with client_for(runtime) as browser:
        pair(browser, runtime)
        csrf = browser.headers["X-Avanza-Web-Token"]
        remembered = browser.cookies.get(REMEMBER_COOKIE_NAME)

        def fail(*args):
            raise OSError("synthetic disk failure")

        monkeypatch.setattr(runtime.auth.trusted, "revoke", fail)
        result = browser.post("/api/auth/logout")
        assert result.status_code == 503
        assert result.json()["logged_out"] is True
        assert "before restarting" in result.json()["detail"]
        assert not browser.cookies.get(COOKIE_NAME)
        assert not browser.cookies.get(REMEMBER_COOKIE_NAME)
        assert not runtime.auth.cookie_ok(csrf)
        assert runtime.auth.restore(remembered) is None


def test_concurrent_trust_instances_do_not_lose_records_or_resurrect_revoked_hashes(tmp_path, monkeypatch):
    path = tmp_path / "devices.json"
    stores = [TrustedBrowsers(path, 8787) for _ in range(12)]
    original = TrustedBrowsers._read

    def slow_read(self):
        rows = original(self)
        time.sleep(.005)
        return rows

    monkeypatch.setattr(TrustedBrowsers, "_read", slow_read)
    barrier = threading.Barrier(len(stores))

    def issue(store):
        barrier.wait(timeout=3)
        return store.issue()

    with ThreadPoolExecutor(max_workers=len(stores)) as pool:
        tokens = list(pool.map(issue, stores))
    assert len(json.loads(path.read_text())["devices"]) == len(stores)
    assert all(stores[0].lookup(token) for token in tokens)
    with ThreadPoolExecutor(max_workers=2) as pool:
        added = pool.submit(stores[0].issue)
        removed = pool.submit(stores[1].revoke, tokens[0])
        fresh = added.result(timeout=3)
        removed.result(timeout=3)
    assert stores[0].lookup(tokens[0]) is None
    assert stores[0].lookup(fresh)
    assert len(json.loads(path.read_text())["devices"]) == len(stores)


def test_unsafe_trust_lock_fails_closed(tmp_path):
    runtime = WebRuntime()
    token = runtime.auth.trusted.issue()
    lock = runtime.auth.trusted.path.with_suffix(".lock")
    os.chmod(lock, 0o644)
    assert runtime.auth.trusted.lookup(token) is None
    with pytest.raises(ValueError, match="private"):
        runtime.auth.trusted.issue()
