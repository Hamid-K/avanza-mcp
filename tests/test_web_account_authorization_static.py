"""Scoped frontend contracts; account/authorization behavior is exercised in Chromium."""

from pathlib import Path


STATIC = Path(__file__).resolve().parents[1] / "avanza_mcp" / "web" / "static"


def test_live_authorization_is_explicit_scoped_and_atomic():
    panel = (STATIC / "components" / "McpPanel.js").read_text()
    assert 'scope: "account", tenant_session_id: store.activeSessionId' in panel
    assert "account_id: store.selectedAccountId, enabled" in panel
    assert 'scope: "all", enabled' in panel
    assert "if (enabled) body.acknowledge = true" in panel
    assert 'call("/api/mcp/live-trading", body)' in panel
    assert "/api/paper/mode" not in panel
    assert "confirm(" not in panel
    assert "armAcknowledged" not in panel
    assert "Authorize account" in panel and "Revoke account" in panel
    assert "Enable all" in panel and "Revoke all" in panel


def test_scoped_status_requires_current_context_and_revision():
    store = (STATIC / "store.js").read_text()
    actions = (STATIC / "actions.js").read_text()
    assert "context.revision === store.mcpContextRevision" in store
    assert "payload.active_session_id" in store and "payload.selected_account_id" in store
    assert 'payload.authorization_scope !== "ACCOUNT"' in store
    assert "Number.isInteger(payload.authorization_revision)" in store
    assert "if (!store.mcpBusy) applyMcpStatus(payload)" in store
    assert "store.meta.paper_mode = payload.paper_mode" in store
    assert "request === mcpStatusRequest" in actions
    assert "store.mcpContextPending = true" in actions
    assert "store.selectedAccountId = result.selected_account_id || accountId" in actions
    assert "hydrateMcp(false)" in actions


def test_authorization_styles_are_compact_and_wrap_long_account_names():
    css = (STATIC / "styles" / "components.css").read_text()
    panel = (STATIC / "components" / "McpPanel.js").read_text()
    assert ".live-auth-strip.mixed" in css
    assert "overflow-wrap: anywhere" in css
    assert ".live-auth-strip button.compact" in css
    assert '"Mixed"' in panel
    assert '"Expired"' in panel and '"No account"' in panel
    assert "status.eligible_account_count" in panel
