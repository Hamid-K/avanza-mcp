"""Order refreshes render evidence, not empty or cross-account placeholders."""

import asyncio

from textual.widgets import DataTable

from avanza_mcp.tui.app import AvanzaTradingTui


def test_tui_unavailable_regular_orders_have_no_cancel_target_or_false_zero(monkeypatch, tmp_path):
    monkeypatch.setattr("avanza_mcp.config.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("avanza_mcp.config.PAPER_SESSION_FILE", tmp_path / "paper.json")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")
    monkeypatch.setenv("AVANZA_MCP_SESSION_BACKEND", "file")

    class Broker:
        unavailable = False

        def get_orders(self):
            if self.unavailable:
                raise OSError("offline")
            return {"orders": [
                {"accountId": account, "id": account, "name": name, "status": "OPEN", "side": "BUY"}
                for account, name in (("a", "Shown stock"), ("b", "Foreign stock"))
            ], "accounts": [{"id": "a", "fundOrders": [{"name": "Shown fund"}]}]}

        def get_all_stop_losses(self):
            return []

    async def scenario():
        app = AvanzaTradingTui()
        async with app.run_test():
            broker = Broker()
            context = app.register_tenant_session(broker, {"accounts": [{"id": "a"}, {"id": "b"}]},
                                                   {"withOrderbook": []}, [], broker.get_orders(), label="Test")
            app.load_active_state_from_tenant(context)
            app.apply_stoploss_orders_data([])
            table = app.query_one("#stoploss-table", DataTable)
            assert {table.get_row_at(i)[2] for i in range(table.row_count)} == {"Shown stock", "Shown fund"}
            assert set(app.cancel_targets_by_row_key) == {"order-a"}
            stamp = context.account_snapshots["a"].open_orders_last_success_at.isoformat()
            broker.unavailable = True
            app._refresh_stoplosses_impl()
            assert table.row_count == 1 and table.get_row_at(0)[1] == "Unavailable"
            assert stamp in table.get_row_at(0)[2] and app.cancel_targets_by_row_key == {}

    asyncio.run(scenario())
