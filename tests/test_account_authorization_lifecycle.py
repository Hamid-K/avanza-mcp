"""Synthetic regressions for membership replacement and TUI refresh grants."""

import pytest

from avanza_mcp import config
from avanza_mcp.core.kernel import TradingKernel
from avanza_mcp.tui import login


class InertBroker:
    def __getattr__(self, name):
        raise AssertionError(f"Unexpected broker access: {name}")


class SyntheticTui(login.LoginMixin, TradingKernel):
    """Exercise the real login handlers without widgets or background threads."""

    def __init__(self):
        self.messages = []
        self.inputs = {
            "extra-username": "synthetic-user",
            "extra-password": "synthetic-password",
            "extra-totp": "000000",
            "extra-session-label": "Synthetic refresh",
            "extra-onepassword-item": "synthetic-item",
            "extra-onepassword-vault": "synthetic-vault",
        }
        self.login_busy = False
        self.login_target_session_id = None
        self.init_kernel_state()

    def input_value(self, widget_id):
        return self.inputs.get(widget_id, "")

    def write_log(self, message):
        self.messages.append(message)

    def start_login_progress(self, *args):
        self.login_busy = True

    def stop_login_progress(self):
        self.login_busy = False
        self.login_target_mode = "initial"
        self.login_target_session_id = None
        self.login_target_session_label = None

    def run_login_stage_call(self, message, index, callback, *args):
        return callback(*args)


@pytest.fixture
def app(monkeypatch, tmp_path):
    for name in (
        "PAPER_SESSION_FILE", "MCP_SESSION_FILE", "WEB_SESSION_FILE",
        "STOPLOSS_STRATEGY_REGISTRY_FILE", "POSITION_STRATEGY_REGISTRY_FILE",
    ):
        monkeypatch.setattr(config, name, tmp_path / f"{name.lower()}.json")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setenv("AVANZA_MCP_SESSION_BACKEND", "file")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")

    def forbidden(*args, **kwargs):
        raise AssertionError("Real network, broker, process, and credential access is forbidden.")

    monkeypatch.setattr("requests.sessions.Session.request", forbidden)
    monkeypatch.setattr("socket.socket.connect", forbidden)
    monkeypatch.setattr("subprocess.run", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr(login.auth, "onepassword_credentials", forbidden)
    monkeypatch.setattr(login.core_login, "Avanza", forbidden)
    monkeypatch.setattr(login.core_login, "perform_login_headless", forbidden)
    kernel = SyntheticTui()
    for label, ids in (("First", ("shared", "a2")), ("Second", ("shared", "b2"))):
        context = kernel.register_tenant_session(
            InertBroker(), {"accounts": [{"id": token, "name": token} for token in ids]},
            {"withOrderbook": [], "withoutOrderbook": []}, [], [], label=label,
        )
        if label == "First":
            kernel.load_active_state_from_tenant(context)
    kernel.mcp_write_enabled = True
    kernel.authorize_all_live_accounts()
    yield kernel
    kernel.shutdown_event.set()


@pytest.mark.parametrize("remaining", [("shared",), ("a2",), (), ("shared", "new")])
def test_direct_membership_replacement_prunes_before_reappearance(app, remaining):
    before = set(app.live_trading_authorized_accounts)
    revision = app.live_authorization_revision
    removed = {("first", token) for token in ("shared", "a2") if token not in remaining}

    app.update_tenant_session_accounts("first", [{"id": token} for token in remaining])

    assert app.live_trading_authorized_accounts == before - removed
    assert app.live_authorization_revision == revision + 1
    assert [row["id"] for row in app.tenant_sessions["first"].accounts] == list(remaining)
    assert app.tenant_sessions["first"].selected_account_id == (remaining[0] if remaining else None)
    assert not app.account_live_trading_authorized("new", tenant_session_id="first")

    app.update_tenant_session_accounts("first", [{"id": "shared"}, {"id": "a2"}])

    assert app.live_trading_authorized_accounts == before - removed
    assert app.live_authorization_revision == revision + 1
    for _, token in removed:
        assert not app.account_live_trading_authorized(token, tenant_session_id="first")
    assert app.account_live_trading_authorized("shared", tenant_session_id="second")


def test_unchanged_membership_does_not_revoke_or_advance_revision(app):
    before = set(app.live_trading_authorized_accounts)
    revision = app.live_authorization_revision
    app.update_tenant_session_accounts("first", [{"id": "a2"}, {"id": "shared"}])
    assert app.live_trading_authorized_accounts == before
    assert app.live_authorization_revision == revision
    assert app.tenant_sessions["first"].selected_account_id == "shared"


@pytest.mark.parametrize("handler", ["handle_extra_login", "handle_extra_1password_login"])
@pytest.mark.parametrize("refresh_session_id", ["first", "second"])
@pytest.mark.parametrize("failure", ["submission", "provider"])
def test_tui_refresh_revokes_before_submission_and_failed_provider(
    app, monkeypatch, handler, refresh_session_id, failure,
):
    before = set(app.live_trading_authorized_accounts)
    expected = {key for key in before if key[0] != refresh_session_id}
    revision = app.live_authorization_revision
    visible = (app.active_session_id, app.selected_account_id)
    app.login_target_session_id = refresh_session_id
    provider_calls = []
    submitted = []

    def reject_provider(*args, **kwargs):
        assert app.live_trading_authorized_accounts == expected
        provider_calls.append("provider")
        raise RuntimeError("Synthetic provider rejection")

    if handler == "handle_extra_login":
        monkeypatch.setattr(login.core_login, "perform_login_headless", reject_provider)
    else:
        monkeypatch.setattr(login.auth, "onepassword_credentials", reject_provider)

    class InertThread:
        def __init__(self, *, target, args, **kwargs):
            self.target = target
            self.args = args
            self.error = None

        def start(self):
            assert app.live_trading_authorized_accounts == expected
            assert app.login_target_session_id == refresh_session_id
            submitted.append(self)
            if failure == "submission":
                raise RuntimeError("Synthetic submission rejection")
            try:
                self.target(*self.args)
            except RuntimeError as exc:
                self.error = exc

    monkeypatch.setattr(login.threading, "Thread", InertThread)
    if failure == "submission":
        with pytest.raises(RuntimeError, match="Synthetic submission rejection"):
            getattr(app, handler)()
    else:
        getattr(app, handler)()

    assert len(submitted) == 1
    assert provider_calls == ([] if failure == "submission" else ["provider"])
    assert app.live_trading_authorized_accounts == expected
    assert app.live_authorization_revision == revision + 1
    assert (app.active_session_id, app.selected_account_id) == visible
    assert app.paper_mode_enabled is True
    assert not app.account_live_trading_authorized("shared", tenant_session_id=refresh_session_id)
