"""Offline account-specific authorization and actual-target mutation gates."""

import pytest

from avanza_mcp.core.kernel import TradingKernel
from avanza_mcp.mcp.server import mcp_tools_catalog


class Broker:
    def __init__(self):
        self.mutations = []

    def get_accounts_positions(self):
        return {"withOrderbook": [], "withoutOrderbook": []}

    def get_all_stop_losses(self):
        return []

    def get_orders(self):
        return []

    def delete_order(self, account_id, order_id):
        self.mutations.append((account_id, order_id))
        return {"deleted": True}


@pytest.fixture
def kernel(monkeypatch, tmp_path):
    monkeypatch.setattr("avanza_mcp.config.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("avanza_mcp.config.PAPER_SESSION_FILE", tmp_path / "paper.json")
    monkeypatch.setenv("AVANZA_MCP_SESSION_BACKEND", "file")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")
    app = TradingKernel()
    app.init_kernel_state()
    first = add_login(app, "First", ("a1", "a2"))
    add_login(app, "Second", ("b1", "b2"))
    app.load_active_state_from_tenant(first)
    yield app
    app.shutdown_event.set()


def add_login(app, label, accounts):
    return app.register_tenant_session(
        Broker(), {"accounts": [{"id": account, "name": f"Synthetic {account}"} for account in accounts]},
        {"withOrderbook": [], "withoutOrderbook": []}, [], [], label=label,
    )


def arm(app, account="a1", tenant="first"):
    app.mcp_write_enabled = True
    app.set_account_live_authorization(True, account_id=account, tenant_session_id=tenant)


def test_defaults_and_selected_only_grant_and_revoke(kernel):
    assert kernel.paper_mode_enabled and not kernel.mcp_write_enabled
    assert kernel.live_trading_authorized_accounts == set()
    arm(kernel)
    arm(kernel, "a2")
    kernel.set_account_live_authorization(False, account_id="a1")
    assert kernel.live_trading_authorized_accounts == {("first", "a2")}
    assert not kernel.live_trading_allowed_for_session
    kernel.select_account("a2")
    assert kernel.live_trading_allowed_for_session
    assert not kernel.account_live_trading_authorized("b1", tenant_session_id="second")


def test_all_is_a_current_account_snapshot_not_future_inheritance(kernel):
    kernel.mcp_write_enabled = True
    original = kernel.capture_active_runtime_state()
    kernel.authorize_all_live_accounts()
    status = kernel.live_authorization_status()
    assert status["authorization_state"] == "ALL"
    assert status["authorized_account_count"] == status["eligible_account_count"] == 4
    assert kernel.capture_active_runtime_state() == original
    add_login(kernel, "New", ("c1",))
    assert not kernel.account_live_trading_authorized("c1", tenant_session_id="new")
    kernel.tenant_sessions["first"].accounts.append({"id": "a3", "name": "Synthetic new account"})
    assert not kernel.account_live_trading_authorized("a3", tenant_session_id="first")
    assert kernel.live_authorization_status()["authorization_state"] == "PARTIAL"
    kernel.revoke_all_live_authorizations()
    assert kernel.live_authorization_status()["authorization_state"] == "NONE"


def test_all_skips_expired_and_empty_sessions_and_requires_rw(kernel):
    with pytest.raises(PermissionError, match="R/W"):
        kernel.authorize_all_live_accounts()
    kernel.mcp_write_enabled = True
    kernel.tenant_sessions["second"].auth_valid = False
    add_login(kernel, "Empty", ())
    kernel.authorize_all_live_accounts()
    assert kernel.live_trading_authorized_accounts == {("first", "a1"), ("first", "a2")}
    kernel.tenant_sessions["first"].auth_valid = False
    with pytest.raises(ValueError, match="No authenticated"):
        kernel.authorize_all_live_accounts()


@pytest.mark.parametrize("account,tenant", [("missing", "first"), ("a1", "missing"), ("a1", "second")])
def test_unknown_or_wrong_tenant_never_grants(kernel, account, tenant):
    kernel.mcp_write_enabled = True
    with pytest.raises(ValueError):
        kernel.set_account_live_authorization(True, account_id=account, tenant_session_id=tenant)
    assert not kernel.live_trading_authorized_accounts


def test_expired_session_revokes_its_accounts_not_other_logins(kernel):
    kernel.mcp_write_enabled = True
    kernel.authorize_all_live_accounts()
    kernel.mark_tenant_session_auth_expired("first", RuntimeError("Synthetic expired login"))
    assert kernel.live_trading_authorized_accounts == {("second", "b1"), ("second", "b2")}
    assert not kernel.live_trading_allowed_for_session
    with pytest.raises(PermissionError, match="expired"):
        kernel.set_account_live_authorization(True, account_id="a1")


def test_logout_and_reused_session_id_never_restore_grants(kernel):
    arm(kernel)
    kernel.logout_session_state("first")
    recreated = add_login(kernel, "First", ("a1", "a2"))
    assert recreated.session_id == "first"
    assert not kernel.account_live_trading_authorized("a1", tenant_session_id="first")


def test_removed_account_cannot_reinherit_old_authorization(kernel):
    arm(kernel, "a2")
    context = kernel.tenant_sessions["first"]
    kernel.update_tenant_session_data_cache("first", {"accounts": [{"id": "a1"}]}, None, [], [])
    context.accounts.append({"id": "a2"})
    assert not kernel.account_live_trading_authorized("a2", tenant_session_id="first")


def test_verified_empty_account_list_removes_grants_before_account_reappears(kernel):
    arm(kernel)
    context = kernel.tenant_sessions["first"]
    kernel.update_tenant_session_data_cache("first", {"accounts": []}, None, [], [])
    assert context.accounts == [] and context.selected_account_id is None
    assert kernel.accounts == [] and kernel.selected_account_id is None
    assert not kernel.live_trading_authorized_accounts
    context.accounts = [{"id": "a1"}]
    assert not kernel.account_live_trading_authorized("a1", tenant_session_id="first")


def test_same_account_id_in_two_logins_remains_separately_authorized(kernel):
    duplicate = add_login(kernel, "Duplicate", ("a1",))
    arm(kernel)
    assert not kernel.account_live_trading_authorized("a1", tenant_session_id=duplicate.session_id)
    with pytest.raises(ValueError, match="multiple sessions"):
        kernel.execute_mcp_tool("avanza_live_session_authorize", {"account_id": "a1", "acknowledge": True})
    kernel.execute_mcp_tool("avanza_live_session_authorize", {
        "tenant_session_id": duplicate.session_id, "account_id": "a1", "acknowledge": True,
    })
    assert kernel.account_live_trading_authorized("a1", tenant_session_id=duplicate.session_id)


def test_mutation_checks_actual_target_not_ui_selection_and_preserves_context(kernel):
    arm(kernel, "a2")
    kernel.paper_mode_enabled = False
    assert kernel.selected_account_id == "a1" and not kernel.live_trading_allowed_for_session
    result = kernel.execute_mcp_tool("avanza_open_order_cancel", {
        "account_id": "a2", "tenant_session_id": "first", "order_id": "synthetic-order", "confirm": True,
    })
    assert not result["dry_run"]
    assert kernel.tenant_sessions["first"].avanza.mutations == [("a2", "synthetic-order")]
    assert kernel.selected_account_id == "a1" and kernel.active_session_id == "first"
    status = kernel.execute_mcp_tool("avanza_capabilities", {"account_id": "a2"})
    assert status["selected_account_id"] == "a2" and status["can_cancel_live_orders"]
    assert kernel.selected_account_id == "a1"


@pytest.mark.parametrize("tool", [
    "avanza_order_set", "avanza_order_edit", "avanza_open_order_edit",
    "avanza_order_delete", "avanza_open_order_cancel", "avanza_stoploss_set",
    "avanza_stoploss_set_batch", "avanza_stoploss_edit", "avanza_stoploss_delete",
])
def test_all_order_mutations_block_unauthorized_target_before_broker_or_preview(kernel, tool):
    arm(kernel)
    kernel.paper_mode_enabled = False
    with pytest.raises(PermissionError, match="this account"):
        kernel.execute_mcp_tool(tool, {"account_id": "a2", "confirm": True})
    assert not kernel.tenant_sessions["first"].avanza.mutations


@pytest.mark.parametrize("paper,rw", [(True, True), (False, False)])
def test_authorized_target_still_requires_paper_off_and_rw(kernel, paper, rw):
    arm(kernel)
    kernel.paper_mode_enabled = paper
    kernel.mcp_write_enabled = rw
    with pytest.raises(PermissionError, match="paper mode|read-only"):
        kernel.execute_mcp_tool("avanza_open_order_cancel", {"account_id": "a1", "order_id": "synthetic", "confirm": True})
    assert not kernel.tenant_sessions["first"].avanza.mutations


def test_dry_run_and_local_metadata_write_do_not_need_live_authorization(kernel):
    result = kernel.execute_mcp_tool("avanza_open_order_cancel", {"account_id": "a2", "order_id": "synthetic"})
    assert result["dry_run"] and not kernel.tenant_sessions["first"].avanza.mutations
    kernel.mcp_write_enabled = True
    kernel.require_mcp_metadata_write(True)


@pytest.mark.parametrize("value", [1, "true", "false", None])
def test_confirm_is_not_a_truthy_substitute_for_explicit_boolean(kernel, value):
    arm(kernel)
    kernel.paper_mode_enabled = False
    with pytest.raises(ValueError, match="boolean"):
        kernel.execute_mcp_tool("avanza_order_delete", {"account_id": "a1", "order_id": "synthetic", "confirm": value})
    assert not kernel.tenant_sessions["first"].avanza.mutations


def test_mcp_account_authorize_and_revoke_preserve_other_accounts_and_paper(kernel):
    kernel.mcp_write_enabled = True
    for account in ("a1", "a2"):
        kernel.execute_mcp_tool("avanza_live_session_authorize", {"account_id": account, "acknowledge": True})
    kernel.execute_mcp_tool("avanza_live_session_revoke", {"account_id": "a1"})
    assert kernel.paper_mode_enabled
    assert kernel.live_trading_authorized_accounts == {("first", "a2")}
    for tool in ("avanza_status", "avanza_capabilities", "avanza_live_session_authorize", "avanza_live_session_revoke"):
        schema = next(row["inputSchema"] for row in mcp_tools_catalog() if row["name"] == tool)
        assert "account_id" in schema["properties"] and "tenant_session_id" in schema["properties"]


def test_inactive_account_authorization_publishes_only_restored_visible_context(kernel, monkeypatch):
    kernel.mcp_write_enabled = True
    notifications = []
    monkeypatch.setattr(kernel, "on_state_changed", lambda channel, payload=None: notifications.append(
        (channel, kernel.active_session_id, kernel.selected_account_id)
    ))
    kernel.execute_mcp_tool("avanza_live_session_authorize", {
        "tenant_session_id": "second", "account_id": "b2", "acknowledge": True,
    })
    assert kernel.account_live_trading_authorized("b2", tenant_session_id="second")
    assert notifications == [("mcp_status", "first", "a1")]
