import argparse
import asyncio
import io
import json
import subprocess
import sys
import threading
import time
import tomllib
from datetime import date, datetime, timedelta, timezone

TEST_VALID_UNTIL = (date.today() + timedelta(days=7)).isoformat()
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError

import pytest
from textual import events
from textual.geometry import Size
from textual.widgets import Button, DataTable, Input, Select, Static

from avanza.constants import OrderType, Resolution, Route, StopLossPriceType, TimePeriod, TransactionsDetailsType
from rich.text import Text

from avanza_mcp.cli import build_parser
from avanza_mcp.mcp.proxy import call_mcp_bridge, load_mcp_session, read_mcp_message, write_mcp_message
from avanza_mcp.tui.layout import restore_table_row_selection, selected_table_row_key
from avanza_mcp.auth import connect, onepassword_credentials, prompt_credentials
from avanza_mcp.config import APP_VERSION, STOPLOSS_ORDER_VALID_DAYS_DEFAULT
from avanza_mcp.rendering import (
    build_stop_loss_preview,
    enum_value,
    parse_date,
    parse_price_type,
    position_state_row_with_quote,
    trade_action_badge,
)
from avanza_mcp.stoploss_rules import max_valid_until_date


@pytest.fixture(autouse=True)
def isolate_runtime_files(monkeypatch, tmp_path):
    monkeypatch.setattr("avanza_mcp.config.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("avanza_mcp.config.PAPER_SESSION_FILE", tmp_path / "paper-session.json")
    monkeypatch.setenv("AVANZA_MCP_SESSION_BACKEND", "file")
    monkeypatch.setenv("AVANZA_TV_SESSION_BACKEND", "file")
    monkeypatch.setenv("AVANZA_UPDATE_CHECK_ENABLED", "0")


def register_synthetic_tenant(app, avanza, *, accounts=None, account_id="acc-1"):
    session = app.register_tenant_session(
        avanza,
        {"accounts": accounts if accounts is not None else [{"id": account_id, "name": "Synthetic"}]},
        None, [], [], label="Test Session",
    )
    app.load_active_state_from_tenant(session)
    return session


def test_avanza_regular_order_routes_match_reviewed_upstream_fix():
    assert Route.ORDER_PLACE_PATH.value == "/_api/trading/order-entry/order/new"
    assert Route.ORDER_DELETE_PATH.value == "/_api/trading/order-entry/order/delete"


def test_parse_date_accepts_iso_date():
    assert parse_date(TEST_VALID_UNTIL).isoformat() == TEST_VALID_UNTIL


def test_parse_date_rejects_non_iso_date():
    with pytest.raises(argparse.ArgumentTypeError):
        parse_date("28-05-2026")


def test_parse_date_rejects_too_far_future_date():
    far_future = (date.today() + timedelta(days=365)).isoformat()
    with pytest.raises(argparse.ArgumentTypeError, match="exceeds Avanza limit"):
        parse_date(far_future)


def test_position_state_row_with_quote_preserves_snapshot_values():
    item = {
        "instrument": {"name": "Example AB", "orderbook": {"id": "ob-1"}},
        "volume": {"value": 10, "unit": "st"},
        "value": {"value": 1000, "unit": "SEK"},
        "averageAcquiredPrice": {"value": 90, "unit": "SEK"},
        "acquiredValue": {"value": 900, "unit": "SEK"},
        "lastTradingDayPerformance": {
            "relative": {"value": 1, "unit": "%"},
            "absolute": {"value": 10, "unit": "SEK"},
        },
        "profit": {
            "absolute": {"value": 100.0, "unit": "SEK"},
            "relative": {"value": 11.11, "unit": "%"},
        },
    }
    quote = {"quote": {"last": 110, "changePercent": 2.5}}
    row = position_state_row_with_quote(item, quote, "Real-time")

    assert row[0] == "Example AB"
    assert row[3] == "1000 SEK"
    assert row[5] == "+1.00%"
    assert "11.11%" in row[7]
    assert isinstance(row[9], Text)
    assert "●" in row[9].plain


def test_enum_value_accepts_hyphenated_names():
    assert enum_value(StopLossPriceType, "percentage") is StopLossPriceType.PERCENTAGE
    assert enum_value(OrderType, "sell") is OrderType.SELL


def test_parse_price_type_accepts_percent_symbol():
    assert parse_price_type("%") == "percentage"


def test_tui_resolves_mcp_stock_marker_from_cached_data():
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.holding_labels_by_order_book["529720"] = "Advanced Micro Devices"
    assert app.mcp_stock_marker_for_call({"order_book_id": "529720"}) == "Advanced Micro Devices"

    app.latest_stoploss_items = [{"id": "sl-1", "orderbook": {"name": "Broadcom"}}]
    assert app.mcp_stock_marker_for_call({"stop_loss_id": "sl-1"}) == "Broadcom"
    assert parse_price_type("SEK") == "monetary"


def test_tui_debug_mode_writes_profile_artifacts():
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui(debug=True, debug_profile_top=5)

    result = app.run_profiled("unit_test_profile", lambda: sum(range(10)))

    assert result == 45
    assert app.debug_session_log_path is not None
    assert app.debug_session_log_path.exists()

    log_lines = app.debug_session_log_path.read_text(encoding="utf-8").splitlines()
    assert any("unit_test_profile:" in line for line in log_lines)

    prof_files = sorted(app.debug_session_log_path.parent.glob("profile-unit_test_profile-*.prof"))
    assert prof_files


def test_parser_includes_portfolio_commands():
    parser = build_parser()
    args = parser.parse_args(["portfolio", "positions", "--username", "alice"])

    assert args.command == "portfolio"
    assert args.portfolio_command == "positions"
    assert args.username == "alice"

    op_args = parser.parse_args([
        "portfolio",
        "positions",
        "--onepassword-item",
        "Avanza",
        "--onepassword-vault",
        "Private",
    ])
    assert op_args.onepassword_item == "Avanza"
    assert op_args.onepassword_vault == "Private"

    mcp_args = parser.parse_args(["mcp"])
    assert mcp_args.command == "mcp"

    transactions_args = parser.parse_args(["transactions", "list"])
    assert transactions_args.command == "transactions"
    assert transactions_args.transactions_command == "list"

    tui_args = parser.parse_args(["tui", "--debug", "--debug-profile-top", "40"])
    assert tui_args.command == "tui"
    assert tui_args.debug is True
    assert tui_args.debug_profile_top == 40


def test_parser_version_flag_prints_runtime_version(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--version"])
    out = capsys.readouterr().out.strip()
    assert APP_VERSION in out


def test_runtime_version_matches_pyproject():
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert APP_VERSION == str(data["project"]["version"])


def test_version_outdated_comparison_helpers():
    from avanza_mcp.update_check import is_version_outdated, normalize_version_text, version_tuple

    assert normalize_version_text("v1.2.3") == "1.2.3"
    assert version_tuple("v0.1.2") == (0, 1, 2)
    assert is_version_outdated("0.1.2", "0.1.3") is True
    assert is_version_outdated("0.2.0", "0.1.9") is False
    assert is_version_outdated("0.1.2", "v0.1.2") is False


def test_tradingview_watchlist_id_from_url():
    from avanza_mcp.external.tradingview_data import tradingview_watchlist_id_from_input

    assert tradingview_watchlist_id_from_input("https://www.tradingview.com/watchlists/57177174/") == "57177174"
    assert tradingview_watchlist_id_from_input("57177174") == "57177174"
    assert tradingview_watchlist_id_from_input("") == ""


def test_github_latest_version_info_uses_release_then_tags(monkeypatch):
    from avanza_mcp.update_check import github_latest_version_info
    from urllib.error import HTTPError

    def fake_fetch_text_release(url, **kwargs):
        assert "releases/latest" in url
        return json.dumps({"tag_name": "v0.1.9", "html_url": "https://example/release"})

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_text", fake_fetch_text_release)
    release_info = github_latest_version_info("hamid-k/avanza-mcp")
    assert release_info["version"] == "0.1.9"
    assert release_info["source"] == "release"

    def fake_fetch_text_tags(url, **kwargs):
        if "releases/latest" in url:
            raise HTTPError(url, 404, "not found", hdrs=None, fp=io.BytesIO(b""))
        assert "tags" in url
        return json.dumps([{"name": "v0.2.0", "zipball_url": "https://example/tag"}])

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_text", fake_fetch_text_tags)
    tag_info = github_latest_version_info("hamid-k/avanza-mcp")
    assert tag_info["version"] == "0.2.0"
    assert tag_info["source"] == "tag"


def test_cmd_tui_reload_reexecs_current_command(monkeypatch):
    from avanza_mcp import cli as avanza_cli

    class FakeApp:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def run(self):
            return {"reload_tui": True}

    captured: dict[str, Any] = {}

    def fake_execv(executable, argv):
        captured["executable"] = executable
        captured["argv"] = list(argv)

    monkeypatch.setattr(avanza_cli, "AvanzaTradingTui", FakeApp)
    monkeypatch.setattr(avanza_cli.os, "execv", fake_execv)
    monkeypatch.setattr(avanza_cli.sys, "argv", ["avanza_cli.py", "tui", "--debug"])
    monkeypatch.setattr(avanza_cli.sys, "executable", "/usr/bin/python3")

    avanza_cli.cmd_tui(argparse.Namespace(debug=True, debug_profile_top=12))

    assert captured["executable"] == "/usr/bin/python3"
    assert captured["argv"] == ["/usr/bin/python3", "avanza_cli.py", "tui", "--debug"]


def test_cmd_tui_without_reload_does_not_reexec(monkeypatch):
    from avanza_mcp import cli as avanza_cli

    class FakeApp:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def run(self):
            return None

    called = {"execv": False}

    def fake_execv(_executable, _argv):
        called["execv"] = True

    monkeypatch.setattr(avanza_cli, "AvanzaTradingTui", FakeApp)
    monkeypatch.setattr(avanza_cli.os, "execv", fake_execv)

    avanza_cli.cmd_tui(argparse.Namespace(debug=False, debug_profile_top=25))

    assert called["execv"] is False


def test_connect_rejects_conflicting_auth_sources():
    args = argparse.Namespace(username="alice", onepassword_item="Avanza", onepassword_vault=None)
    with pytest.raises(ValueError, match="either --username or --onepassword-item"):
        connect(args)


def test_help_includes_examples_and_safety_notes(capsys):
    parser = build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["--help"])
    main_help = capsys.readouterr().out

    assert "Common examples:" in main_help
    assert "python avanza_cli.py tui" in main_help
    assert "Mutating commands dry-run unless you pass --confirm." in main_help

    with pytest.raises(SystemExit):
        parser.parse_args(["stoploss", "set", "--help"])
    stoploss_help = capsys.readouterr().out

    assert "Trigger types:" in stoploss_help
    assert "follow-upwards" in stoploss_help
    assert "Gliding sell stop-loss dry-run:" in stoploss_help
    assert "--trigger-value-type {SEK,%}" in stoploss_help


def test_stoploss_defaults_use_max_valid_until_and_order_valid_days():
    parser = build_parser()
    args = parser.parse_args(
        [
            "stoploss",
            "set",
            "--account-id",
            "acc-1",
            "--order-book-id",
            "ob-1",
            "--trigger-type",
            "follow-upwards",
            "--trigger-value",
            "5",
            "--order-price",
            "1",
            "--volume",
            "10",
        ]
    )

    assert STOPLOSS_ORDER_VALID_DAYS_DEFAULT == 1
    assert args.valid_until == max_valid_until_date()
    assert args.order_valid_days == STOPLOSS_ORDER_VALID_DAYS_DEFAULT

    _, _, preview = build_stop_loss_preview(vars(args))
    assert preview["stop_loss_trigger"]["valid_until"] == max_valid_until_date().isoformat()
    assert preview["stop_loss_order_event"]["valid_days"] == STOPLOSS_ORDER_VALID_DAYS_DEFAULT
    assert preview["stop_loss_order_event"]["derived_expiry_if_triggered_today"]


def test_stoploss_edit_parser_uses_order_valid_days_default():
    parser = build_parser()
    args = parser.parse_args(
        [
            "stoploss",
            "edit",
            "--stop-loss-id",
            "sl-1",
            "--account-id",
            "acc-1",
            "--order-book-id",
            "ob-1",
            "--trigger-type",
            "follow-upwards",
            "--trigger-value",
            "5",
            "--order-price",
            "1",
            "--volume",
            "10",
        ]
    )

    assert args.order_valid_days == STOPLOSS_ORDER_VALID_DAYS_DEFAULT


def test_tui_mounts_headless():
    from avanza_mcp.tui.app import AvanzaTradingTui

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.query_one("#login-screen").display is True
            assert app.query_one("#workspace").display is False
            assert app.title == f"Avanza-MCP v{APP_VERSION}"
            assert str(app.query_one("#login-title").render()) == "Avanza-MCP Trading Console"
            assert app.query_one("#onepassword-item") is not None
            assert app.query_one("#onepassword-vault") is not None
            assert isinstance(app.query_one("#onepassword-login"), Button)
            assert app.query_one("#account-row") is not None
            assert app.query_one("#metric-grid") is not None
            assert app.query_one("#clock-status") is not None
            assert app.query_one("#button-controls") is not None
            assert app.query_one("#reload-tui") is not None
            assert app.query_one("#update-status") is not None
            assert app.query_one("#toggle-controls") is not None
            assert app.query_one("#account-select") is not None
            assert app.query_one("#metric-total") is not None
            assert app.query_one("#metric-buying") is not None
            assert app.query_one("#metric-profit") is not None
            assert app.query_one("#metric-status") is not None
            assert app.query_one("#portfolio-table") is not None
            portfolio_table = app.query_one("#portfolio-table", DataTable)
            assert portfolio_table.cursor_type == "cell"
            portfolio_labels = [
                getattr(column.label, "plain", str(column.label))
                for column in portfolio_table.columns.values()
            ]
            assert portfolio_labels[:4] == ["Stock", "B", "S", "Order Book ID"]
            assert app.query_one("#active-trades-table") is not None
            assert app.query_one("#side-pane-resizer") is not None
            assert app.query_one("#order-modal").display is False
            assert app.query_one("#orders-overlay").display is False
            assert app.query_one("#transactions-overlay").display is False
            assert app.query_one("#tv-lists-overlay").display is False
            assert app.query_one("#open-tv-lists-overlay") is not None
            assert app.query_one("#tv-lists-select") is not None
            assert isinstance(app.query_one("#paper-mode-toggle"), Button)
            assert str(app.query_one("#paper-mode-label").render()) == "Paper"
            assert isinstance(app.query_one("#mcp-toggle"), Button)
            assert str(app.query_one("#mcp-label").render()) == "MCP"
            assert isinstance(app.query_one("#mcp-write-toggle"), Button)
            assert str(app.query_one("#mcp-write-label").render()) == "Live R/W"
            assert app.query_one("#mcp-log") is not None
            assert app.query_one("#order-ticket-resizer") is not None
            assert app.query_one("#stoploss-ticket-resizer") is not None
            assert app.query_one("#activity-resizer") is not None
            assert app.query_one("#order-valid-days", Input).value == str(STOPLOSS_ORDER_VALID_DAYS_DEFAULT)
            resizer = app.query_one("#pane-resizer")
            assert str(resizer.render()) == "─"
            assert app.query_one("#stoploss-table") is not None
            assert app.query_one("#stoploss-table", DataTable).cursor_type == "cell"
            assert app.query_one("#active-trades-table", DataTable).cursor_type == "cell"
            assert app.query_one("#stoploss-modal").display is False
            expected_valid_until = max_valid_until_date().isoformat()
            assert app.query_one("#valid-until", Input).value == expected_valid_until
            assert app.query_one("#regular-order-valid-until", Input).value == expected_valid_until
            app.apply_pane_weights(3, 2)
            assert app.positions_pane_weight == 3
            assert app.activity_pane_weight == 2

            class FakeMouse:
                def __init__(self, screen_y=0, screen_x=0):
                    self.screen_y = screen_y
                    self.screen_x = screen_x
                    self.y = screen_y
                    self.x = screen_x

                def stop(self):
                    pass

            resizer.on_mouse_down(FakeMouse(10))
            resizer.on_mouse_move(FakeMouse(12))
            assert app.positions_pane_weight == 3.2
            assert app.activity_pane_weight == 1.8
            resizer.on_mouse_up(FakeMouse(12))
            assert app.is_resizing_panes is False

            activity_resizer = app.query_one("#activity-resizer")
            activity_resizer.on_mouse_down(FakeMouse(20))
            activity_resizer.on_mouse_move(FakeMouse(22))
            assert app.activity_table_weight == 3.2
            assert app.activity_logs_weight == 1
            activity_resizer.on_mouse_up(FakeMouse(22))
            assert app.is_resizing_activity is False

            side_resizer = app.query_one("#side-pane-resizer")
            side_resizer.on_mouse_down(FakeMouse(screen_x=100))
            side_resizer.on_mouse_move(FakeMouse(screen_x=95))
            assert app.active_trades_width == 47
            side_resizer.on_mouse_up(FakeMouse(screen_x=95))
            assert app.is_resizing_side_pane is False

            ticket_resizer = app.query_one("#stoploss-ticket-resizer")
            ticket_resizer.on_mouse_down(FakeMouse(screen_x=100))
            ticket_resizer.on_mouse_move(FakeMouse(screen_x=90))
            assert app.ticket_pane_width == 74
            ticket_resizer.on_mouse_up(FakeMouse(screen_x=90))
            assert app.is_resizing_ticket_pane is False

    asyncio.run(run_app())


def test_tui_on_unmount_stops_timers(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeTimer:
        def __init__(self):
            self.stopped = False

        def stop(self):
            self.stopped = True

    app = AvanzaTradingTui()
    search_timer = FakeTimer()
    live_timer = FakeTimer()
    clock_timer = FakeTimer()
    app.order_search_timer = search_timer
    app.live_refresh_timer = live_timer
    app.clock_timer = clock_timer
    monkeypatch.setattr(app, "stop_mcp_bridge", lambda announce=True, wait=True: None)

    app.on_unmount()

    assert search_timer.stopped is True
    assert live_timer.stopped is True
    assert clock_timer.stopped is True
    assert app.order_search_timer is None
    assert app.live_refresh_timer is None
    assert app.clock_timer is None
    assert app.shutdown_event.is_set() is True


def test_tui_resize_flags_initialized():
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    assert app.is_resizing_side_pane is False
    assert app.is_resizing_ticket_pane is False
    assert app.resize_start_active_trades_width == app.active_trades_width
    assert app.resize_start_ticket_pane_width == app.ticket_pane_width


def test_tui_write_logs_tolerate_missing_widgets(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    monkeypatch.setattr(app, "query_one", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("missing")))

    app.write_log("hello")
    app.write_mcp_log("hello")


def test_tui_on_unmount_with_mcp_and_missing_log_widgets(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    monkeypatch.setattr("avanza_mcp.config.MCP_SESSION_FILE", tmp_path / "mcp-session.json")

    class FakeServer:
        def __init__(self):
            self.shutdown_called = False
            self.close_called = False

        def shutdown(self):
            self.shutdown_called = True

        def server_close(self):
            self.close_called = True

    class FakeThread:
        def is_alive(self):
            return False

    app = AvanzaTradingTui()
    server = FakeServer()
    app.mcp_server = server
    app.mcp_thread = FakeThread()
    app.mcp_token = "token"
    monkeypatch.setattr(app, "query_one", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("missing")))

    app.on_unmount()

    assert server.shutdown_called is True
    assert server.close_called is True
    assert app.mcp_server is None
    assert app.mcp_thread is None
    assert app.mcp_token is None


def test_tui_on_unmount_does_not_block_on_slow_mcp_shutdown(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    monkeypatch.setattr("avanza_mcp.config.MCP_SESSION_FILE", tmp_path / "mcp-session.json")

    shutdown_started = threading.Event()
    shutdown_release = threading.Event()
    close_called = threading.Event()

    class SlowServer:
        def shutdown(self):
            shutdown_started.set()
            shutdown_release.wait(timeout=5)

        def server_close(self):
            close_called.set()

    class FakeThread:
        def is_alive(self):
            return False

    app = AvanzaTradingTui()
    app.mcp_server = SlowServer()
    app.mcp_thread = FakeThread()
    app.mcp_token = "token"

    started = time.perf_counter()
    app.on_unmount()
    elapsed = time.perf_counter() - started

    assert elapsed < 0.3
    assert app.mcp_server is None
    assert app.mcp_thread is None
    assert app.mcp_token is None
    assert shutdown_started.wait(timeout=0.5)

    shutdown_release.set()
    assert close_called.wait(timeout=0.5)


def test_tui_mcp_health_restores_missing_session_file(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    monkeypatch.setattr("avanza_mcp.config.MCP_SESSION_FILE", tmp_path / "mcp-session.json")
    monkeypatch.setattr("secrets.token_urlsafe", lambda _n: "token")

    class FakeMcpServer:
        def __init__(self, server_address, _handler, _app, _token):
            self.server_address = ("127.0.0.1", 62001)

        def serve_forever(self):
            return

        def shutdown(self):
            return

        def server_close(self):
            return

    monkeypatch.setattr("avanza_mcp.mcp.server.AvanzaMcpHttpServer", FakeMcpServer)

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test():
            app.avanza = object()
            app.start_mcp_bridge()
            session_path = tmp_path / "mcp-session.json"
            assert session_path.exists()
            session_path.unlink()
            app.ensure_mcp_bridge_health()
            assert session_path.exists()
            app.stop_mcp_bridge()

    asyncio.run(run_app())


def test_tui_login_hides_credentials_and_shows_workspace(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    monkeypatch.setattr("avanza_mcp.config.MCP_SESSION_FILE", tmp_path / "mcp-session.json")
    monkeypatch.setattr("secrets.token_urlsafe", lambda _n: "token")

    class FakeMcpServer:
        def __init__(self, server_address, _handler, _app, _token):
            self.server_address = ("127.0.0.1", 62002)

        def serve_forever(self):
            return

        def shutdown(self):
            return

        def server_close(self):
            return

    monkeypatch.setattr("avanza_mcp.mcp.server.AvanzaMcpHttpServer", FakeMcpServer)

    class FakeAvanza:
        def __init__(self, credentials):
            self.credentials = credentials

        def get_overview(self):
            return {
                "accounts": [
                    {
                        "id": "acc-1",
                        "name": {"defaultName": "ISK", "userDefinedName": "Small"},
                        "type": "ISK",
                        "totalValue": {"value": 1000, "unit": "SEK"},
                        "buyingPower": {"value": 250, "unit": "SEK"},
                        "profit": {
                            "absolute": {"value": 0, "unit": "SEK"},
                            "relative": {"value": 0, "unit": "%"},
                        },
                        "performance": {
                            "ONE_DAY": {"absolute": {"value": 0, "unit": "SEK"}, "relative": {"value": 0, "unit": "%"}},
                            "ONE_WEEK": {"absolute": {"value": 0, "unit": "SEK"}, "relative": {"value": 0, "unit": "%"}},
                            "ONE_MONTH": {"absolute": {"value": 0, "unit": "SEK"}, "relative": {"value": 0, "unit": "%"}},
                            "ONE_YEAR": {"absolute": {"value": 0, "unit": "SEK"}, "relative": {"value": 0, "unit": "%"}},
                            "SINCE_START": {"absolute": {"value": 0, "unit": "SEK"}, "relative": {"value": 0, "unit": "%"}},
                        },
                        "status": "ACTIVE",
                    },
                    {
                        "id": "acc-2",
                        "name": {"defaultName": "ISK", "userDefinedName": "Trading"},
                        "type": "ISK",
                        "totalValue": {"value": 5000, "unit": "SEK"},
                        "buyingPower": {"value": 750, "unit": "SEK"},
                        "profit": {
                            "absolute": {"value": 100, "unit": "SEK"},
                            "relative": {"value": 2, "unit": "%"},
                        },
                        "performance": {
                            "ONE_DAY": {"absolute": {"value": 10, "unit": "SEK"}, "relative": {"value": 0.2, "unit": "%"}},
                            "ONE_WEEK": {"absolute": {"value": 20, "unit": "SEK"}, "relative": {"value": 0.4, "unit": "%"}},
                            "ONE_MONTH": {"absolute": {"value": 30, "unit": "SEK"}, "relative": {"value": 0.6, "unit": "%"}},
                            "ONE_YEAR": {"absolute": {"value": 40, "unit": "SEK"}, "relative": {"value": 0.8, "unit": "%"}},
                            "SINCE_START": {"absolute": {"value": 90, "unit": "SEK"}, "relative": {"value": 1.8, "unit": "%"}},
                        },
                        "status": "ACTIVE",
                    }
                ]
            }

        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": "pos-1",
                        "account": {"id": "acc-2"},
                        "instrument": {
                            "name": "Example AB",
                            "orderbook": {"id": "ob-1"},
                        },
                        "volume": {"value": 25, "unit": "st"},
                        "value": {"value": 1000, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 40, "unit": "SEK"},
                        "acquiredValue": {"value": 900, "unit": "SEK"},
                        "lastTradingDayPerformance": {
                            "relative": {"value": 1, "unit": "%"},
                            "absolute": {"value": 10, "unit": "SEK"},
                        },
                        "lastTradingWeekPerformance": {
                            "relative": {"value": 2, "unit": "%"},
                            "absolute": {"value": 20, "unit": "SEK"},
                        },
                        "lastTradingMonthPerformance": {
                            "relative": {"value": 3, "unit": "%"},
                            "absolute": {"value": 30, "unit": "SEK"},
                        },
                        "lastTradingYearPerformance": {
                            "relative": {"value": 4, "unit": "%"},
                            "absolute": {"value": 40, "unit": "SEK"},
                        },
                    }
                ],
                "withoutOrderbook": [],
                "cashPositions": [],
            }

        def get_all_stop_losses(self):
            return []

        def get_orders(self):
            return []

        def search_for_stock(self, query, limit):
            return [
                {
                    "name": "NewCo AB",
                    "tickerSymbol": "NEW",
                    "id": "ob-2",
                    "isin": "SE0000000002",
                    "currency": "SEK",
                }
            ]

        def get_market_data(self, order_book_id):
            return {"quote": {"last": 41.5, "changePercent": 1.2}}

        def edit_order(self, order_id, account_id, price, valid_until, volume):
            return {
                "orderRequestStatus": "SUCCESS",
                "orderId": order_id,
                "accountId": account_id,
                "price": price,
                "validUntil": valid_until.isoformat(),
                "volume": volume,
            }

        def place_stop_loss_order(self, parent_stop_loss_id, account_id, order_book_id, stop_loss_trigger, stop_loss_order_event):
            return {
                "status": "SUCCESS",
                "stoplossOrderId": "sl-new",
                "accountId": account_id,
                "orderBookId": order_book_id,
            }

        def delete_stop_loss_order(self, account_id, stop_loss_id):
            return {"deleted": True, "account_id": account_id, "stop_loss_id": stop_loss_id}

        def get_transactions_details(
            self,
            transaction_details_types=None,
            transactions_from=None,
            transactions_to=None,
            isin=None,
            max_elements=1000,
        ):
            _ = (transaction_details_types, transactions_from, transactions_to, isin, max_elements)
            return {
                "firstTransactionDate": "2024-01-01",
                "transactions": [
                    {
                        "tradeDate": "2026-04-30",
                        "account": {"id": "acc-2", "name": "Trading"},
                        "instrumentName": "Example AB",
                        "type": "BUY",
                        "volume": {"value": 10, "unit": "st"},
                        "priceInTransactionCurrency": {"value": 100, "unit": "SEK"},
                        "amount": {"value": 1000, "unit": "SEK"},
                        "commission": {"value": 1, "unit": "SEK"},
                        "result": {"value": 5, "unit": "SEK"},
                        "isin": "SE0000000001",
                        "description": "Filled order",
                    },
                    {
                        "tradeDate": "2026-04-29",
                        "account": {"id": "acc-2", "name": "Trading"},
                        "instrumentName": "Dividend Item",
                        "type": "DIVIDEND",
                        "amount": {"value": 25, "unit": "SEK"},
                        "isin": "SE0000000001",
                        "description": "Dividend",
                    },
                    {
                        "tradeDate": "2026-04-28",
                        "account": {"id": "acc-1", "name": "Main"},
                        "instrumentName": "Foreign Account AB",
                        "type": "BUY",
                        "volume": {"value": 3, "unit": "st"},
                        "priceInTransactionCurrency": {"value": 50, "unit": "SEK"},
                        "amount": {"value": 150, "unit": "SEK"},
                        "description": "Foreign account order",
                    },
                ],
            }

    monkeypatch.setattr("avanza_mcp.core.login.Avanza", FakeAvanza)

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            app.query_one("#username").value = "alice"
            app.query_one("#password").value = "secret-password"
            app.query_one("#totp").value = "123456"

            app.handle_login()
            await pilot.pause()

            assert app.query_one("#login-screen").display is False
            assert app.query_one("#workspace").display is True
            assert app.query_one("#password").value == ""
            assert app.query_one("#totp").value == ""
            assert app.selected_account_id == "acc-2"
            total_metric = str(app.query_one("#metric-total").render())
            profit_label = str(app.query_one("#profit-cycle", Button).label)
            profit_metric = str(app.query_one("#metric-profit-value").render())
            assert "5,000" in total_metric or "5000" in total_metric
            assert "1D P/L" in profit_label
            assert "+10.00 SEK" in profit_metric
            app.cycle_profit_metric()
            assert "1W P/L" in str(app.query_one("#profit-cycle", Button).label)
            assert "+20.00 SEK" in str(app.query_one("#metric-profit-value").render())
            app.cycle_profit_metric()
            assert "1M P/L" in str(app.query_one("#profit-cycle", Button).label)
            assert "+30.00 SEK" in str(app.query_one("#metric-profit-value").render())
            app.cycle_profit_metric()
            assert "1Y P/L" in str(app.query_one("#profit-cycle", Button).label)
            assert "+40.00 SEK" in str(app.query_one("#metric-profit-value").render())
            app.cycle_profit_metric()
            assert "Since Start P/L" in str(app.query_one("#profit-cycle", Button).label)
            assert "+90.00 SEK" in str(app.query_one("#metric-profit-value").render())
            app.cycle_profit_metric()
            assert "Unrealized P/L" in str(app.query_one("#profit-cycle", Button).label)
            assert "+100.00 SEK" in str(app.query_one("#metric-profit-value").render())
            assert app.query_one("#account-select").value == "acc-2"
            assert app.query_one("#instrument-select").value == "ob-1"
            assert app.holding_volumes_by_order_book == {"ob-1": "25"}
            assert app.live_refresh_timer is not None
            assert app.paper_mode_enabled is True
            assert app.execute_mcp_tool("avanza_status", {})["read_write"] is False
            assert app.execute_mcp_tool("avanza_status", {})["app_version"] == APP_VERSION
            accounts = app.execute_mcp_tool("avanza_accounts", {})
            assert accounts[1]["Name"] == "Trading"
            transactions = app.execute_mcp_tool("avanza_transactions", {"account_id": "acc-2"})
            assert transactions["first_available_date"] == "2024-01-01"
            assert len(transactions["transactions"]) == 1
            assert transactions["transactions"][0]["Type"] == "BUY"
            raw_transactions = app.execute_mcp_tool(
                "avanza_transactions", {"account_id": "acc-2", "include_raw": True}
            )
            assert raw_transactions["raw_payload"]["firstTransactionDate"] == "2024-01-01"
            assert raw_transactions["raw_payload"]["transactions"][0]["description"] == "Filled order"
            assert len(raw_transactions["raw_payload"]["transactions"]) == 1
            assert raw_transactions["raw_scope"] == {
                "account_id": "acc-2",
                "exact_account_scope": True,
                "source_rows": 3,
                "returned_rows": 1,
                "foreign_rows_filtered": 1,
                "unidentified_rows_filtered": 0,
                "out_of_range_rows_filtered": 0,
                "unparseable_date_rows_filtered": 0,
            }
            assert "raw_payload" not in transactions
            open_orders = app.execute_mcp_tool("avanza_open_orders", {"account_id": "acc-2"})
            assert open_orders["orders"] == []
            ongoing_orders = app.execute_mcp_tool("avanza_ongoing_orders", {"account_id": "acc-2"})
            assert ongoing_orders["open_orders"] == []
            assert ongoing_orders["stoplosses"] == []
            transactions_all_types = app.execute_mcp_tool(
                "avanza_transactions",
                {"account_id": "acc-2", "types": ["BUY", "DIVIDEND"], "executed_only": False},
            )
            assert len(transactions_all_types["transactions"]) == 2
            portfolio = app.execute_mcp_tool("avanza_portfolio", {})
            assert portfolio["positions"][0]["Real-time"] == "Unknown"
            dry_run = app.execute_mcp_tool(
                "avanza_stoploss_set",
                {
                    "account_id": "acc-2",
                    "order_book_id": "ob-1",
                    "trigger_value": 5,
                    "trigger_value_type": "%",
                    "valid_until": TEST_VALID_UNTIL,
                    "order_price": 1,
                    "order_price_type": "%",
                    "volume": 10,
                    "strategy_intent": "PROFIT_PROTECTION",
                    "strategy_reason": "Paper test protection row.",
                },
            )
            assert dry_run["dry_run"] is True
            assert dry_run["request"]["stop_loss_order_event"]["valid_days"] == 1
            snapshot = app.execute_mcp_tool("avanza_live_snapshot", {})
            assert snapshot["poll_interval_seconds"] == 5.0
            assert snapshot["portfolio"]["positions"][0]["Stock"] == "Example AB"
            assert snapshot["realtime_quotes"][0]["order_book_id"] == "ob-1"
            quotes = app.execute_mcp_tool("avanza_realtime_quotes", {})
            assert quotes["poll_interval_seconds"] == 5.0
            assert quotes["quotes"][0]["last"] == 41.5
            paper_order = app.execute_mcp_tool(
                "avanza_paper_stoploss_set",
                {
                    "account_id": "acc-2",
                    "order_book_id": "ob-1",
                    "instrument": "Example AB",
                    "trigger_value": 5,
                    "trigger_value_type": "%",
                    "valid_until": TEST_VALID_UNTIL,
                    "order_price": 1,
                    "order_price_type": "%",
                    "volume": 10,
                    "strategy_intent": "PROFIT_PROTECTION",
                    "strategy_reason": "Paper test protection row.",
                },
            )
            assert paper_order["paper"] is True
            assert paper_order["order"]["status"] == "ACTIVE"
            active_table = app.query_one("#active-trades-table", DataTable)
            assert active_table.row_count == 1
            paper_orders = app.execute_mcp_tool("avanza_paper_orders", {"active_only": True})
            assert len(paper_orders["orders"]) == 1
            cancelled = app.execute_mcp_tool("avanza_paper_cancel", {"paper_order_id": paper_order["order"]["id"]})
            assert cancelled["order"]["status"] == "CANCELLED"
            app.query_one("#valid-until").value = TEST_VALID_UNTIL
            app.query_one("#trigger-value").value = "5"
            app.query_one("#order-price").value = "1"
            app.query_one("#volume").value = "10"
            app.query_one("#strategy-intent", Select).value = "PROFIT_PROTECTION"
            app.query_one("#strategy-reason", Input).value = "Paper test protection row."
            app.handle_place_live()
            assert len(app.execute_mcp_tool("avanza_paper_orders", {"active_only": True})["orders"]) == 1
            app.query_one("#regular-order-valid-until").value = TEST_VALID_UNTIL
            app.query_one("#regular-order-price").value = "100"
            app.query_one("#regular-order-volume").value = "3"
            app.query_one("#order-search").value = "new"
            app.handle_order_search_from_timer()
            assert app.query_one("#order-instrument-select").value == "ob-2"
            assert "result" in str(app.query_one("#order-search-status").render())
            app.handle_order_place_live()
            paper_after_order = app.execute_mcp_tool("avanza_paper_orders", {"active_only": True})["orders"]
            assert any(order["kind"] == "Order" and order["instrument"] == "NewCo AB" for order in paper_after_order)
            paper_regular = app.execute_mcp_tool(
                "avanza_paper_order_set",
                {
                    "account_id": "acc-2",
                    "order_book_id": "ob-1",
                    "instrument": "Example AB",
                    "order_type": "buy",
                    "price": 99,
                    "valid_until": TEST_VALID_UNTIL,
                    "volume": 2,
                    "condition": "normal",
                },
            )
            assert paper_regular["order"]["kind"] == "Order"
            cancel_target = app.paper_cancel_target(paper_regular["order"])
            app.open_cancel_modal(cancel_target)
            assert app.query_one("#cancel-modal").display is True
            app.handle_cancel_review()
            app.handle_cancel_confirm()
            cancelled_regular = app.execute_mcp_tool("avanza_paper_orders", {"active_only": False})["orders"]
            assert any(
                order["id"] == paper_regular["order"]["id"] and order["status"] == "CANCELLED"
                for order in cancelled_regular
            )
            with pytest.raises(PermissionError):
                app.execute_mcp_tool(
                    "avanza_stoploss_delete",
                    {"account_id": "acc-2", "stop_loss_id": "sl-1", "confirm": True},
                )
            with pytest.raises(PermissionError):
                app.execute_mcp_tool(
                    "avanza_order_edit",
                    {
                        "account_id": "acc-2",
                        "order_id": "ord-1",
                        "price": 101,
                        "valid_until": TEST_VALID_UNTIL,
                        "volume": 2,
                        "confirm": True,
                    },
                )
            app.mcp_write_enabled = True
            app.execute_mcp_tool("avanza_live_session_authorize", {"acknowledge": True, "reason": "unit test"})
            app.paper_mode_enabled = False
            with pytest.raises(ValueError, match="strategy_intent is required"):
                app.execute_mcp_tool(
                    "avanza_stoploss_delete",
                    {"account_id": "acc-2", "stop_loss_id": "sl-1", "confirm": True},
                )
            order_edit = app.execute_mcp_tool(
                "avanza_order_edit",
                {
                    "account_id": "acc-2",
                    "order_id": "ord-1",
                    "price": 101,
                    "valid_until": TEST_VALID_UNTIL,
                    "volume": 2,
                    "confirm": True,
                },
            )
            assert order_edit["dry_run"] is False
            assert order_edit["result"]["orderRequestStatus"] == "SUCCESS"
            stoploss_edit_dry = app.execute_mcp_tool(
                "avanza_stoploss_edit",
                {
                    "account_id": "acc-2",
                    "stop_loss_id": "sl-1",
                    "order_book_id": "ob-1",
                    "trigger_type": "follow-upwards",
                    "trigger_value": 5,
                    "trigger_value_type": "%",
                    "valid_until": TEST_VALID_UNTIL,
                    "order_type": "sell",
                    "order_price": 1,
                    "order_price_type": "%",
                    "volume": 10,
                },
            )
            assert stoploss_edit_dry["dry_run"] is True
            assert stoploss_edit_dry["request"]["replacement"]["stop_loss_order_event"]["valid_days"] == 1
            open_order_edit_dry = app.execute_mcp_tool(
                "avanza_open_order_edit",
                {
                    "account_id": "acc-2",
                    "order_id": "ord-1",
                    "price": 101,
                    "valid_until": TEST_VALID_UNTIL,
                    "volume": 2,
                },
            )
            assert open_order_edit_dry["dry_run"] is True
            open_order_cancel_dry = app.execute_mcp_tool(
                "avanza_open_order_cancel",
                {"account_id": "acc-2", "order_id": "ord-1"},
            )
            assert open_order_cancel_dry["dry_run"] is True
            stoploss_edit = app.execute_mcp_tool(
                "avanza_stoploss_edit",
                {
                    "account_id": "acc-2",
                    "stop_loss_id": "sl-1",
                    "order_book_id": "ob-1",
                    "trigger_type": "follow-upwards",
                    "trigger_value": 5,
                    "trigger_value_type": "%",
                    "valid_until": TEST_VALID_UNTIL,
                    "order_type": "sell",
                    "order_price": 1,
                    "order_price_type": "%",
                    "volume": 10,
                    "strategy_intent": "TACTICAL_HARVEST",
                    "strategy_reason": "Unit-test tactical protection edit.",
                    "confirm": True,
                },
            )
            assert stoploss_edit["dry_run"] is False
            assert stoploss_edit["result"]["place"]["stoplossOrderId"] == "sl-new"
            stoploss_replace_alias = app.execute_mcp_tool(
                "avanza_stoploss_replace",
                {
                    "account_id": "acc-2",
                    "stop_loss_id": "sl-1",
                    "order_book_id": "ob-1",
                    "trigger_type": "follow-upwards",
                    "trigger_value": 5,
                    "trigger_value_type": "%",
                    "valid_until": TEST_VALID_UNTIL,
                    "order_type": "sell",
                    "order_price": 1,
                    "order_price_type": "%",
                    "volume": 10,
                },
            )
            assert stoploss_replace_alias["dry_run"] is True
            assert "deprecated" in stoploss_replace_alias.get("warning", "").lower()
            app.start_mcp_bridge()
            session = load_mcp_session(tmp_path / "mcp-session.json")
            assert session["url"] == "http://127.0.0.1:62002"
            assert session["token"] == "token"
            assert app.mcp_status_payload()["enabled"] is True
            app.stop_mcp_bridge()

    asyncio.run(run_app())


def test_tui_login_shows_progress_while_authenticating(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class SlowAvanza:
        def __init__(self, _credentials):
            time.sleep(0.15)

        def get_overview(self):
            return {
                "accounts": [
                    {
                        "id": "acc-1",
                        "name": {"defaultName": "ISK"},
                        "type": "ISK",
                        "totalValue": {"value": 100, "unit": "SEK"},
                        "buyingPower": {"value": 10, "unit": "SEK"},
                        "status": "ACTIVE",
                    }
                ]
            }

        def get_accounts_positions(self):
            return {"withOrderbook": [], "withoutOrderbook": [], "cashPositions": []}

        def get_all_stop_losses(self):
            return []

        def get_orders(self):
            return []

    monkeypatch.setattr("avanza_mcp.core.login.Avanza", SlowAvanza)

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            app.query_one("#username").value = "alice"
            app.query_one("#password").value = "secret"
            app.query_one("#totp").value = "123456"
            app.handle_login()
            await pilot.pause()
            if app.login_busy:
                assert app.query_one("#login-progress").display is True
                assert app.query_one("#login", Button).disabled is True

            for _ in range(40):
                await pilot.pause(0.05)
                if app.query_one("#workspace").display is True:
                    break

            for _ in range(10):
                await pilot.pause(0.02)
                if not app.login_busy:
                    break

            assert app.query_one("#workspace").display is True
            assert app.query_one("#login-screen").display is False

    asyncio.run(run_app())


def test_mcp_stoploss_snapshots_include_stop_loss_id_and_order_book_id():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_all_stop_losses(self):
            return [
                {
                    "id": "A2^1776317962417^627705",
                    "status": "ACTIVE",
                    "account": {"id": "acc-1", "name": "Trading"},
                    "orderbook": {"id": "369636", "name": "Broadcom"},
                    "trigger": {
                        "type": "FOLLOW_UPWARDS",
                        "value": 12,
                        "valueType": "PERCENTAGE",
                        "validUntil": "2026-07-28",
                    },
                    "order": {"type": "SELL", "volume": 4, "price": 99, "priceType": "PERCENTAGE"},
                }
            ]

        def get_orders(self):
            return []

        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": "pos-1",
                        "account": {"id": "acc-1"},
                        "instrument": {"name": "Broadcom", "orderbook": {"id": "369636", "quote": {"isRealTime": True}}},
                        "volume": {"value": 4, "unit": "st"},
                        "value": {"value": 800, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 180, "unit": "SEK"},
                        "acquiredValue": {"value": 720, "unit": "SEK"},
                        "lastTradingDayPerformance": {
                            "relative": {"value": 1.0, "unit": "%"},
                            "absolute": {"value": 8, "unit": "SEK"},
                        },
                    }
                ],
                "withoutOrderbook": [],
                "cashPositions": [],
            }

        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 200, "changePercent": 1.0}}

    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, FakeAvanza())
    session.account_snapshots["acc-1"].stoploss_refreshed_at = None

    stoplosses = app.execute_mcp_tool("avanza_stoplosses", {"account_id": "acc-1"})
    assert stoplosses["stoplosses"]
    first = stoplosses["stoplosses"][0]
    assert first["Stop Loss ID"] == "A2^1776317962417^627705"
    assert first["Order Book ID"] == "369636"
    assert first["Stock"] == "Broadcom"

    ongoing = app.execute_mcp_tool("avanza_ongoing_orders", {"account_id": "acc-1"})
    assert ongoing["stoplosses"]
    ongoing_first = ongoing["stoplosses"][0]
    assert ongoing_first["Stop Loss ID"] == "A2^1776317962417^627705"
    assert ongoing_first["Order Book ID"] == "369636"

    snapshot = app.execute_mcp_tool("avanza_live_snapshot", {"account_id": "acc-1"})
    snapshot_first = snapshot["stoplosses"]["stoplosses"][0]
    assert snapshot_first["Stop Loss ID"] == "A2^1776317962417^627705"
    assert snapshot_first["Order Book ID"] == "369636"


def test_mcp_live_stoploss_rejects_foreign_order_valid_days_above_one():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _order_book_id):
            return {
                "orderbookId": "4478",
                "quote": {"last": 198.5, "buy": 198.4, "sell": 198.6, "currency": "USD"},
                "marketPlaceName": "NASDAQ",
                "countryCode": "US",
                "instrumentType": "stock",
                "name": "NVIDIA (NVDA)",
            }

        def search_for_stock(self, _query, _limit):
            return {
                "stocks": [
                    {
                        "id": "4478",
                        "name": "NVIDIA (NVDA)",
                        "tickerSymbol": "NVDA",
                        "marketPlaceName": "NASDAQ",
                        "countryCode": "US",
                        "currency": "USD",
                        "instrumentType": "stock",
                    }
                ]
            }

        def place_stop_loss_order(self, **_kwargs):
            raise AssertionError("Live placement must be blocked by order_valid_days safety guard.")

    app = AvanzaTradingTui()
    register_synthetic_tenant(app, FakeAvanza())
    app.mcp_write_enabled = True
    app.execute_mcp_tool("avanza_live_session_authorize", {"acknowledge": True, "reason": "unit test"})
    app.paper_mode_enabled = False

    dry_run = app.execute_mcp_tool(
        "avanza_stoploss_set",
        {
            "account_id": "acc-1",
            "order_book_id": "4478",
            "trigger_value": 5,
            "order_price": 1,
            "volume": 2,
            "order_valid_days": 3,
        },
    )
    assert dry_run["dry_run"] is True
    assert any("order_valid_days=3" in warning for warning in dry_run.get("warnings", []))

    with pytest.raises(ValueError, match="order_valid_days=3"):
        app.execute_mcp_tool(
            "avanza_stoploss_set",
            {
                "account_id": "acc-1",
                "order_book_id": "4478",
                "trigger_value": 5,
                "order_price": 1,
                "volume": 2,
                "order_valid_days": 3,
                "confirm": True,
            },
        )


def test_open_order_items_infers_side_from_buy_sell_buckets():
    from avanza_mcp.rendering import open_order_items, open_order_side_value

    payload = {
        "buyOrders": [
            {
                "orderId": "ord-buy-1",
                "status": "PENDING",
                "orderbook": {"id": "111", "name": "Alpha"},
                "volume": 3,
                "price": 99.5,
                "validUntil": TEST_VALID_UNTIL,
                "account": {"id": "acc-1", "name": "Main"},
            }
        ],
        "sellOrders": [
            {
                "id": "ord-sell-1",
                "status": "PENDING",
                "orderbook": {"id": "222", "name": "Beta"},
                "volume": 2,
                "price": 120.0,
                "validUntil": TEST_VALID_UNTIL,
                "account": {"id": "acc-1", "name": "Main"},
            }
        ],
    }
    items = open_order_items(payload)
    assert len(items) == 2
    sides = {str(item.get("orderId") or item.get("id")): open_order_side_value(item) for item in items}
    assert sides["ord-buy-1"] == "BUY"
    assert sides["ord-sell-1"] == "SELL"


def test_mcp_open_orders_include_ids_side_and_raw_shapes():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_orders(self):
            return {
                "buyOrders": [
                    {
                        "orderId": "ord-buy-1",
                        "status": "PENDING",
                        "orderbook": {"id": "111", "name": "Alpha"},
                        "volume": 3,
                        "price": 99.5,
                        "validUntil": TEST_VALID_UNTIL,
                        "account": {"id": "acc-1", "name": "Main"},
                    }
                ],
                "sellOrders": [
                    {
                        "id": "ord-sell-1",
                        "status": "PENDING",
                        "orderbook": {"id": "222", "name": "Beta"},
                        "volume": 2,
                        "price": 120.0,
                        "validUntil": "2026-05-29",
                        "account": {"id": "acc-1", "name": "Main"},
                    }
                ],
            }

        def get_accounts_positions(self):
            return {"withOrderbook": [], "withoutOrderbook": [], "cashPositions": []}

        def get_all_stop_losses(self):
            return []

        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 100, "changePercent": 0.1}}

    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, FakeAvanza())
    session.account_snapshots["acc-1"].open_orders_refreshed_at = None

    open_orders = app.execute_mcp_tool("avanza_open_orders", {"account_id": "acc-1"})
    assert len(open_orders["orders"]) == 2
    first = open_orders["orders"][0]
    required = {
        "Order ID",
        "Account ID",
        "Account Name",
        "Order Book ID",
        "Stock",
        "Side",
        "Volume",
        "Price",
        "Valid Until",
        "Status",
        "order_id",
        "order_book_id",
        "account_id",
    }
    assert required.issubset(set(first.keys()))
    ids = {row["Order ID"]: row for row in open_orders["orders"]}
    assert ids["ord-buy-1"]["Side"] == "BUY"
    assert ids["ord-buy-1"]["Order Book ID"] == "111"
    assert ids["ord-buy-1"]["order_id"] == "ord-buy-1"
    assert ids["ord-sell-1"]["Side"] == "SELL"
    assert ids["ord-sell-1"]["Order Book ID"] == "222"

    compact_raw_snapshot = app.execute_mcp_tool("avanza_open_orders_raw", {"account_id": "acc-1"})
    assert "raw" not in compact_raw_snapshot
    raw_snapshot = app.execute_mcp_tool("avanza_open_orders_raw", {"account_id": "acc-1", "include_raw": True})
    assert "raw" in raw_snapshot
    assert "buyOrders" in raw_snapshot["raw"]

    live = app.execute_mcp_tool("avanza_live_snapshot", {"account_id": "acc-1"})
    live_ids = {row["Order ID"]: row for row in live["open_orders"]["orders"]}
    assert live_ids["ord-buy-1"]["Side"] == "BUY"
    assert live_ids["ord-sell-1"]["Side"] == "SELL"


@pytest.mark.parametrize(("amount", "currency", "expected"), [
    (20, None, "SEK"),
    (20, "EUR", "EUR"),
    ({"value": 20, "unit": "USD"}, None, "USD"),
    ({"value": 20, "unit": "USD"}, "EUR", None),
])
def test_fund_order_currency_falls_back_to_orderbook(amount, currency, expected):
    from avanza_mcp.rendering import fund_order_items

    fund = {"accountId": "acc-1", "orderbook": {"id": "fund", "currency": "SEK"},
            "amount": amount, "currency": currency}
    row, = fund_order_items({"fundOrders": [fund]}, account_id="acc-1")
    assert row["amount"] == 20 and row["currency"] == expected


def test_fund_orders_keep_nested_scope_and_filters_across_fresh_cached_and_live_reads(monkeypatch):
    from copy import deepcopy
    from avanza_mcp.tui.app import AvanzaTradingTui

    monkeypatch.setattr("avanza_mcp.core.snapshots.ACCOUNT_READ_CACHE_SECONDS", 3600)
    fund = {"id": "fund-ticket", "orderBookId": "fund-book", "fundName": "Synthetic Fund",
            "state": "PENDING", "orderType": "BUY", "amount": {"value": 20, "unit": "SEK"}}
    payload = {"accounts": [
        {"account": {"id": "acc-1"}, "orders": [], "fundOrders": [fund]},
        {"id": "acc-2", "orders": [], "fund_orders": []},
    ]}

    class Broker:
        reads = 0

        def get_orders(self):
            self.reads += 1
            return deepcopy(payload)

        def get_accounts_positions(self):
            return {"withOrderbook": [], "withoutOrderbook": []}

        def get_all_stop_losses(self):
            return []

    app = AvanzaTradingTui()
    broker = Broker()
    register_synthetic_tenant(app, broker, accounts=[{"id": "acc-1"}, {"id": "acc-2"}])
    for account, count in (("acc-1", 1), ("acc-2", 0)):
        query = {"account_id": account}
        fresh = app.execute_mcp_tool("avanza_open_orders", {**query, "refresh": True})
        reads = broker.reads
        cached = app.execute_mcp_tool("avanza_open_orders", query)
        live = app.execute_mcp_tool("avanza_live_snapshot", query)["open_orders"]
        assert broker.reads == reads
        assert fresh == cached == live
        assert "raw" not in fresh
        assert fresh["orders"] == []
        assert fresh["fund_orders_available"] is True and fresh["fund_order_count"] == count
        if count:
            row, = fresh["fund_orders"]
            assert (row["account_id"], row["order_id"], row["status"], row["side"]) == (
                "acc-1", "fund-ticket", "PENDING", "BUY")
            assert row["amount"] == 20 and row["currency"] == "SEK"
        else:
            assert fresh["fund_orders"] == []

    for filters, count in (({"side": "SELL"}, 0), ({"status": "FAILED"}, 0),
                           ({"instrument_name": "other"}, 0), ({"orderbook_id": "unrelated"}, 0),
                           ({"instrument_name": "synthetic", "side": "buy", "status": "pending"}, 1)):
        result = app.execute_mcp_tool("avanza_open_orders", {"account_id": "acc-1", **filters})
        assert result["fund_order_count"] == count
    raw = app.execute_mcp_tool("avanza_open_orders_raw", {"account_id": "acc-2", "include_raw": True})
    assert raw["fund_orders"] == [] and raw["raw_scope"] == "TENANT_LOGIN"
    assert raw["raw"] == payload and "accountId" not in raw["raw"]["accounts"][0]["fundOrders"][0]


@pytest.mark.parametrize("orders,filters", [
    ({"orders": []}, {}),
    ({"accounts": [{"id": "acc-2", "fundOrders": []}]}, {}),
    ({"fundOrders": [{"accountId": "acc-1", "side": "BUY"}]}, {"status": "PENDING"}),
    ({"fundOrders": [{"accountId": "acc-1", "status": "OPEN"}]}, {"side": "SELL"}),
    ({"fundOrders": [{"accountId": "acc-1", "type": "BUY", "side": "SELL"}]}, {"side": "SELL"}),
    ({"fundOrders": [{"accountId": "acc-1", "instrument": {"id": "not-a-book"}}]}, {"orderbook_id": "B"}),
    ({"fundOrders": [{"id": "conflict", "accountId": "acc-1", "side": side} for side in ("BUY", "SELL")]}, {"side": "BUY"}),
])
def test_unverified_fund_scope_or_filter_is_not_zero(orders, filters):
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    register_synthetic_tenant(app, SimpleNamespace(get_orders=lambda: orders))
    read = app.execute_mcp_tool("avanza_open_orders", {"account_id": "acc-1", "refresh": True, **filters})
    assert read["fund_orders_available"] is False
    assert read["fund_orders"] is None and read["fund_order_count"] is None


@pytest.mark.parametrize("orders", [
    {"fundOrders": [{"id": "unattributed"}]},
    {"accounts": [{"id": "acc-1", "fundOrders": [{"accountId": "acc-2"}]}]},
])
def test_unknown_or_conflicting_fund_ownership_invalidates_login_cache(orders):
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    broker = SimpleNamespace(get_orders=lambda: orders)
    session = register_synthetic_tenant(app, broker, accounts=[{"id": "acc-1"}, {"id": "acc-2"}])
    stamps = [s.open_orders_last_success_at for s in session.account_snapshots.values()]
    for account in ("acc-1", "acc-2"):
        with pytest.raises(RuntimeError, match="account identity"):
            app.open_orders_snapshot(broker, account, refresh=account == "acc-1")
    assert all(s.open_orders_refreshed_at is None for s in session.account_snapshots.values())
    assert stamps == [s.open_orders_last_success_at for s in session.account_snapshots.values()]


@pytest.mark.parametrize("partial", [
    {"orders": [], "fundOrders": [], "hasMore": True},
    {"accounts": [{"id": "acc-1", "orders": [], "fundOrders": [], "nextCursor": "more"}]},
])
def test_live_snapshot_failed_refresh_rejects_previous_empty_order_cache(partial):
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    broker = SimpleNamespace(
        get_orders=lambda: {"orders": [], "fundOrders": []}, get_all_stop_losses=lambda: [],
        get_accounts_positions=lambda: {"withOrderbook": [], "withoutOrderbook": []},
    )
    register_synthetic_tenant(app, broker)
    args = {"account_id": "acc-1", "refresh": True}
    assert app.execute_mcp_tool("avanza_live_snapshot", args)["open_orders"]["fund_order_count"] == 0
    broker.get_orders = lambda: partial
    with pytest.raises(RuntimeError, match="partial"):
        app.execute_mcp_tool("avanza_live_snapshot", args)
    with pytest.raises(RuntimeError, match="partial"):
        app.execute_mcp_tool("avanza_open_orders", {"account_id": "acc-1"})


def test_mcp_capabilities_and_live_session_authorization():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_overview(self):
            return {
                "accounts": [
                    {
                        "id": "acc-1",
                        "name": {"defaultName": "ISK", "userDefinedName": "DayTrading"},
                        "type": "ISK",
                        "totalValue": {"value": 10000, "unit": "SEK"},
                        "buyingPower": {"value": 4000, "unit": "SEK"},
                        "status": "ACTIVE",
                    }
                ]
            }

        def get_accounts_positions(self):
            return {"withOrderbook": [], "withoutOrderbook": [], "cashPositions": []}

        def get_all_stop_losses(self):
            return []

        def get_orders(self):
            return []

    app = AvanzaTradingTui()
    fake = FakeAvanza()
    register_synthetic_tenant(app, fake, accounts=fake.get_overview()["accounts"])
    status = app.execute_mcp_tool("avanza_capabilities", {})
    assert status["live_trading_allowed_for_this_session"] is False
    assert status["can_place_live_orders"] is False
    assert status["mcp_contract_revision"] == "2026-12-14.scoped-evidence-v1"
    assert status["paper_supported"] and status["paper_trading_enabled"]
    assert status["contract_features"] == {
        "account_live_authorization": True,
        "tenant_session_scope": True,
        "transactions_include_raw": True,
        "live_stop_strategy_metadata": True,
        "position_strategy_exception_preserve": True,
        "position_strategy_protection_classification": True,
        "position_strategy_typed_no_stop_evidence": True,
        "position_strategy_non_stop_eligible_evidence": True,
        "position_strategy_exact_protection_target": True,
        "position_strategy_pending_protection": True,
        "position_strategy_retire": True,
        "position_campaign_baseline_register": True,
        "position_strategy_reconcile_pending": True,
        "position_strategy_complete_pending": True,
        "position_strategy_reconcile_campaign": True,
    }
    with pytest.raises(PermissionError):
        app.execute_mcp_tool("avanza_live_session_authorize", {"acknowledge": True})

    app.mcp_write_enabled = True
    auth = app.execute_mcp_tool(
        "avanza_live_session_authorize",
        {"acknowledge": True, "reason": "unit test authorization"},
    )
    assert auth["live_trading_allowed_for_this_session"] is True
    status_after = app.execute_mcp_tool("avanza_status", {})
    assert app.paper_mode_enabled is True
    assert status_after["can_place_live_orders"] is False
    app.paper_mode_enabled = False
    status_after = app.execute_mcp_tool("avanza_status", {})
    assert status_after["can_place_live_orders"] is True
    snapshot = app.execute_mcp_tool("avanza_live_snapshot", {"account_id": "acc-1", "refresh": True})
    for surface in (status_after, snapshot, snapshot["capabilities"]):
        assert surface["paper_supported"] is True
        assert surface["paper_trading_enabled"] is False
    revoked = app.execute_mcp_tool("avanza_live_session_revoke", {})
    assert revoked["live_trading_allowed_for_this_session"] is False


def test_mcp_search_stock_returns_structured_results():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def search_for_stock(self, _query, _limit):
            return {
                "stocks": [
                    {
                        "title": "Broadcom",
                        "urlSlugName": "broadcom-avgo",
                        "id": "369636",
                        "marketPlaceName": "NASDAQ",
                        "currency": "USD",
                        "countryCode": "US",
                        "instrumentType": "stock",
                    }
                ]
            }

        def get_market_data(self, order_book_id):
            assert order_book_id == "369636"
            return {"quote": {"last": 421.2, "buy": 421.1, "sell": 421.4}}

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("avanza_search_stock", {"query": "Broad", "limit": 5})
    assert result["count"] >= 1
    first = result["results"][0]
    assert first["name"] == "Broadcom"
    assert first["ticker"] == "AVGO"
    assert first["display_symbol"] == "AVGO"
    assert first["orderbook_id"] == "369636"
    assert first["bid"] == 421.1
    assert first["ask"] == 421.4


def test_mcp_orderbook_quotes_supports_arbitrary_ids():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, order_book_id):
            payloads = {
                "111": {
                    "name": "Volvo B",
                    "quote": {
                        "last": 310.0,
                        "buy": 309.9,
                        "sell": 310.1,
                        "changePercent": 1.2,
                        "currency": "SEK",
                    },
                },
                "222": {
                    "name": "NVIDIA",
                    "quote": {
                        "last": 905.0,
                        "buy": 904.5,
                        "sell": 905.4,
                        "changePercent": -0.4,
                        "currency": "USD",
                    },
                },
            }
            return payloads.get(order_book_id, {})

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("avanza_orderbook_quotes", {"orderbook_ids": ["111", "222"]})
    assert result["count"] == 2
    assert result["error_count"] == 0
    rows = {row["orderbook_id"]: row for row in result["quotes"]}
    assert rows["111"]["name"] == "Volvo B"
    assert rows["111"]["spread_absolute"] == pytest.approx(0.2)
    assert "total_value_traded" in rows["222"]
    assert rows["222"]["total_value_traded"] is None


def test_mcp_orderbook_quotes_deduplicates_and_skips_metadata_for_price_projection():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.market_calls = 0
            self.search_calls = 0

        def get_market_data(self, order_book_id):
            self.market_calls += 1
            assert order_book_id == "111"
            return {"quote": {"last": 310.0, "buy": 309.9, "sell": 310.1}}

        def search_for_stock(self, *_args, **_kwargs):
            self.search_calls += 1
            raise AssertionError("metadata lookup should not run for price-only projection")

    fake = FakeAvanza()
    app = AvanzaTradingTui()
    app.avanza = fake

    result = app.execute_mcp_tool(
        "avanza_orderbook_quotes",
        {"orderbook_ids": ["111", "111"], "fields": ["last", "bid", "ask"]},
    )

    assert result["requested_count"] == 2
    assert result["deduplicated_count"] == 1
    assert result["quotes"] == [{"orderbook_id": "111", "last": 310.0, "bid": 309.9, "ask": 310.1, "error": None}]
    assert fake.market_calls == 1
    assert fake.search_calls == 0


def test_mcp_transactions_date_shortcut_bounds_both_sides():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.transaction_calls = []

        def get_transactions_details(
            self,
            transaction_details_types=None,
            transactions_from=None,
            transactions_to=None,
            isin=None,
            max_elements=1000,
        ):
            self.transaction_calls.append(
                (transaction_details_types, transactions_from, transactions_to, isin, max_elements)
            )
            return {
                "firstTransactionDate": "2024-01-01",
                "transactions": [
                    {
                        "tradeDate": "2026-08-05",
                        "type": "SELL",
                        "account": {"id": "acc-2", "name": "Main"},
                        "orderbook": {"id": "ob-old", "name": "Old"},
                        "volume": {"value": 1},
                    },
                    {
                        "tradeDate": "2026-08-06T10:15:00.000",
                        "type": "BUY",
                        "account": {"id": "acc-2", "name": "Main"},
                        "orderbook": {"id": "ob-exact", "name": "Exact"},
                        "volume": {"value": 1},
                    },
                    {
                        "tradeDate": "2026-08-07",
                        "type": "SELL",
                        "account": {"id": "acc-2", "name": "Main"},
                        "orderbook": {"id": "ob-future", "name": "Future"},
                        "volume": {"value": 1},
                    },
                    {
                        "tradeDate": "invalid",
                        "type": "BUY",
                        "account": {"id": "acc-2", "name": "Main"},
                        "orderbook": {"id": "ob-invalid", "name": "Invalid"},
                        "volume": {"value": 1},
                    },
                ],
            }

    fake = FakeAvanza()
    app = AvanzaTradingTui()
    app.avanza = fake

    result = app.execute_mcp_tool(
        "avanza_transactions",
        {"account_id": "acc-2", "date": "2026-08-06", "include_raw": True},
    )

    assert [row["Order Book ID"] for row in result["transactions"]] == ["ob-exact"]
    assert result["local_date_filter_applied"] is True
    assert result["out_of_range_rows_filtered"] == 2
    assert result["unparseable_date_rows_filtered"] == 1
    assert [row["orderbook"]["id"] for row in result["raw_payload"]["transactions"]] == ["ob-exact"]
    assert len(fake.transaction_calls) == 1
    _, transactions_from, transactions_to, _, _ = fake.transaction_calls[0]
    assert transactions_from == date(2026, 8, 6)
    assert transactions_to == date(2026, 8, 6)


def test_mcp_focused_instrument_state_and_protection_summaries():
    from avanza_mcp.tui.app import AvanzaTradingTui

    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()

    class FakeAvanza:
        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "account": {"id": "acc-1", "name": "Main"},
                        "instrument": {"name": "ACN", "orderbook": {"id": "ob-acn"}},
                        "volume": {"value": 5, "unit": "st"},
                        "value": {"value": 500, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 90, "unit": "SEK"},
                        "acquiredValue": {"value": 450, "unit": "SEK"},
                        "lastTradingDayPerformance": {"relative": {"value": 1.0, "unit": "%"}, "absolute": {"value": 5, "unit": "SEK"}},
                    },
                    {
                        "account": {"id": "acc-1", "name": "Main"},
                        "instrument": {"name": "Ethereum XBT", "orderbook": {"id": "ob-eth"}},
                        "volume": {"value": 9, "unit": "st"},
                        "value": {"value": 900, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 100, "unit": "SEK"},
                        "acquiredValue": {"value": 900, "unit": "SEK"},
                        "lastTradingDayPerformance": {},
                    },
                ],
                "withoutOrderbook": [],
            }

        def get_all_stop_losses(self):
            return [
                {
                    "id": "sl-sell",
                    "status": "ACTIVE",
                    "account": {"id": "acc-1", "name": "Main"},
                    "orderbook": {"id": "ob-acn", "name": "ACN"},
                    "trigger": {"type": "FOLLOW_UPWARDS", "value": 3.0, "valueType": "percentage", "validUntil": TEST_VALID_UNTIL},
                    "order": {"type": "SELL", "volume": 3, "price": 99, "priceType": "percentage"},
                },
                {
                    "id": "sl-buy",
                    "status": "ACTIVE",
                    "account": {"id": "acc-1", "name": "Main"},
                    "orderbook": {"id": "ob-acn", "name": "ACN"},
                    "trigger": {"type": "FOLLOW_DOWNWARDS", "value": 5.0, "valueType": "percentage", "validUntil": TEST_VALID_UNTIL},
                    "order": {"type": "BUY", "volume": 2, "price": 101, "priceType": "percentage"},
                },
                {
                    "id": "sl-error",
                    "status": "ERROR",
                    "account": {"id": "acc-1", "name": "Main"},
                    "orderbook": {"id": "ob-acn", "name": "ACN"},
                    "trigger": {"type": "FOLLOW_UPWARDS", "value": 8.0, "valueType": "percentage", "validUntil": TEST_VALID_UNTIL},
                    "order": {"type": "SELL", "volume": 1, "price": 98, "priceType": "percentage"},
                },
                {
                    "id": "sl-eth",
                    "status": "ACTIVE",
                    "account": {"id": "acc-1", "name": "Main"},
                    "orderbook": {"id": "ob-eth", "name": "Ethereum XBT"},
                    "trigger": {"type": "FOLLOW_UPWARDS", "value": 5.0, "valueType": "percentage", "validUntil": TEST_VALID_UNTIL},
                    "order": {"type": "SELL", "volume": 1, "price": 99, "priceType": "percentage"},
                },
            ]

        def get_orders(self):
            return {
                "buyOrders": [
                    {"orderId": "ord-acn", "status": "PENDING", "account": {"id": "acc-1", "name": "Main"}, "orderbook": {"id": "ob-acn", "name": "ACN"}, "volume": 2, "price": 95, "validUntil": TEST_VALID_UNTIL}
                ],
                "sellOrders": [
                    {"orderId": "ord-other", "status": "PENDING", "account": {"id": "acc-1", "name": "Main"}, "orderbook": {"id": "ob-other", "name": "Other"}, "volume": 1, "price": 10, "validUntil": TEST_VALID_UNTIL}
                ],
            }

        def get_transactions_details(self, transactions_from=None, transactions_to=None, **_kwargs):
            history = [
                    {"tradeDate": today, "type": "SELL", "account": {"id": "acc-1", "name": "Main"}, "orderbook": {"id": "ob-acn", "name": "ACN"}, "instrumentName": "ACN", "volume": {"value": 4, "unit": "st"}, "priceInTransactionCurrency": {"value": 100, "unit": "SEK"}, "amount": {"value": 400, "unit": "SEK"}},
                    {"tradeDate": today, "type": "BUY", "account": {"id": "acc-1", "name": "Main"}, "orderbook": {"id": "ob-acn", "name": "ACN"}, "instrumentName": "ACN", "volume": {"value": 1, "unit": "st"}, "priceInTransactionCurrency": {"value": 95, "unit": "SEK"}, "amount": {"value": -95, "unit": "SEK"}},
                    {"tradeDate": today, "type": "SELL", "account": {"id": "acc-1", "name": "Main"}, "orderbook": {"id": "ob-other", "name": "Other"}, "instrumentName": "Other", "volume": {"value": 1, "unit": "st"}},
                    {"tradeDate": yesterday, "type": "SELL", "account": {"id": "acc-1", "name": "Main"}, "orderbook": {"id": "ob-old", "name": "Old"}, "instrumentName": "Old", "volume": {"value": 2, "unit": "st"}},
                    {"tradeDate": yesterday, "type": "BUY", "account": {"id": "acc-1", "name": "Main"}, "orderbook": {"id": "ob-old", "name": "Old"}, "instrumentName": "Old", "volume": {"value": 2, "unit": "st"}},
            ]
            rows = [dict(row, id=f"test-booking-{index}", status="BOOKED") for index, row in enumerate(history)
                    if (not transactions_from or row["tradeDate"] >= transactions_from.isoformat())
                    and (not transactions_to or row["tradeDate"] <= transactions_to.isoformat())]
            return {
                "firstTransactionDate": yesterday, "transactions": rows, "transactionsAfterFiltering": len(rows),
                "transactionsFilter": {"dateRange": {"from": transactions_from.isoformat() if transactions_from else None,
                                                      "to": transactions_to.isoformat() if transactions_to else None},
                                       "accountIds": None, "isin": None, "transactionTypes": ["BUY", "SELL"],
                                       "includeClosedAccounts": False, "includeCancelled": False},
            }

        def get_market_data(self, order_book_id):
            return {"name": "ACN" if order_book_id == "ob-acn" else "Ethereum XBT", "quote": {"last": 101, "buy": 100.5, "sell": 101.5, "currency": "SEK"}}

        def search_for_stock(self, _query, _limit):
            return {"stocks": []}

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-1"

    position = app.execute_mcp_tool("avanza_position", {"account_id": "acc-1", "orderbook_id": "ob-acn"})
    assert position["position"]["Stock"] == "ACN"

    stoplosses = app.execute_mcp_tool("avanza_instrument_stoplosses", {"account_id": "acc-1", "orderbook_id": "ob-acn", "side": "SELL", "status": "ACTIVE"})
    assert [row["Stop Loss ID"] for row in stoplosses["stoplosses"]] == ["sl-sell"]

    state = app.execute_mcp_tool("avanza_instrument_state", {"account_id": "acc-1", "orderbook_id": "ob-acn", "date": today})
    assert state["position"]["Stock"] == "ACN"
    assert len(state["active_buy_stops"]) == 1
    assert len(state["active_sell_stops"]) == 1
    assert len(state["non_active_or_error_stops"]) == 1
    assert state["open_orders"][0]["Order ID"] == "ord-acn"
    assert state["protection"]["sell_protection_gap"] == 2
    assert state["protection"]["mechanical_full_holding_sell_gap"] == 2
    assert state["protection"]["failed_sell_stop_volume"] == 1
    assert state["protection"]["failed_buy_stop_volume"] == 0
    assert all(row["stock"] == "ACN" for row in state["recent_transactions"])
    assert all(str(row["date"]).startswith(today) for row in state["recent_transactions"])

    gaps = app.execute_mcp_tool("avanza_protection_gaps", {"account_id": "acc-1", "exclude_eth": True})
    assert [row["orderbook_id"] for row in gaps["gaps"]] == ["ob-acn"]
    assert gaps["coverage_policy"] == "CURRENT_ACTIVE_SELL_BASELINE"
    assert gaps["gaps"][0]["adjusted_protection_gap"] == 0
    assert gaps["gaps"][0]["issue_types"] == ["FAILED_SELL_STOP"]

    exact_gaps = app.execute_mcp_tool(
        "avanza_protection_gaps",
        {
            "account_id": "acc-1",
            "exclude_eth": True,
            "coverage_targets": [
                {
                    "orderbook_id": "ob-acn",
                    "target_sell_volume": 4,
                    "strategy_intent": "TACTICAL_HARVEST",
                    "strategy_reason": "Protect only the approved tactical slice.",
                }
            ],
        },
    )
    assert exact_gaps["coverage_policy"] == "EXACT_STRATEGY_TARGETS"
    assert exact_gaps["gaps"][0]["adjusted_protection_gap"] == 1
    assert "MISSING_TARGET_SELL_VOLUME" in exact_gaps["gaps"][0]["issue_types"]

    buybacks = app.execute_mcp_tool("avanza_sold_today_buyback_state", {"account_id": "acc-1", "date": today})
    assert all(row["orderbook_id"] != "ob-old" for row in buybacks["items"])
    acn = next(row for row in buybacks["items"] if row["orderbook_id"] == "ob-acn")
    assert acn["sold_volume"] == 4
    assert acn["active_tight_buyback_volume"] == 2
    # A same-day booking is observable, but a date-only clock cannot prove
    # the BUY even followed this sale, much less that it was intended as repair.
    assert acn["same_day_buy_fill_volume"] == 1
    assert acn["attributed_buy_fill_volume"] == 0
    assert acn["same_day_buy_fills"][0]["strictly_earlier_sale_count"] == 0
    assert acn["open_buy_order_volume"] == 2
    assert acn["attributed_active_buyback_volume"] == 0
    assert acn["unattributed_active_buy_volume"] == 2
    assert acn["attributed_open_buyback_volume"] == 0
    assert acn["unattributed_open_buy_order_volume"] == 2
    assert acn["missing_buyback_volume"] == acn["economically_unrestored_volume"] == 4
    assert acn["coverage_semantics"] == "POST_SALE_ATTRIBUTED_RECOVERY_ONLY"

    reachability = app.execute_mcp_tool(
        "avanza_recovery_reachability",
        {"account_id": "acc-1"},
    )
    assert reachability["active_buy_count"] == 1
    assert reachability["instrument_count"] == 1
    assert reachability["review_required"] is True
    assert reachability["instruments"][0]["issues"] == ["WIDE_REVERSAL_ROW"]
    assert reachability["governance_complete"] is False
    assert reachability["governance_review_required"] is True
    assert reachability["unresolved_issue_count"] == 1
    assert reachability["instruments"][0]["unresolved_governance_issues"] == [
        "POSITION_PLAN_MISSING"
    ]
    assert reachability["broker_mutation"] is False
    assert reachability["trade_authority"] is False

    recent = app.execute_mcp_tool("avanza_recent_fills_needing_protection", {"account_id": "acc-1", "since": today})
    assert all(row["orderbook_id"] != "ob-old" for row in recent["review_items"])
    assert recent["items"][0]["orderbook_id"] == "ob-acn"
    assert recent["review_items"][0]["strategy_classification_required"] is True
    assert recent["review_items"][0]["needs_sell_action"] is False

    exact_recent = app.execute_mcp_tool(
        "avanza_recent_fills_needing_protection",
        {
            "account_id": "acc-1",
            "since": today,
            "coverage_targets": [
                {
                    "orderbook_id": "ob-acn",
                    "target_sell_volume": 4,
                    "strategy_intent": "TACTICAL_HARVEST",
                    "strategy_reason": "Protect only the approved tactical slice.",
                }
            ],
        },
    )
    assert exact_recent["review_items"][0]["strategy_classification_required"] is False
    assert exact_recent["review_items"][0]["needs_sell_action"] is True


def test_sold_slice_recovery_stop_attribution_rejects_preexisting_generic_buy():
    from avanza_mcp.core.snapshots import sold_slice_recovery_stop_attribution

    trade_date = date(2026, 8, 3)
    preexisting_eth_buy = {
        "strategy_metadata_status": "RECORDED",
        "strategy_intent": "SPECIAL_APPROVED",
        "strategy_reason": "Reviewed named ETH wide layout.",
        "strategy_recorded_at": "2026-07-31T01:19:19+00:00",
        "strategy_updated_at": "2026-07-31T14:03:34+00:00",
    }
    assert sold_slice_recovery_stop_attribution(
        preexisting_eth_buy,
        target_date=trade_date,
    ) == (False, "STRATEGY_INTENT_NOT_SOLD_SLICE_RECOVERY")

    dated_recovery = {
        **preexisting_eth_buy,
        "strategy_intent": "TACTICAL_RECOVERY",
        "strategy_reason": "Restore the reviewed 2026-08-03 sold slice below its sale price.",
    }
    assert sold_slice_recovery_stop_attribution(
        dated_recovery,
        target_date=trade_date,
    ) == (True, "RECOVERY_REASON_NAMES_EXACT_SOLD_SLICE")

    stale_recovery = {
        **dated_recovery,
        "strategy_reason": "Restore an earlier reviewed sold slice.",
    }
    assert sold_slice_recovery_stop_attribution(
        stale_recovery,
        target_date=trade_date,
    ) == (False, "RECOVERY_REASON_DOES_NOT_NAME_EXACT_SOLD_SLICE")


def test_sold_slice_recovery_attribution_rejects_metadata_date_and_negative_reason():
    from avanza_mcp.core.snapshots import sold_slice_recovery_stop_attribution

    target_date = date(2026, 9, 2)
    older_sale_only = {
        "strategy_metadata_status": "RECORDED",
        "strategy_intent": "TACTICAL_RECOVERY",
        "strategy_reason": (
            "This stop is attributed only to exact 2026-08-31 sold slice and receives "
            "zero recovery credit for every later sale."
        ),
        "strategy_recorded_at": "2026-08-31T12:00:00+00:00",
        "strategy_updated_at": "2026-09-02T12:00:00+00:00",
    }

    assert sold_slice_recovery_stop_attribution(
        older_sale_only,
        target_date=target_date,
    ) == (False, "RECOVERY_REASON_EXPLICITLY_DENIES_TRADE_DATE")

    metadata_date_only = {
        **older_sale_only,
        "strategy_reason": "Restore an earlier reviewed sold slice.",
    }
    assert sold_slice_recovery_stop_attribution(
        metadata_date_only,
        target_date=target_date,
    ) == (False, "RECOVERY_REASON_DOES_NOT_NAME_EXACT_SOLD_SLICE")

    explicit_negative = {
        **older_sale_only,
        "strategy_reason": (
            "This stop has no recovery attribution to the 2026-09-02 sold slice."
        ),
    }
    assert sold_slice_recovery_stop_attribution(
        explicit_negative,
        target_date=target_date,
    ) == (False, "RECOVERY_REASON_EXPLICITLY_DENIES_TRADE_DATE")


def test_sold_slice_recovery_attribution_accepts_exact_positive_sale_lot_wording():
    from avanza_mcp.core.snapshots import sold_slice_recovery_stop_attribution

    row = {
        "strategy_metadata_status": "RECORDED",
        "strategy_intent": "PARTIAL_PARTICIPATION",
        "strategy_reason": (
            "2026-09-02 Personal ETH recovery is attributed only to the exact sale lot; "
            "existing August 31 rows receive no September 2 credit."
        ),
        "strategy_recorded_at": "2026-09-02T12:00:00+00:00",
        "strategy_updated_at": "2026-09-02T12:00:00+00:00",
    }

    assert sold_slice_recovery_stop_attribution(
        row,
        target_date=date(2026, 9, 2),
    ) == (True, "RECOVERY_REASON_NAMES_EXACT_SOLD_SLICE")


def test_protection_gaps_require_explicit_strategy_target_for_core_holdings():
    from avanza_mcp.records import instrument_is_eth_like
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "account": {"id": "acc-1", "name": "Main"},
                        "instrument": {
                            "name": "Long-Term Core",
                            "type": "STOCK",
                            "orderbook": {"id": "ob-core"},
                        },
                        "volume": {"value": 10, "unit": "st"},
                        "value": {"value": 1000, "unit": "SEK"},
                    }
                ],
                "withoutOrderbook": [],
            }

        def get_all_stop_losses(self):
            return []

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-1"

    default = app.execute_mcp_tool(
        "avanza_protection_gaps",
        {"account_id": "acc-1"},
    )
    assert default["coverage_policy"] == "CURRENT_ACTIVE_SELL_BASELINE"
    assert default["gaps"] == []

    mechanical = app.execute_mcp_tool(
        "avanza_protection_gaps",
        {"account_id": "acc-1", "coverage_target_percent": 100},
    )
    assert mechanical["coverage_policy"] == "EXPLICIT_MECHANICAL_PERCENTAGE"
    assert mechanical["gaps"][0]["adjusted_protection_gap"] == 10

    with pytest.raises(ValueError, match="strategy_intent"):
        app.execute_mcp_tool(
            "avanza_protection_gaps",
            {
                "account_id": "acc-1",
                "coverage_targets": [
                    {"orderbook_id": "ob-core", "target_sell_volume": 2}
                ],
            },
        )

    exact = app.execute_mcp_tool(
        "avanza_protection_gaps",
        {
            "account_id": "acc-1",
            "coverage_targets": [
                {
                    "orderbook_id": "ob-core",
                    "target_sell_volume": 2,
                    "strategy_intent": "PROFIT_PROTECTION",
                    "strategy_reason": "Two-share tactical profit sleeve.",
                }
            ],
        },
    )
    assert exact["gaps"][0]["adjusted_protection_gap"] == 2
    assert exact["gaps"][0]["target_strategy_intent"] == "PROFIT_PROTECTION"
    assert instrument_is_eth_like("", "791709") is True


def test_mcp_account_read_cache_reuses_large_avanza_lists():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.position_calls = 0
            self.stop_calls = 0
            self.order_calls = 0

        def get_accounts_positions(self):
            self.position_calls += 1
            return {
                "withOrderbook": [
                    {
                        "account": {"id": "acc-1", "name": "Main"},
                        "instrument": {"name": "ACN", "orderbook": {"id": "ob-acn"}},
                        "volume": {"value": 5, "unit": "st"},
                        "value": {"value": 500, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 90, "unit": "SEK"},
                        "acquiredValue": {"value": 450, "unit": "SEK"},
                        "lastTradingDayPerformance": {},
                        "realtime": True,
                    }
                ],
                "withoutOrderbook": [],
            }

        def get_all_stop_losses(self):
            self.stop_calls += 1
            return [
                {
                    "id": "sl-1",
                    "status": "ACTIVE",
                    "account": {"id": "acc-1", "name": "Main"},
                    "orderbook": {"id": "ob-acn", "name": "ACN"},
                    "order": {"type": "SELL", "volume": 5},
                }
            ]

        def get_orders(self):
            self.order_calls += 1
            return {"buyOrders": [], "sellOrders": []}

    fake = FakeAvanza()
    app = AvanzaTradingTui()
    app.avanza = fake
    app.selected_account_id = "acc-1"

    app.execute_mcp_tool("avanza_position", {"account_id": "acc-1", "orderbook_id": "ob-acn"})
    app.execute_mcp_tool("avanza_position", {"account_id": "acc-1", "orderbook_id": "ob-acn"})
    app.execute_mcp_tool("avanza_instrument_stoplosses", {"account_id": "acc-1", "orderbook_id": "ob-acn"})
    app.execute_mcp_tool("avanza_instrument_stoplosses", {"account_id": "acc-1", "orderbook_id": "ob-acn"})
    app.execute_mcp_tool("avanza_instrument_open_orders", {"account_id": "acc-1", "orderbook_id": "ob-acn"})
    app.execute_mcp_tool("avanza_instrument_open_orders", {"account_id": "acc-1", "orderbook_id": "ob-acn"})

    assert fake.position_calls == 1
    assert fake.stop_calls == 1
    assert fake.order_calls == 1

    # A cached empty order book must not hide a new broker order on refresh.
    fake.get_orders = lambda: {
        "orders": [{"id": "new-1", "accountId": "acc-1", "orderBookId": "ob-acn",
                    "type": "BUY", "status": "ACTIVE", "volume": 2, "price": 31}],
        "fundOrders": [],
    }
    fresh = app.execute_mcp_tool("avanza_ongoing_orders", {"account_id": "acc-1", "refresh": True})
    assert [row["order_id"] for row in fresh["open_orders"]] == ["new-1"]
    assert fresh["fund_orders_available"] and fresh["fund_orders"] == []
    filtered = app.execute_mcp_tool("avanza_instrument_open_orders", {
        "account_id": "acc-1", "orderbook_id": "ob-acn", "refresh": True,
    })
    assert [row["order_id"] for row in filtered["orders"]] == ["new-1"]
    assert "raw" not in filtered


def test_mcp_stoploss_mutation_response_includes_readback_and_batch_dry_run():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def place_stop_loss_order(self, **_kwargs):
            return {"stoplossOrderId": "sl-new"}

        def get_all_stop_losses(self):
            return [
                {
                    "id": "sl-new",
                    "status": "ACTIVE",
                    "account": {"id": "acc-1", "name": "Main"},
                    "orderbook": {"id": "ob-acn", "name": "ACN"},
                    "trigger": {"type": "FOLLOW_UPWARDS", "value": 3.0, "valueType": "percentage", "validUntil": TEST_VALID_UNTIL},
                    "order": {"type": "SELL", "volume": 5, "price": 99, "priceType": "percentage", "validDays": 1},
                }
            ]

        def get_market_data(self, _order_book_id):
            return {"name": "ACN", "marketPlaceName": "NASDAQ", "countryCode": "US", "quote": {"last": 100, "buy": 99, "sell": 101, "currency": "USD"}}

        def search_for_stock(self, _query, _limit):
            return {"stocks": []}

        def get_accounts_positions(self):
            return {"withOrderbook": [], "withoutOrderbook": []}

    app = AvanzaTradingTui()
    register_synthetic_tenant(app, FakeAvanza())
    app.mcp_write_enabled = True
    app.execute_mcp_tool("avanza_live_session_authorize", {"acknowledge": True, "reason": "unit test"})
    app.paper_mode_enabled = False

    placed = app.execute_mcp_tool(
        "avanza_stoploss_set",
        {
            "account_id": "acc-1",
            "order_book_id": "ob-acn",
            "trigger_value": 3,
            "trigger_value_type": "%",
            "valid_until": TEST_VALID_UNTIL,
            "order_price": 99,
            "order_price_type": "%",
            "volume": 5,
            "strategy_intent": "TACTICAL_HARVEST",
            "strategy_reason": "Unit-test tactical slice.",
            "confirm": True,
        },
    )
    assert placed["dry_run"] is False
    assert placed["stop_loss_id"] == "sl-new"
    assert placed["readback"]["stock"] == "ACN"
    assert placed["order_valid_days"] == 1
    assert placed["strategy_metadata_status"] == "RECORDED"
    assert placed["metadata_persisted"] is True
    persisted = app.execute_mcp_tool(
        "avanza_stoplosses",
        {"account_id": "acc-1", "status": "ACTIVE", "refresh": True},
    )
    assert persisted["strategy_metadata"]["complete"] is True
    assert persisted["stoplosses"][0]["strategy_intent"] == "TACTICAL_HARVEST"

    batch = app.execute_mcp_tool(
        "avanza_stoploss_set_batch",
        {"account_id": "acc-1", "items": [{"order_book_id": "ob-acn", "trigger_value": 3, "trigger_value_type": "%", "valid_until": TEST_VALID_UNTIL, "order_price": 99, "order_price_type": "%", "volume": 5}]},
    )
    assert batch["dry_run"] is True
    assert batch["results"][0]["stop_loss_id"] is None
    assert batch["results"][0]["orderbook_id"] == "ob-acn"
    assert any("strategy_intent" in warning for warning in batch["results"][0]["warnings"])


def test_mcp_stoploss_strategy_intent_blocks_missing_or_misclassified_live_rows():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def place_stop_loss_order(self, **_kwargs):
            raise AssertionError("Strategy-intent validation must block placement.")

    app = AvanzaTradingTui()
    register_synthetic_tenant(app, FakeAvanza())
    app.mcp_write_enabled = True
    app.execute_mcp_tool("avanza_live_session_authorize", {"acknowledge": True, "reason": "unit test"})
    app.paper_mode_enabled = False

    base = {
        "account_id": "acc-1",
        "order_book_id": "ob-acn",
        "trigger_type": "FOLLOW_DOWNWARDS",
        "trigger_value": 1,
        "trigger_value_type": "%",
        "valid_until": TEST_VALID_UNTIL,
        "order_type": "buy",
        "order_price": 100.5,
        "order_price_type": "%",
        "volume": 2,
    }

    with pytest.raises(ValueError, match="strategy_intent is required"):
        app.execute_mcp_tool("avanza_stoploss_set", {**base, "confirm": True})

    with pytest.raises(ValueError, match="DEEP_RESIDUAL must be a fixed BUY"):
        app.execute_mcp_tool(
            "avanza_stoploss_set",
            {
                **base,
                "strategy_intent": "DEEP_RESIDUAL",
                "strategy_reason": "Preserve the unfilled residual below the prior sale.",
            },
        )

    fixed_residual = app.execute_mcp_tool(
        "avanza_stoploss_set",
        {
            **base,
            "trigger_type": "LESS_OR_EQUAL",
            "trigger_value": 90,
            "trigger_value_type": "MONETARY",
            "order_price": 90.5,
            "order_price_type": "MONETARY",
            "strategy_intent": "DEEP_RESIDUAL",
            "strategy_reason": "Preserve the unfilled residual below the prior sale.",
        },
    )
    assert fixed_residual["request"]["strategy_intent"] == "DEEP_RESIDUAL"
    assert fixed_residual["request"]["strategy_reason"].startswith("Preserve")


def test_mcp_stoploss_delete_requires_matching_durable_strategy_intent():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.deleted: list[tuple[str, str]] = []

        def get_all_stop_losses(self):
            if self.deleted:
                return []
            return [
                {
                    "id": "sl-deep",
                    "status": "ACTIVE",
                    "account": {"id": "acc-1", "name": "Main"},
                    "orderbook": {"id": "ob-acn", "name": "ACN"},
                    "trigger": {
                        "type": "LESS_OR_EQUAL",
                        "value": 90.0,
                        "valueType": "MONETARY",
                        "validUntil": TEST_VALID_UNTIL,
                    },
                    "order": {
                        "type": "BUY",
                        "volume": 1,
                        "price": 90.5,
                        "priceType": "MONETARY",
                    },
                }
            ]

        def delete_stop_loss_order(self, account_id, stop_loss_id):
            self.deleted.append((account_id, stop_loss_id))
            return {"deleted": True, "account_id": account_id, "stop_loss_id": stop_loss_id}

    app = AvanzaTradingTui()
    register_synthetic_tenant(app, FakeAvanza())
    app.stoploss_strategy_registry.register_existing(
        {
            "account_id": "acc-1",
            "stop_loss_id": "sl-deep",
            "orderbook_id": "ob-acn",
            "side": "BUY",
            "volume": 1,
            "trigger_type": "LESS_OR_EQUAL",
            "trigger_value": 90,
            "trigger_value_type": "MONETARY",
            "order_price": 90.5,
            "order_price_type": "MONETARY",
            "valid_until": TEST_VALID_UNTIL,
        },
        strategy_intent="DEEP_RESIDUAL",
        strategy_reason="Reviewed fixed residual.",
        tenant_session_id="test-session",
        source="UNIT_TEST",
    )

    matching_reason = "Reviewed fixed residual."
    dry_run = app.execute_mcp_tool(
        "avanza_stoploss_delete",
        {
            "account_id": "acc-1",
            "stop_loss_id": "sl-deep",
            "strategy_intent": "DEEP_RESIDUAL",
            "strategy_reason": matching_reason,
        },
    )
    assert dry_run["dry_run"] is True
    assert dry_run["warnings"] == []
    assert dry_run["strategy_metadata_target"]["strategy_intent"] == "DEEP_RESIDUAL"

    with pytest.raises(ValueError, match="does not match"):
        app.execute_mcp_tool(
            "avanza_stoploss_delete",
            {
                "account_id": "acc-1",
                "stop_loss_id": "sl-deep",
                "strategy_intent": "TACTICAL_HARVEST",
                "strategy_reason": "Wrong intent on purpose.",
            },
        )

    with pytest.raises(ValueError, match="strategy_reason does not match"):
        app.execute_mcp_tool(
            "avanza_stoploss_delete",
            {
                "account_id": "acc-1",
                "stop_loss_id": "sl-deep",
                "strategy_intent": "DEEP_RESIDUAL",
                "strategy_reason": "Different reason on purpose.",
            },
        )

    app.mcp_write_enabled = True
    app.execute_mcp_tool(
        "avanza_live_session_authorize",
        {"acknowledge": True, "reason": "unit test"},
    )
    app.paper_mode_enabled = False
    deleted = app.execute_mcp_tool(
        "avanza_stoploss_delete",
        {
            "account_id": "acc-1",
            "stop_loss_id": "sl-deep",
            "strategy_intent": "DEEP_RESIDUAL",
            "strategy_reason": matching_reason,
            "confirm": True,
        },
    )
    assert deleted["dry_run"] is False
    assert deleted["ok"] is True
    assert deleted["result"]["deleted"] is True
    assert deleted["readback"]["deletion_verified"] is True
    assert deleted["strategy_intent"] == "DEEP_RESIDUAL"
    assert deleted["strategy_metadata_removed"] is True
    assert app.avanza.deleted == [("acc-1", "sl-deep")]
    assert app.stoploss_strategy_registry.lookup("acc-1", "sl-deep") is None


def test_mcp_stoploss_strategy_backfill_is_exact_local_only_and_restart_durable():
    from avanza_mcp.tui.app import AvanzaTradingTui

    row = {
        "id": "sl-deep",
        "status": "ACTIVE",
        "account": {"id": "acc-1", "name": "Main"},
        "orderbook": {"id": "ob-acn", "name": "ACN"},
        "trigger": {
            "type": "LESS_OR_EQUAL",
            "value": 90.0,
            "valueType": "MONETARY",
            "validUntil": TEST_VALID_UNTIL,
        },
        "order": {
            "type": "BUY",
            "volume": 2,
            "price": 90.5,
            "priceType": "MONETARY",
        },
    }

    class FakeAvanza:
        def get_all_stop_losses(self):
            return [row]

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-1"
    app.active_session_id = "test-session"

    before = app.execute_mcp_tool(
        "avanza_stoploss_strategy_audit",
        {"account_id": "acc-1"},
    )
    assert before["strategy_metadata"]["missing_count"] == 1

    spec = {
        "stop_loss_id": "sl-deep",
        "order_book_id": "ob-acn",
        "side": "BUY",
        "volume": 2,
        "strategy_intent": "DEEP_RESIDUAL",
        "strategy_reason": "Exact fixed residual from a reviewed sold slice.",
    }
    dry_run = app.execute_mcp_tool(
        "avanza_stoploss_strategy_register_batch",
        {"account_id": "acc-1", "items": [spec]},
    )
    assert dry_run["dry_run"] is True
    assert dry_run["broker_mutation"] is False

    with pytest.raises(PermissionError, match="Enable R/W"):
        app.execute_mcp_tool(
            "avanza_stoploss_strategy_register_batch",
            {"account_id": "acc-1", "items": [spec], "confirm": True},
        )

    app.mcp_write_enabled = True
    registered = app.execute_mcp_tool(
        "avanza_stoploss_strategy_register_batch",
        {
            "account_id": "acc-1",
            "items": [spec],
            "confirm": True,
            "prune_stale": True,
        },
    )
    assert app.live_trading_allowed_for_session is False
    assert registered["broker_mutation"] is False
    assert registered["ok"] is True
    assert registered["strategy_metadata"]["recorded_count"] == 1

    restarted = AvanzaTradingTui()
    restarted.avanza = FakeAvanza()
    restarted.selected_account_id = "acc-1"
    restarted.active_session_id = "test-session"
    after_restart = restarted.execute_mcp_tool(
        "avanza_stoploss_strategy_audit",
        {"account_id": "acc-1"},
    )
    assert after_restart["strategy_metadata"]["complete"] is True
    assert after_restart["stoplosses"][0]["strategy_intent"] == "DEEP_RESIDUAL"

    with pytest.raises(ValueError, match="volume"):
        restarted.execute_mcp_tool(
            "avanza_stoploss_strategy_register_batch",
            {
                "account_id": "acc-1",
                "items": [{**spec, "volume": 3}],
            },
        )


def _typed_no_stop_evidence() -> dict:
    return {
        "decision_at": "2026-01-02T00:00:00+00:00",
        "evidence_as_of": "2026-01-01T00:00:00+00:00",
        "next_review_at": "2099-01-01T00:00:00+00:00",
        "valid_until": "2099-12-31T00:00:00+00:00",
        "gap_risk_statement": (
            "The reviewed core remains exposed to downside without a broker SELL row."
        ),
        "evidence_source_ids": ["unit-test-position-review"],
        "protection_choice": "DELIBERATELY_UNPROTECTED_CORE",
    }


def test_mcp_position_strategy_backfill_is_exact_local_only_and_restart_durable():
    from avanza_mcp.tui.app import AvanzaTradingTui

    live_holding = {"value": 10}
    live_sell = {"volume": 0}

    class FakeAvanza:
        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": "pos-1",
                        "account": {"id": "acc-1", "name": "Main"},
                        "instrument": {
                            "name": "Test Corp",
                            "orderbook": {
                                "id": "ob-1",
                                "quote": {"isRealTime": True},
                            },
                        },
                        "volume": {"value": live_holding["value"], "unit": "st"},
                        "value": {"value": 1000, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 100, "unit": "SEK"},
                        "acquiredValue": {"value": 1000, "unit": "SEK"},
                        "lastTradingDayPerformance": {
                            "relative": {"value": 0, "unit": "%"},
                            "absolute": {"value": 0, "unit": "SEK"},
                        },
                    }
                ],
                "withoutOrderbook": [],
                "cashPositions": [],
            }

        def get_all_stop_losses(self):
            if live_sell["volume"] <= 0:
                return []
            return [
                {
                    "id": "sl-calibrated",
                    "status": "ACTIVE",
                    "account": {"id": "acc-1", "name": "Main"},
                    "orderbook": {"id": "ob-1", "name": "Test Corp"},
                    "order": {
                        "type": "SELL",
                        "volume": live_sell["volume"],
                    },
                }
            ]

        def get_orders(self):
            return []

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-1"
    app.active_session_id = "test-session"

    before = app.execute_mcp_tool(
        "avanza_position_strategy_audit",
        {"account_id": "acc-1"},
    )
    assert before["complete"] is False
    assert before["position_strategy"]["missing_orderbook_ids"] == ["ob-1"]

    spec = {
        "order_book_id": "ob-1",
        "instrument": "Test Corp",
        "ticker": "TEST",
        "venue": "NYSE",
        "holding": 10,
        "active_buy_volume": 0,
        "active_sell_volume": 0,
        "active_buy_count": 0,
        "active_sell_count": 0,
        "open_buy_volume": 0,
        "open_sell_volume": 0,
        "open_buy_count": 0,
        "open_sell_count": 0,
        "strategy_class": "CORE_COMPOUNDER",
        "horizon": "12-36m",
        "thesis": "Reviewed durable thesis.",
        "gate": "No tight core SELL.",
        "audit_status": "VALID_CURRENT_PLAN",
        "recommendation": "Keep the reviewed holding and plan.",
        "priority": "A",
        "bucket": "CORE_RESTORATION",
        "stance": "KEEP",
        "next_gate": "Review after the next material event.",
        "protection_classification": "CORE_HOLD_EXCEPTION",
        "protection_reason": (
            "The intact reviewed core deliberately has no mechanical SELL stop."
        ),
        "no_stop_exception_evidence": _typed_no_stop_evidence(),
        "source_snapshot_at": "2026-07-31T01:28:25+02:00",
    }
    dry_run = app.execute_mcp_tool(
        "avanza_position_strategy_register_batch",
        {"account_id": "acc-1", "items": [spec]},
    )
    assert dry_run["dry_run"] is True
    assert dry_run["broker_mutation"] is False
    assert dry_run["items"][0]["no_stop_exception_evidence"] == (
        _typed_no_stop_evidence()
    )

    with pytest.raises(PermissionError, match="Enable R/W"):
        app.execute_mcp_tool(
            "avanza_position_strategy_register_batch",
            {"account_id": "acc-1", "items": [spec], "confirm": True},
        )

    app.mcp_write_enabled = True
    registered = app.execute_mcp_tool(
        "avanza_position_strategy_register_batch",
        {
            "account_id": "acc-1",
            "items": [spec],
            "confirm": True,
            "prune_stale": True,
        },
    )
    assert app.live_trading_allowed_for_session is False
    assert registered["broker_mutation"] is False
    assert registered["ok"] is False
    assert registered["governance_complete"] is False
    assert registered["governance_review_eligible"] is False
    assert registered["position_strategy"]["recorded_count"] == 1
    assert registered["position_strategy"][
        "protection_classification_complete"
    ] is True
    assert registered["position_strategy"]["broker_sell_protected"] is False
    assert registered["position_strategy"]["protection_complete"] is False
    assert registered["position_strategy"][
        "zero_sell_material_position_count"
    ] == 1
    assert registered["position_strategy"]["zero_sell_material_positions"][0][
        "no_stop_exception_evidence_status"
    ] == "CURRENT"
    assert registered["position_strategy"]["broker_sell_protection"][
        "covered_position_count"
    ] == 0

    restarted = AvanzaTradingTui()
    restarted.avanza = FakeAvanza()
    restarted.selected_account_id = "acc-1"
    restarted.active_session_id = "test-session"
    after_restart = restarted.execute_mcp_tool(
        "avanza_position_strategy_audit",
        {"account_id": "acc-1"},
    )
    assert after_restart["complete"] is False
    assert after_restart["review_required"] is True
    assert after_restart["governance_complete"] is False
    assert (
        after_restart["position_strategy"]["positions"][0][
            "position_strategy"
        ]["strategy_class"]
        == "CORE_COMPOUNDER"
    )
    assert (
        after_restart["position_strategy"]["positions"][0][
            "position_strategy"
        ]["protection_classification"]
        == "CORE_HOLD_EXCEPTION"
    )
    assert (
        after_restart["position_strategy"]["positions"][0][
            "position_strategy"
        ]["no_stop_exception_evidence"]
        == _typed_no_stop_evidence()
    )

    live_sell["volume"] = 5
    calibrated = {
        **spec,
        "active_sell_volume": 5,
        "active_sell_count": 1,
        "protection_classification": "CALIBRATED_STOP_PROFIT_LADDER",
        "protection_reason": (
            "The active broker SELL row exactly matches the reviewed tactical target."
        ),
        "protection_target_antal": 5,
        "retained_core_antal": 5,
    }
    calibrated.pop("no_stop_exception_evidence")
    restarted.mcp_write_enabled = True
    stop_metadata = restarted.execute_mcp_tool(
        "avanza_stoploss_strategy_register_batch",
        {
            "account_id": "acc-1",
            "items": [
                {
                    "stop_loss_id": "sl-calibrated",
                    "order_book_id": "ob-1",
                    "side": "SELL",
                    "volume": 5,
                    "strategy_intent": "TACTICAL_HARVEST",
                    "strategy_reason": (
                        "Exact active SELL row for the reviewed tactical target."
                    ),
                }
            ],
            "confirm": True,
        },
    )
    assert stop_metadata["strategy_metadata"]["complete"] is True
    dry_run = restarted.execute_mcp_tool(
        "avanza_position_strategy_register_batch",
        {"account_id": "acc-1", "items": [calibrated]},
    )
    assert dry_run["items"][0]["protection_target_antal"] == 5
    assert dry_run["items"][0]["retained_core_antal"] == 5

    confirmed = restarted.execute_mcp_tool(
        "avanza_position_strategy_register_batch",
        {"account_id": "acc-1", "items": [calibrated], "confirm": True},
    )
    position_audit = confirmed["position_strategy"]
    assert position_audit["strategy_target_coverage_complete"] is True
    assert position_audit["positions"][0]["position_strategy"][
        "protection_target_antal"
    ] == 5
    assert position_audit["positions"][0]["position_strategy"][
        "retained_core_antal"
    ] == 5

    calibrated_restart = AvanzaTradingTui()
    calibrated_restart.avanza = FakeAvanza()
    calibrated_restart.selected_account_id = "acc-1"
    calibrated_restart.active_session_id = "test-session"
    calibrated_readback = calibrated_restart.execute_mcp_tool(
        "avanza_position_strategy_audit",
        {"account_id": "acc-1"},
    )
    calibrated_row = calibrated_readback["position_strategy"]["positions"][0]
    assert calibrated_row["broker_sell_protection"][
        "strategy_target_coverage_status"
    ] == "MATCHED"
    assert calibrated_row["position_strategy"]["protection_target_antal"] == 5
    assert calibrated_row["position_strategy"]["retained_core_antal"] == 5

    live_holding["value"] = 11
    drifted = calibrated_restart.execute_mcp_tool(
        "avanza_position_strategy_audit",
        {"account_id": "acc-1"},
    )
    assert drifted["complete"] is False
    assert drifted["position_strategy"]["holding_drift_count"] == 1
    with pytest.raises(ValueError, match="holding"):
        restarted.execute_mcp_tool(
            "avanza_position_strategy_register_batch",
            {"account_id": "acc-1", "items": [spec]},
        )


def test_mcp_position_strategy_semantic_update_preserves_exception_fingerprint():
    from avanza_mcp.tui.app import AvanzaTradingTui

    live_holding = {"value": 9}

    class FakeAvanza:
        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": "pos-1",
                        "account": {"id": "acc-1", "name": "Main"},
                        "instrument": {
                            "name": "Shop Test",
                            "orderbook": {
                                "id": "ob-1",
                                "quote": {"isRealTime": True},
                            },
                        },
                        "volume": {"value": live_holding["value"], "unit": "st"},
                        "value": {"value": 1000, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 100, "unit": "SEK"},
                        "acquiredValue": {"value": 1000, "unit": "SEK"},
                        "lastTradingDayPerformance": {
                            "relative": {"value": 0, "unit": "%"},
                            "absolute": {"value": 0, "unit": "SEK"},
                        },
                    }
                ],
                "withoutOrderbook": [],
                "cashPositions": [],
            }

        def get_all_stop_losses(self):
            return []

        def get_orders(self):
            return []

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-1"
    app.active_session_id = "darkcell"
    app.mcp_write_enabled = True
    audit_exception = {
        "kind": "POST_MANUAL_EXIT_DRIFT",
        "reason": "User manually sold eight shares.",
        "owner": "user",
        "review_due": "SESSION_3_AND_SESSION_5_LIFECYCLE_REVIEW",
        "allowed_mismatches": ["holding"],
        "rebaseline_authorized": False,
    }
    spec = {
        "order_book_id": "ob-1",
        "instrument": "Shop Test",
        "ticker": "SHOP",
        "venue": "NYSE",
        "holding": 9,
        "active_buy_volume": 0,
        "active_sell_volume": 0,
        "active_buy_count": 0,
        "active_sell_count": 0,
        "open_buy_volume": 0,
        "open_sell_volume": 0,
        "open_buy_count": 0,
        "open_sell_count": 0,
        "strategy_class": "GROWTH_CORE",
        "horizon": "6-24m",
        "thesis": "Reviewed post-event thesis.",
        "gate": "Wait for a regular-session reversal.",
        "audit_status": "PENDING_EVENT_REDESIGN",
        "recommendation": "Keep the review dormant.",
        "priority": "B",
        "bucket": "DORMANT_EVENT_REDESIGN",
        "stance": "Retain reviewed exposure.",
        "next_gate": "Review after the event.",
        "protection_classification": "CORE_HOLD_EXCEPTION",
        "protection_reason": (
            "The reviewed growth core deliberately has no mechanical SELL stop."
        ),
        "no_stop_exception_evidence": _typed_no_stop_evidence(),
        "audit_exception": audit_exception,
        "source_snapshot_at": "2026-08-14T14:00:00+02:00",
    }
    initial = app.execute_mcp_tool(
        "avanza_position_strategy_register_batch",
        {
            "account_id": "acc-1",
            "items": [spec],
            "confirm": True,
        },
    )
    assert initial["ok"] is False
    assert initial["position_strategy"][
        "protection_classification_complete"
    ] is True
    assert initial["position_strategy"]["broker_sell_protected"] is False
    assert initial["position_strategy"]["protection_complete"] is False

    live_holding["value"] = 1
    updated = {
        **spec,
        "holding": 1,
        "audit_status": "POST_MANUAL_EXIT_EXTENDED_RESIDUAL_ONLY",
        "recommendation": "Keep the marker and locked residual only.",
        "bucket": "POST_EVENT_LOCKED_DEEP_RESIDUAL",
        "stance": "Retain one marker share.",
        "next_gate": "Review only after a regular-session reversal.",
        "protection_classification": "MARKER_EXCEPTION",
        "protection_reason": (
            "The live post-exit exposure is one marker share without a SELL stop."
        ),
        "preserve_audit_exception_fingerprint": True,
    }
    updated.pop("no_stop_exception_evidence")
    dry_run = app.execute_mcp_tool(
        "avanza_position_strategy_register_batch",
        {"account_id": "acc-1", "items": [updated]},
    )
    assert dry_run["dry_run"] is True
    assert dry_run["broker_mutation"] is False
    assert dry_run["items"][0]["recorded_holding_after_write"] == 9
    assert (
        dry_run["items"][0]["preserve_audit_exception_fingerprint"] is True
    )

    confirmed = app.execute_mcp_tool(
        "avanza_position_strategy_register_batch",
        {
            "account_id": "acc-1",
            "items": [updated],
            "confirm": True,
        },
    )
    assert confirmed["broker_mutation"] is False
    assert confirmed["registered_count"] == 1
    assert confirmed["ok"] is False
    audit = confirmed["position_strategy"]
    assert audit["acknowledged_mismatch_count"] == 1
    assert audit["unresolved_mismatch_count"] == 0
    assert audit["complete"] is False
    assert audit["governance_complete"] is True
    assert audit["governance_review_eligible"] is True
    assert audit["protection_complete"] is True
    row = audit["positions"][0]
    assert row["recorded_live_state"]["holding"] == 9
    assert (
        row["position_strategy"]["audit_status"]
        == "POST_MANUAL_EXIT_EXTENDED_RESIDUAL_ONLY"
    )
    assert app.live_trading_allowed_for_session is False

    restarted = AvanzaTradingTui()
    restarted.avanza = FakeAvanza()
    restarted.selected_account_id = "acc-1"
    restarted.active_session_id = "darkcell"
    after_restart = restarted.execute_mcp_tool(
        "avanza_position_strategy_audit",
        {"account_id": "acc-1"},
    )
    restarted_row = after_restart["position_strategy"]["positions"][0]
    assert restarted_row["recorded_live_state"]["holding"] == 9
    assert (
        restarted_row["position_strategy"]["audit_status"]
        == "POST_MANUAL_EXIT_EXTENDED_RESIDUAL_ONLY"
    )
    assert after_restart["position_strategy"]["unresolved_mismatch_count"] == 0
    assert after_restart["complete"] is False
    assert after_restart["governance_complete"] is True
    assert after_restart["governance_review_eligible"] is True


def test_mcp_market_movers_uses_avanza_endpoint_and_filters(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    calls = {"post": 0, "get": 0}

    def fake_private_post(_avanza, path, body=None):
        calls["post"] += 1
        assert path == "/_api/market-stock-filter/stocks/gainers-losers"
        assert body["filter"]["countryCodes"] == ["SE"]
        return {
            "numberOfGainers": 2,
            "numberOfLosers": 1,
            "numberOfNeutrals": 0,
            "gainers": [
                {
                    "orderBookId": "1",
                    "name": "HANZA",
                    "countryCode": "SE",
                    "currency": "SEK",
                    "lastPrice": 75.0,
                    "oneDayChangePercent": 4.2,
                    "totalValueTraded": 5_000_000,
                },
                {
                    "orderBookId": "2",
                    "name": "Illiquid",
                    "countryCode": "SE",
                    "currency": "SEK",
                    "lastPrice": 1.0,
                    "oneDayChangePercent": 12.0,
                    "totalValueTraded": 100,
                },
            ],
            "losers": [
                {
                    "orderBookId": "3",
                    "name": "Loser AB",
                    "countryCode": "SE",
                    "currency": "SEK",
                    "lastPrice": 44.0,
                    "oneDayChangePercent": -3.1,
                    "totalValueTraded": 4_000_000,
                }
            ],
        }

    def fake_private_get(_avanza, path, options=None):
        calls["get"] += 1
        _ = options
        assert path == "/_api/market-stock-filter/stocks/filter-options"
        return {"marketPlaces": ["se.xsto.large cap stockholm"]}

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_post", fake_private_post)
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", fake_private_get)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool(
        "avanza_market_movers",
        {"countryCodes": ["SE"], "min_total_value_traded": 1_000_000, "limit": 10},
    )
    assert result["numberOfGainers"] == 2
    assert result["gainers"][0]["name"] == "HANZA"
    assert result["gainers"][0]["currency_source"] == "AVANZA_MOVERS_EXPLICIT_CURRENCY"
    assert result["gainers"][0]["currency_verified"] is True
    assert app.orderbook_metadata_by_id["1"]["currency_source"] == "AVANZA_MOVERS_EXPLICIT_CURRENCY"
    assert app.orderbook_metadata_by_id["1"]["currency_verified"] is True
    assert all(float(item["total_value_traded"] or 0.0) >= 1_000_000 for item in result["gainers"])
    assert result["losers"][0]["orderbook_id"] == "3"
    assert "filter_options" in result
    assert calls["post"] == 1
    assert calls["get"] == 1


def test_mcp_market_movers_supports_market_place_filter(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    captured = {}

    def fake_private_post(_avanza, path, body=None):
        captured["path"] = path
        captured["body"] = body
        return {"gainers": [], "losers": [], "numberOfGainers": 0, "numberOfLosers": 0, "numberOfNeutrals": 0}

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_post", fake_private_post)
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {"marketPlaces": []})

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.execute_mcp_tool(
        "avanza_market_movers",
        {
            "countryCodes": ["SE"],
            "marketPlaces": ["se.xsto.large cap stockholm"],
            "min_price": 5,
            "min_total_value_traded": 5_000_000,
            "limit": 10,
        },
    )
    assert captured["path"] == "/_api/market-stock-filter/stocks/gainers-losers"
    assert captured["body"]["filter"]["marketPlaces"] == ["se.xsto.large cap stockholm"]


def test_mcp_index_constituents_omxs30_shape(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    fake_rows = [
        {
            "orderBookId": str(1000 + index),
            "name": f"Stock {index}",
            "countryCode": "SE",
            "currency": "SEK" if index == 1 else None,
            "changePercent": index / 10.0,
            "tickerSymbol": f"S{index}",
        }
        for index in range(1, 31)
    ]

    def fake_private_get(_avanza, path, options=None):
        _ = options
        assert path == "/_api/market-index/19002/constituents"
        return fake_rows

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", fake_private_get)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("avanza_index_constituents", {"index_id": "19002", "index_name": "OMXS30"})
    assert result["index_id"] == "19002"
    assert result["index_name"] == "OMXS30"
    assert result["constituent_count"] == 30
    assert len(result["constituents"]) == 30
    first = result["constituents"][0]
    assert first["orderbook_id"] == "1001"
    assert first["name"] == "Stock 1"
    assert first["country_code"] == "SE"
    assert first["ticker"] == "S1"
    assert first["currency_source"] == "AVANZA_INDEX_EXPLICIT_CURRENCY"
    assert first["currency_verified"] is True
    assert app.orderbook_metadata_by_id["1001"]["currency_source"] == "AVANZA_INDEX_EXPLICIT_CURRENCY"
    assert app.orderbook_metadata_by_id["1001"]["currency_verified"] is True


def test_mcp_index_constituents_include_quotes_and_spread(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, order_book_id):
            return {
                "quote": {
                    "last": 100.0 + int(order_book_id),
                    "buy": 99.5 + int(order_book_id),
                    "sell": 100.5 + int(order_book_id),
                }
            }

    def fake_private_get(_avanza, path, options=None):
        _ = options
        assert path == "/_api/market-index/19002/constituents"
        return [
            {"orderBookId": "2001", "name": "Volvo B", "countryCode": "SE", "tickerSymbol": "VOLV B"},
            {"orderBookId": "2002", "name": "NVIDIA", "countryCode": "US", "tickerSymbol": "NVDA"},
        ]

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", fake_private_get)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool(
        "avanza_index_constituents",
        {"index_id": "19002", "include_quotes": True, "include_spread": True},
    )
    assert result["constituent_count"] == 2
    rows = {row["orderbook_id"]: row for row in result["constituents"]}
    assert rows["2001"]["last"] == 2101.0
    assert rows["2001"]["bid"] == 2100.5
    assert rows["2001"]["ask"] == 2101.5
    assert rows["2001"]["spread_absolute"] == pytest.approx(1.0)
    assert rows["2001"]["spread_percent"] == pytest.approx((1.0 / 2100.5) * 100.0)


def test_mcp_search_stock_normalizes_last_price_scale_to_bid_ask():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def search_for_stock(self, query, _limit):
            q = str(query).upper()
            if "VOLV" in q:
                return {"stocks": [{"name": "Volvo B", "tickerSymbol": "VOLV B", "id": "5269", "lastPrice": 31600.0}]}
            if "HANZA" in q:
                return {"stocks": [{"name": "HANZA", "tickerSymbol": "HANZA", "id": "5401", "lastPrice": 17520.0}]}
            if "NVIDIA" in q:
                return {"stocks": [{"name": "NVIDIA", "tickerSymbol": "NVDA", "id": "804998", "lastPrice": 19848.0}]}
            return {"stocks": []}

        def get_market_data(self, order_book_id):
            prices = {
                "5269": {"quote": {"buy": 316.0, "sell": 316.2, "last": 316.1}},
                "5401": {"quote": {"buy": 175.1, "sell": 175.3, "last": 175.2}},
                "804998": {"quote": {"buy": 198.4, "sell": 198.6, "last": 198.5}},
            }
            return prices[order_book_id]

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    for query in ("VOLV B", "HANZA", "NVIDIA"):
        result = app.execute_mcp_tool("avanza_search_stock", {"query": query, "limit": 5})
        first = result["results"][0]
        assert first["last_price"] is not None
        assert first["bid"] is not None
        assert first["ask"] is not None
        mid = (first["bid"] + first["ask"]) / 2.0
        assert first["last_price"] == pytest.approx(mid, rel=0.02)


def test_mcp_airbus_currency_uses_authoritative_market_guide_listing(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def search_for_stock(self, _query, _limit):
            return {
                "stocks": [
                    {
                        "name": "Airbus SE (AIR)",
                        "tickerSymbol": "AIR",
                        "id": "745811",
                        "marketPlaceName": "Euronext Paris",
                        "countryCode": "FR",
                        "instrumentType": "stock",
                    }
                ]
            }

        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 189.08, "buy": 188.7, "sell": 190.0}}

    def fake_private_get(_avanza, path, options=None):
        assert path == "/_api/market-guide/stock/745811"
        assert options == {}
        return {
            "orderbookId": "745811",
            "name": "Airbus SE",
            "type": "STOCK",
            "listing": {
                "tickerSymbol": "AIR",
                "countryCode": "FR",
                "currency": "EUR",
                "marketPlaceName": "Euronext Paris",
            },
        }

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", fake_private_get)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()

    search = app.execute_mcp_tool("avanza_search_stock", {"query": "Airbus", "limit": 5})
    assert search["results"][0]["currency"] == "EUR"
    assert search["results"][0]["currency_source"] == "MARKET_GUIDE_LISTING_CURRENCY"
    assert search["results"][0]["currency_verified"] is True
    quote = app.execute_mcp_tool(
        "avanza_orderbook_quotes",
        {"orderbook_ids": ["745811"], "refresh": False},
    )["quotes"][0]
    assert quote["currency"] == "EUR"
    assert quote["currency_source"] == "MARKET_GUIDE_LISTING_CURRENCY"
    assert quote["currency_verified"] is True


def test_mcp_monetary_stop_fails_closed_when_currency_is_unresolved(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 100.0, "buy": 99.0, "sell": 101.0}}

        def search_for_stock(self, _query, _limit):
            return {"stocks": []}

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    preview = {
        "account_id": "acc-1",
        "order_book_id": "ob-unknown",
        "stop_loss_trigger": {"value_type": "MONETARY"},
        "stop_loss_order_event": {"price_type": "MONETARY", "valid_days": 1},
    }

    warnings = app.apply_stoploss_valid_days_safety(preview, live=False)
    assert preview.get("currency") is None
    assert any("cannot be interpreted safely" in warning for warning in warnings)
    with pytest.raises(ValueError, match="currency is unresolved"):
        app.apply_stoploss_valid_days_safety(preview, live=True)


def test_mcp_monetary_stop_rejects_heuristic_only_currency(monkeypatch):
    from avanza_mcp.market_data import merged_orderbook_metadata
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _order_book_id):
            return {
                "marketPlaceName": "NASDAQ",
                "countryCode": "US",
                "quote": {"last": 100.0, "buy": 99.0, "sell": 101.0},
            }

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.orderbook_metadata_by_id["ob-heuristic"] = merged_orderbook_metadata(
        {},
        {"orderbook_id": "ob-heuristic", "market": "NASDAQ", "country_code": "US"},
    )
    app.orderbook_metadata_checked_at["ob-heuristic"] = datetime.now()
    preview = {
        "account_id": "acc-1",
        "order_book_id": "ob-heuristic",
        "stop_loss_trigger": {"value_type": "MONETARY"},
        "stop_loss_order_event": {"price_type": "MONETARY", "valid_days": 1},
    }

    with pytest.raises(ValueError, match="USD is unverified.*MARKET_COUNTRY_INFERENCE"):
        app.apply_stoploss_valid_days_safety(preview, live=True)
    assert preview["currency"] == "USD"
    assert preview["currency_source"] == "MARKET_COUNTRY_INFERENCE"
    assert preview["currency_verified"] is False


def _static_currency_failure_avanza():
    class FakeAvanza:
        def __init__(self):
            self.placed = 0

        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 100.0, "buy": 99.0, "sell": 101.0}}

        def search_for_stock(self, _query, _limit):
            return {"stocks": []}

        def place_stop_loss_order(self, **_kwargs):
            self.placed += 1
            return {"stoplossOrderId": "must-not-place"}

    return FakeAvanza()


def _static_currency_monetary_stop_fields(*, confirm: bool = False) -> dict[str, Any]:
    return {
        "account_id": "acc-1",
        "order_book_id": "5269",
        "trigger_type": "less-or-equal",
        "trigger_value": 95,
        "trigger_value_type": "monetary",
        "valid_until": TEST_VALID_UNTIL,
        "order_type": "sell",
        "order_price": 94,
        "order_price_type": "monetary",
        "volume": 2,
        "order_valid_days": 1,
        "strategy_intent": "PROFIT_PROTECTION",
        "strategy_reason": "Regression guard for static currency provenance.",
        "confirm": confirm,
    }


def test_mcp_live_monetary_stop_rejects_static_known_currency_without_remote_readback(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    fake = _static_currency_failure_avanza()
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
    app = AvanzaTradingTui()
    register_synthetic_tenant(app, fake)
    app.mcp_write_enabled = True
    app.set_account_live_authorization(True, account_id="acc-1", tenant_session_id=app.active_session_id)
    app.paper_mode_enabled = False

    with pytest.raises(ValueError, match="SEK is unverified.*KNOWN_ORDERBOOK_METADATA"):
        app.execute_mcp_tool(
            "avanza_stoploss_set",
            _static_currency_monetary_stop_fields(confirm=True),
        )
    assert fake.placed == 0


def test_tui_live_submit_rejects_static_known_currency_without_remote_readback(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    fake = _static_currency_failure_avanza()
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
    app = AvanzaTradingTui()
    app.avanza = fake
    monkeypatch.setattr(app, "ensure_stoploss_strategy_registry_writable", lambda: None)
    trigger, order_event, preview = build_stop_loss_preview(
        _static_currency_monetary_stop_fields()
    )

    with pytest.raises(ValueError, match="SEK is unverified.*KNOWN_ORDERBOOK_METADATA"):
        app.submit_live_stop_loss(trigger, order_event, preview, source="tui")
    assert fake.placed == 0


def test_authoritative_market_guide_currency_overrides_inference():
    from avanza_mcp.market_data import metadata_from_market_guide_payload, merged_orderbook_metadata

    inferred = merged_orderbook_metadata(
        {},
        {"orderbook_id": "745811", "market": "NASDAQ", "country_code": "US"},
    )
    assert inferred["currency"] == "USD"
    assert inferred["currency_verified"] is False

    authoritative = metadata_from_market_guide_payload(
        "745811",
        {
            "orderbookId": "745811",
            "currency": "EUR",
            "listing": {
                "currency": "EUR",
                "marketPlaceName": "NASDAQ",
                "countryCode": "US",
            },
        },
    )
    merged = merged_orderbook_metadata(inferred, authoritative)
    assert merged["currency"] == "EUR"
    assert merged["currency_source"] == "MARKET_GUIDE_LISTING_CURRENCY"
    assert merged["currency_verified"] is True


def test_currency_without_provenance_is_unverified():
    from avanza_mcp.market_data import currency_metadata_evidence, merged_orderbook_metadata

    assert currency_metadata_evidence({"currency": "EUR"}) == (
        "EUR",
        "UNSPECIFIED_METADATA_CURRENCY",
        False,
    )
    merged = merged_orderbook_metadata({}, {"currency": "EUR"})
    assert merged["currency"] == "EUR"
    assert merged["currency_source"] == "UNSPECIFIED_METADATA_CURRENCY"
    assert merged["currency_verified"] is False


def test_currency_verified_requires_literal_true_allowlisted_source_and_orderbook_parity():
    from avanza_mcp.market_data import broker_verified_currency_metadata, currency_metadata_evidence

    base = {
        "orderbook_id": "ob-proof",
        "currency": "EUR",
        "currency_source": "MARKET_GUIDE_LISTING_CURRENCY",
        "currency_orderbook_id": "ob-proof",
    }
    assert currency_metadata_evidence({**base, "currency_verified": "false"}) == (
        "EUR",
        "MARKET_GUIDE_LISTING_CURRENCY",
        False,
    )
    minted = broker_verified_currency_metadata(
        currency="EUR",
        source="MARKET_GUIDE_LISTING_CURRENCY",
        orderbook_id="ob-proof",
        raw_payload={"orderbookId": "ob-proof", "listing": {"currency": "EUR"}},
        observed_orderbook_ids=["ob-proof"],
    )
    assert currency_metadata_evidence(
        {"orderbook_id": "ob-proof", **minted, "currency_verified": "false"}
    ) == ("EUR", "MARKET_GUIDE_LISTING_CURRENCY", False)
    assert currency_metadata_evidence({**base, "currency_verified": True, "currency_source": "FORGED"}) == (
        "EUR",
        "FORGED",
        False,
    )
    assert currency_metadata_evidence({**base, "currency_verified": True, "currency_orderbook_id": "ob-other"}) == (
        "EUR",
        "MARKET_GUIDE_LISTING_CURRENCY",
        False,
    )


def test_plain_dict_cannot_self_assert_verified_broker_currency():
    from avanza_mcp.market_data import currency_metadata_evidence

    assert currency_metadata_evidence(
        {
            "orderbook_id": "ob-forged",
            "currency": "EUR",
            "currency_source": "MARKET_GUIDE_LISTING_CURRENCY",
            "currency_verified": True,
            "currency_orderbook_id": "ob-forged",
        }
    ) == ("EUR", "MARKET_GUIDE_LISTING_CURRENCY", False)
    assert currency_metadata_evidence(
        {
            "orderbook_id": "ob-forged",
            "currency": "EUR",
            "currency_source": "MARKET_GUIDE_LISTING_CURRENCY",
            "currency_verified": True,
            "currency_orderbook_id": "ob-forged",
            "_currency_evidence_payload_sha256": "a" * 64,
            "_currency_evidence_token": "b" * 64,
        }
    ) == ("EUR", "MARKET_GUIDE_LISTING_CURRENCY", False)


def test_invalid_currency_code_is_unresolved_and_surfaced():
    from avanza_mcp.market_data import merged_orderbook_metadata

    merged = merged_orderbook_metadata(
        {},
        {
            "orderbook_id": "ob-invalid",
            "currency": "NOT_A_CURRENCY",
            "currency_source": "MARKET_GUIDE_LISTING_CURRENCY",
            "currency_verified": True,
            "currency_orderbook_id": "ob-invalid",
        },
    )

    assert merged.get("currency") is None
    assert merged["currency_verified"] is False
    assert merged["currency_source"] == "UNRESOLVED"
    assert {item["type"] for item in merged["currency_conflicts"]} == {"INVALID_CURRENCY_CODE"}


def test_market_guide_rejects_raw_orderbook_identity_mismatch():
    from avanza_mcp.market_data import metadata_from_market_guide_payload

    metadata = metadata_from_market_guide_payload(
        "ob-requested",
        {
            "orderbookId": "ob-foreign",
            "name": "Wrong Listing",
            "listing": {"currency": "EUR"},
        },
    )

    assert metadata["currency"] == "EUR"
    assert metadata["currency_verified"] is False
    assert metadata["currency_orderbook_id"] == "ob-foreign"
    assert metadata["currency_conflicts"] == [
        {
            "type": "ORDERBOOK_ID_MISMATCH",
            "requested_orderbook_id": "ob-requested",
            "payload_orderbook_ids": ["ob-foreign"],
            "source": "MARKET_GUIDE_LISTING_CURRENCY",
        }
    ]


def test_market_guide_rejects_nested_listing_id_mismatch_even_when_top_level_matches():
    from avanza_mcp.market_data import metadata_from_market_guide_payload

    metadata = metadata_from_market_guide_payload(
        "ob-requested",
        {
            "orderbookId": "ob-requested",
            "name": "Conflicted Listing",
            "listing": {"orderbookId": "ob-foreign", "currency": "EUR"},
        },
    )

    assert metadata["currency"] == "EUR"
    assert metadata["currency_verified"] is False
    assert metadata["currency_conflicts"][0]["payload_orderbook_ids"] == [
        "ob-requested",
        "ob-foreign",
    ]


def _assert_conflicted_currency_rejected_by_live_guard(
    metadata,
    orderbook_id,
    expected_conflict="ORDERBOOK_ID_MISMATCH",
):
    from avanza_mcp.stoploss_rules import enforce_stoploss_currency_safety

    assert metadata["currency_verified"] is False
    assert any(item["type"] == expected_conflict for item in metadata["currency_conflicts"])
    preview = {
        "order_book_id": orderbook_id,
        "stop_loss_trigger": {"value_type": "MONETARY"},
        "stop_loss_order_event": {"price_type": "MONETARY"},
    }
    with pytest.raises(ValueError, match="is unverified|is unresolved"):
        enforce_stoploss_currency_safety(preview, metadata, live=True)


def test_market_guide_rejects_foreign_stock_orderbook_when_top_level_matches():
    from avanza_mcp.market_data import metadata_from_market_guide_payload

    metadata = metadata_from_market_guide_payload(
        "ob-requested",
        {
            "orderbookId": "ob-requested",
            "stock": {"orderbookId": "ob-foreign"},
            "listing": {"currency": "EUR"},
        },
    )

    assert metadata["currency_conflicts"][0]["payload_orderbook_ids"] == ["ob-requested", "ob-foreign"]
    _assert_conflicted_currency_rejected_by_live_guard(metadata, "ob-requested")


def test_market_data_rejects_foreign_nested_orderbook_when_top_level_matches(monkeypatch):
    from avanza_mcp.records import stoploss_instrument_metadata

    class FakeAvanza:
        def get_market_data(self, _orderbook_id):
            return {
                "orderbookId": "ob-requested",
                "orderbook": {"id": "ob-foreign"},
                "quote": {"currency": "EUR", "last": 100.0},
            }

        def search_for_stock(self, _query, _limit):
            return {"stocks": []}

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
    metadata = stoploss_instrument_metadata(FakeAvanza(), "ob-requested")

    assert metadata["currency_conflicts"][0]["payload_orderbook_ids"] == ["ob-requested", "ob-foreign"]
    _assert_conflicted_currency_rejected_by_live_guard(metadata, "ob-requested")


def test_search_rejects_foreign_nested_orderbook_when_top_level_matches():
    from avanza_mcp.records import normalized_search_rows

    metadata = normalized_search_rows(
        [{
            "id": "ob-requested",
            "orderbook": {"orderbookId": "ob-foreign"},
            "name": "Conflicted Search",
            "currency": "EUR",
        }]
    )[0]

    assert metadata["currency_conflicts"][0]["payload_orderbook_ids"] == ["ob-requested", "ob-foreign"]
    _assert_conflicted_currency_rejected_by_live_guard(metadata, "ob-requested")


@pytest.mark.parametrize("adapter", ["movers", "index"])
def test_mover_and_index_reject_foreign_nested_orderbook_when_top_level_matches(adapter):
    from avanza_mcp.records import index_constituent_row, movers_rows_from_payload

    payload = {
        "orderBookId": "ob-requested",
        "orderbook": {"id": "ob-foreign", "currency": "EUR"},
        "name": "Conflicted Market Row",
        "currency": "EUR",
    }
    metadata = movers_rows_from_payload([payload])[0] if adapter == "movers" else index_constituent_row(payload)

    assert metadata["currency_conflicts"][0]["payload_orderbook_ids"] == ["ob-requested", "ob-foreign"]
    _assert_conflicted_currency_rejected_by_live_guard(metadata, "ob-requested")


@pytest.mark.parametrize(
    "conflict_type",
    [
        "ORDERBOOK_ID_MISMATCH",
        "ORDERBOOK_IDENTITY_TRAVERSAL_LIMIT",
        "CURRENCY_BRANCH_UNBOUND",
        "CURRENCY_BRANCH_AMBIGUOUS",
        "CURRENCY_CROSS_BRANCH_CONFLICT",
        "CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
        "CURRENCY_EVIDENCE_SERIALIZATION_FAILED",
    ],
)
def test_identity_conflict_demotes_previously_verified_currency_tuple(conflict_type):
    from avanza_mcp.market_data import broker_verified_currency_metadata, merged_orderbook_metadata

    verified = {
        "orderbook_id": "ob-requested",
        **broker_verified_currency_metadata(
            currency="EUR",
            source="MARKET_GUIDE_LISTING_CURRENCY",
            orderbook_id="ob-requested",
            raw_payload={"orderbookId": "ob-requested", "listing": {"currency": "EUR"}},
            observed_orderbook_ids=["ob-requested"],
        ),
    }
    conflicted = merged_orderbook_metadata(
        verified,
        {
            "orderbook_id": "ob-requested",
            "currency": "EUR",
            "currency_source": "MARKET_DATA_EXPLICIT_CURRENCY",
            "currency_verified": False,
            "currency_orderbook_id": "ob-requested",
            "currency_conflicts": [{
                "type": conflict_type,
                "requested_orderbook_id": "ob-requested",
                "payload_orderbook_ids": ["ob-requested", "ob-foreign"],
                "source": "MARKET_DATA_EXPLICIT_CURRENCY",
            }],
        },
    )

    _assert_conflicted_currency_rejected_by_live_guard(
        conflicted,
        "ob-requested",
        expected_conflict=conflict_type,
    )


@pytest.mark.parametrize("adapter", ["guide", "market", "search", "movers", "index"])
def test_deep_relation_orderbook_identity_conflict_fails_closed(monkeypatch, adapter):
    from avanza_mcp.market_data import metadata_from_market_guide_payload
    from avanza_mcp.records import (
        index_constituent_row,
        movers_rows_from_payload,
        normalized_search_rows,
        stoploss_instrument_metadata,
    )

    if adapter == "guide":
        metadata = metadata_from_market_guide_payload(
            "ob-requested",
            {
                "orderbookId": "ob-requested",
                "stock": {"security": {"orderbookId": "ob-foreign"}},
                "listing": {"currency": "EUR"},
            },
        )
    elif adapter == "market":
        class FakeAvanza:
            def get_market_data(self, _orderbook_id):
                return {
                    "orderbookId": "ob-requested",
                    "quote": {
                        "currency": "EUR",
                        "security": {"orderbookId": "ob-foreign"},
                    },
                }

            def search_for_stock(self, _query, _limit):
                return {"stocks": []}

        monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
        metadata = stoploss_instrument_metadata(FakeAvanza(), "ob-requested")
    elif adapter == "search":
        metadata = normalized_search_rows([{
            "orderbookId": "ob-requested",
            "currency": "EUR",
            "stock": {"security": {"orderbookId": "ob-foreign"}},
        }])[0]
    else:
        payload = {
            "orderbookId": "ob-requested",
            "currency": "EUR",
            "orderbook": {"security": {"orderbookId": "ob-foreign"}},
        }
        metadata = movers_rows_from_payload([payload])[0] if adapter == "movers" else index_constituent_row(payload)

    assert metadata["currency_conflicts"][0]["payload_orderbook_ids"] == ["ob-requested", "ob-foreign"]
    _assert_conflicted_currency_rejected_by_live_guard(metadata, "ob-requested")


@pytest.mark.parametrize(
    "nested",
    [
        {"stock": [{"orderbookId": "ob-foreign"}]},
        {"stock": [{"OrderBookId": "ob-foreign"}]},
    ],
)
def test_list_and_key_case_orderbook_identity_conflicts_fail_closed(nested):
    from avanza_mcp.records import normalized_search_rows

    metadata = normalized_search_rows([{
        "OrderBookId": "ob-requested",
        "currency": "EUR",
        **nested,
    }])[0]

    assert metadata["currency_conflicts"][0]["payload_orderbook_ids"] == ["ob-requested", "ob-foreign"]
    _assert_conflicted_currency_rejected_by_live_guard(metadata, "ob-requested")


def test_unrelated_stock_generic_id_is_not_an_orderbook_mismatch():
    from avanza_mcp.market_data import metadata_from_market_guide_payload

    metadata = metadata_from_market_guide_payload(
        "ob-requested",
        {
            "orderbookId": "ob-requested",
            "stock": {"id": "stock-record-id"},
            "listing": {"id": "listing-record-id", "currency": "EUR"},
        },
    )

    assert metadata["currency_verified"] is True
    assert not any(item["type"] == "ORDERBOOK_ID_MISMATCH" for item in metadata["currency_conflicts"])


@pytest.mark.parametrize("limit_kind", ["depth", "nodes"])
def test_orderbook_identity_traversal_bounds_fail_closed(limit_kind):
    from avanza_mcp.records import normalized_search_rows

    payload = {"orderbookId": "ob-requested", "currency": "EUR"}
    if limit_kind == "depth":
        branch = payload
        for _ in range(12):
            branch["security"] = {}
            branch = branch["security"]
    else:
        payload["stock"] = [{"name": f"row-{index}"} for index in range(300)]

    metadata = normalized_search_rows([payload])[0]

    assert metadata["currency_verified"] is False
    assert any(item["type"] == "ORDERBOOK_IDENTITY_TRAVERSAL_LIMIT" for item in metadata["currency_conflicts"])
    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="ORDERBOOK_IDENTITY_TRAVERSAL_LIMIT",
    )


@pytest.mark.parametrize(
    "adapter",
    [
        "search_root",
        "market_quote",
        "guide_listing",
        "movers_root",
        "movers_orderbook",
        "index_root",
        "index_orderbook",
    ],
)
def test_duplicate_case_currency_at_selected_branch_is_ambiguous(monkeypatch, adapter):
    from avanza_mcp.market_data import metadata_from_market_guide_payload
    from avanza_mcp.records import (
        index_constituent_row,
        movers_rows_from_payload,
        normalized_search_rows,
        stoploss_instrument_metadata,
    )

    if adapter == "search_root":
        metadata = normalized_search_rows([{
            "orderbookId": "ob-requested",
            "currency": "EUR",
            "Currency": "USD",
        }])[0]
    elif adapter == "market_quote":
        class FakeAvanza:
            def get_market_data(self, _orderbook_id):
                return {
                    "orderbookId": "ob-requested",
                    "quote": {"currency": "EUR", "Currency": "USD"},
                }

            def search_for_stock(self, _query, _limit):
                return {"stocks": []}

        monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
        metadata = stoploss_instrument_metadata(FakeAvanza(), "ob-requested")
    elif adapter == "guide_listing":
        metadata = metadata_from_market_guide_payload(
            "ob-requested",
            {
                "orderbookId": "ob-requested",
                "listing": {"currency": "EUR", "Currency": "USD"},
            },
        )
    else:
        nested = adapter.endswith("orderbook")
        payload = {"orderbookId": "ob-requested"}
        target = {"currency": "EUR", "Currency": "USD"}
        if nested:
            payload["orderbook"] = target
        else:
            payload.update(target)
        metadata = (
            movers_rows_from_payload([payload])[0]
            if adapter.startswith("movers")
            else index_constituent_row(payload)
        )

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_BRANCH_AMBIGUOUS",
    )


@pytest.mark.parametrize("adapter", ["guide", "market", "search", "movers", "index"])
def test_cross_branch_currency_conflict_fails_closed(monkeypatch, adapter):
    from avanza_mcp.market_data import metadata_from_market_guide_payload
    from avanza_mcp.records import (
        index_constituent_row,
        movers_rows_from_payload,
        normalized_search_rows,
        stoploss_instrument_metadata,
    )

    if adapter == "guide":
        metadata = metadata_from_market_guide_payload(
            "ob-requested",
            {
                "orderbookId": "ob-requested",
                "listing": {"currency": "EUR", "orderbookId": "ob-requested"},
                "quote": {"currency": "USD", "orderbookId": "ob-requested"},
            },
        )
    elif adapter == "market":
        class FakeAvanza:
            def get_market_data(self, _orderbook_id):
                return {
                    "orderbookId": "ob-requested",
                    "currency": "USD",
                    "quote": {"currency": "EUR", "orderbookId": "ob-requested"},
                }

            def search_for_stock(self, _query, _limit):
                return {"stocks": []}

        monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
        metadata = stoploss_instrument_metadata(FakeAvanza(), "ob-requested")
    elif adapter == "search":
        metadata = normalized_search_rows([{
            "orderbookId": "ob-requested",
            "currency": "EUR",
            "quote": {"currency": "USD", "orderbookId": "ob-requested"},
        }])[0]
    else:
        payload = {
            "orderbookId": "ob-requested",
            "currency": "EUR",
            "orderbook": {"currency": "USD", "id": "ob-requested"},
        }
        metadata = (
            movers_rows_from_payload([payload])[0]
            if adapter == "movers"
            else index_constituent_row(payload)
        )

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_CROSS_BRANCH_CONFLICT",
    )


def test_same_currency_across_distinct_pinned_branches_is_allowed():
    from avanza_mcp.market_data import metadata_from_market_guide_payload

    metadata = metadata_from_market_guide_payload(
        "ob-requested",
        {
            "orderbookId": "ob-requested",
            "listing": {"currency": "EUR", "orderbookId": "ob-requested"},
            "quote": {"currency": "EUR", "orderbookId": "ob-requested"},
        },
    )

    assert metadata["currency_verified"] is True
    assert not any(
        item["type"] == "CURRENCY_CROSS_BRANCH_CONFLICT"
        for item in metadata["currency_conflicts"]
    )


def test_untraversed_cycle_non_json_failure_is_fatal():
    from avanza_mcp.records import normalized_search_rows

    metadata_branch = {}
    metadata_branch["self"] = metadata_branch
    metadata = normalized_search_rows([{
        "orderbookId": "ob-requested",
        "currency": "EUR",
        "metadata": metadata_branch,
    }])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


class _ExplosiveStringObject:
    def __str__(self):
        raise RuntimeError("must not stringify untrusted payload objects")

    def __bool__(self):
        raise RuntimeError("must not test untrusted payload truthiness")


class _ExplosiveDict(dict):
    def get(self, *_args, **_kwargs):
        raise RuntimeError("must not access untrusted mapping subclasses")

    def items(self):
        raise RuntimeError("must not iterate untrusted mapping subclasses")

    def __bool__(self):
        raise RuntimeError("must not test untrusted mapping truthiness")


class _ExplosiveList(list):
    def __iter__(self):
        raise RuntimeError("must not iterate untrusted list subclasses")

    def __bool__(self):
        raise RuntimeError("must not test untrusted list truthiness")


@pytest.mark.parametrize("recognized_branch", [False, True])
def test_custom_object_payload_is_rejected_without_stringification(recognized_branch):
    from avanza_mcp.records import normalized_search_rows

    payload = {"orderbookId": "ob-requested", "currency": "EUR"}
    if recognized_branch:
        payload["quote"] = {"metadata": _ExplosiveStringObject()}
    else:
        payload["metadata"] = _ExplosiveStringObject()

    metadata = normalized_search_rows([payload])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


@pytest.mark.parametrize("invalid_value", [b"bytes", {"set"}, ("tuple",)])
def test_non_json_container_values_fail_closed(invalid_value):
    from avanza_mcp.records import normalized_search_rows

    metadata = normalized_search_rows([{
        "orderbookId": "ob-requested",
        "currency": "EUR",
        "metadata": invalid_value,
    }])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


def test_non_string_object_key_fails_closed():
    from avanza_mcp.records import normalized_search_rows

    metadata = normalized_search_rows([{
        "orderbookId": "ob-requested",
        "currency": "EUR",
        "metadata": {1: "invalid-key"},
    }])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


@pytest.mark.parametrize("invalid_number", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_number_fails_closed(invalid_number):
    from avanza_mcp.records import normalized_search_rows

    metadata = normalized_search_rows([{
        "orderbookId": "ob-requested",
        "currency": "EUR",
        "metadata": {"number": invalid_number},
    }])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


@pytest.mark.parametrize("limit_kind", ["depth", "nodes"])
def test_full_raw_json_validation_bounds_fail_closed(limit_kind):
    from avanza_mcp.records import normalized_search_rows

    payload = {"orderbookId": "ob-requested", "currency": "EUR"}
    if limit_kind == "depth":
        branch = {}
        payload["metadata"] = branch
        for _ in range(70):
            branch["child"] = {}
            branch = branch["child"]
    else:
        payload["metadata"] = [None] * 10_001

    metadata = normalized_search_rows([payload])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


@pytest.mark.parametrize("field", ["currency", "name"])
def test_search_validates_before_accessing_explosive_fields(field):
    from avanza_mcp.records import normalized_search_rows

    payload = {"orderbookId": "ob-requested", "currency": "EUR", "name": "Safe"}
    payload[field] = _ExplosiveStringObject()
    metadata = normalized_search_rows([payload])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


def test_movers_validates_before_accessing_explosive_currency():
    from avanza_mcp.records import movers_rows_from_payload

    metadata = movers_rows_from_payload([{
        "orderbookId": "ob-requested",
        "currency": _ExplosiveStringObject(),
    }])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


def test_index_validates_before_accessing_explosive_name():
    from avanza_mcp.records import index_constituent_row

    metadata = index_constituent_row({
        "orderbookId": "ob-requested",
        "currency": "EUR",
        "name": _ExplosiveStringObject(),
    })

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


@pytest.mark.parametrize("adapter", ["search_dict", "search_list", "movers_list", "index_dict"])
def test_currency_record_adapters_reject_container_subclasses_without_access(adapter):
    from avanza_mcp.records import index_constituent_row, movers_rows_from_payload, normalized_search_rows

    if adapter == "search_dict":
        metadata = normalized_search_rows([_ExplosiveDict(currency="EUR")])[0]
    elif adapter == "search_list":
        metadata = normalized_search_rows(_ExplosiveList([{"currency": "EUR"}]))[0]
    elif adapter == "movers_list":
        metadata = movers_rows_from_payload(_ExplosiveList([{"currency": "EUR"}]))[0]
    else:
        metadata = index_constituent_row(_ExplosiveDict(currency="EUR"))

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


def test_stoploss_market_quote_validates_before_explosive_currency_and_demotes_cache(monkeypatch):
    from avanza_mcp.market_data import broker_verified_currency_metadata
    from avanza_mcp.records import stoploss_instrument_metadata

    verified = {
        "orderbook_id": "ob-requested",
        **broker_verified_currency_metadata(
            currency="EUR",
            source="MARKET_GUIDE_LISTING_CURRENCY",
            orderbook_id="ob-requested",
            raw_payload={"orderbookId": "ob-requested", "listing": {"currency": "EUR"}},
            observed_orderbook_ids=["ob-requested"],
            currency_path=("listing",),
        ),
    }

    class FakeAvanza:
        def get_market_data(self, _orderbook_id):
            return {"orderbookId": "ob-requested", "quote": {"currency": _ExplosiveStringObject()}}

        def search_for_stock(self, _query, _limit):
            return {"stocks": []}

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
    metadata = stoploss_instrument_metadata(FakeAvanza(), "ob-requested", base=verified)

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


def test_huge_integer_orderbook_id_fails_before_decimal_conversion():
    from avanza_mcp.records import normalized_search_rows

    metadata = normalized_search_rows([{
        "orderbookId": 10 ** 10_000,
        "currency": "EUR",
    }])[0]

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )
    assert metadata["currency_conflicts"][0]["reason"] == "INTEGER_MAGNITUDE_LIMIT"


@pytest.mark.parametrize(
    "payload",
    [
        _ExplosiveDict(stocks=[]),
        _ExplosiveList([{"currency": "EUR"}]),
    ],
    ids=["bad-dict", "bad-list"],
)
def test_flattened_search_validates_envelope_before_access(payload):
    from avanza_mcp.records import flattened_search_hits, normalized_search_rows

    rows = normalized_search_rows(flattened_search_hits(payload), query="test")

    _assert_conflicted_currency_rejected_by_live_guard(
        rows[0],
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


@pytest.mark.parametrize(
    "payload",
    [
        _ExplosiveDict(stocks=[]),
        _ExplosiveList([{"currency": "EUR"}]),
    ],
    ids=["bad-dict", "bad-list"],
)
def test_mcp_search_propagates_invalid_envelope_without_access(payload):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def search_for_stock(self, _query, _limit):
            return payload

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("avanza_search_stock", {"query": "test", "limit": 5})

    assert result["count"] == 1
    _assert_conflicted_currency_rejected_by_live_guard(
        result["results"][0],
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


def test_invalid_search_envelope_demotes_cached_stoploss_currency(monkeypatch):
    from avanza_mcp.market_data import broker_verified_currency_metadata
    from avanza_mcp.records import stoploss_instrument_metadata

    verified = {
        "orderbook_id": "ob-requested",
        **broker_verified_currency_metadata(
            currency="EUR",
            source="MARKET_GUIDE_LISTING_CURRENCY",
            orderbook_id="ob-requested",
            raw_payload={"orderbookId": "ob-requested", "listing": {"currency": "EUR"}},
            observed_orderbook_ids=["ob-requested"],
            currency_path=("listing",),
        ),
    }

    class FakeAvanza:
        def get_market_data(self, _orderbook_id):
            return {}

        def search_for_stock(self, _query, _limit):
            return _ExplosiveDict(stocks=[])

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
    metadata = stoploss_instrument_metadata(FakeAvanza(), "ob-requested", base=verified)

    _assert_conflicted_currency_rejected_by_live_guard(
        metadata,
        "ob-requested",
        expected_conflict="CURRENCY_EVIDENCE_NON_JSON_PAYLOAD",
    )


def test_search_currency_conflict_is_atomic_and_authoritative_guide_wins():
    from avanza_mcp.market_data import broker_verified_currency_metadata, merged_orderbook_metadata

    search = {
        "orderbook_id": "ob-conflict",
        **broker_verified_currency_metadata(
            currency="USD",
            source="AVANZA_SEARCH_EXPLICIT_CURRENCY",
            orderbook_id="ob-conflict",
            raw_payload={"id": "ob-conflict", "currency": "USD"},
            observed_orderbook_ids=["ob-conflict"],
        ),
    }
    guide = {
        "orderbook_id": "ob-conflict",
        **broker_verified_currency_metadata(
            currency="EUR",
            source="MARKET_GUIDE_LISTING_CURRENCY",
            orderbook_id="ob-conflict",
            raw_payload={"orderbookId": "ob-conflict", "listing": {"currency": "EUR"}},
            observed_orderbook_ids=["ob-conflict"],
        ),
    }

    merged = merged_orderbook_metadata(search, guide)

    assert (
        merged["currency"],
        merged["currency_source"],
        merged["currency_verified"],
        merged["currency_orderbook_id"],
    ) == ("EUR", "MARKET_GUIDE_LISTING_CURRENCY", True, "ob-conflict")
    assert any(item["type"] == "CURRENCY_SOURCE_CONFLICT" for item in merged["currency_conflicts"])


@pytest.mark.parametrize(
    "metadata, expected_message",
    [
        (
            {
                "orderbook_id": "ob-invalid-live",
                "currency": "NOT_A_CURRENCY",
                "currency_source": "MARKET_GUIDE_LISTING_CURRENCY",
                "currency_verified": True,
                "currency_orderbook_id": "ob-invalid-live",
            },
            "currency is unresolved",
        ),
        (
            {
                "orderbook_id": "ob-forged-bool",
                "currency": "EUR",
                "currency_source": "MARKET_GUIDE_LISTING_CURRENCY",
                "currency_verified": "false",
                "currency_orderbook_id": "ob-forged-bool",
            },
            "EUR is unverified",
        ),
        (
            {
                "orderbook_id": "ob-mismatch",
                "currency": "EUR",
                "currency_source": "MARKET_GUIDE_LISTING_CURRENCY",
                "currency_verified": True,
                "currency_orderbook_id": "ob-other",
            },
            "EUR is unverified",
        ),
    ],
)
def test_shared_live_monetary_guard_rejects_adversarial_currency_provenance(metadata, expected_message):
    from avanza_mcp.stoploss_rules import enforce_stoploss_currency_safety

    preview = {
        "order_book_id": metadata["orderbook_id"],
        "stop_loss_trigger": {"value_type": "MONETARY"},
        "stop_loss_order_event": {"price_type": "MONETARY"},
    }

    with pytest.raises(ValueError, match=expected_message):
        enforce_stoploss_currency_safety(preview, metadata, live=True)
    assert preview["currency_verified"] is False
    if metadata["currency"] == "NOT_A_CURRENCY":
        assert preview["currency_orderbook_id"] is None
        assert any(item["type"] == "INVALID_CURRENCY_CODE" for item in preview["currency_conflicts"])
    else:
        assert preview["currency_orderbook_id"] == metadata["currency_orderbook_id"]
        expected_conflict = (
            "INVALID_CURRENCY_VERIFIED_FLAG"
            if metadata["currency_verified"] == "false"
            else "CURRENCY_ORDERBOOK_ID_MISMATCH"
        )
        assert any(item["type"] == expected_conflict for item in preview["currency_conflicts"])


def test_orderbook_metadata_ttl_only_advances_after_remote_attempt(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.search_calls = 0

        def search_for_stock(self, _query, _limit):
            self.search_calls += 1
            return {
                "stocks": [
                    {
                        "id": "ob-ttl",
                        "name": "TTL Corp (TTL)",
                        "tickerSymbol": "TTL",
                        "marketPlaceName": "NYSE",
                        "countryCode": "US",
                        "currency": "USD",
                        "instrumentType": "STOCK",
                    }
                ]
            }

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()

    first = app.orderbook_metadata_for_quote("ob-ttl", allow_remote_lookup=True)
    first_checked_at = app.orderbook_metadata_checked_at["ob-ttl"]
    second = app.orderbook_metadata_for_quote("ob-ttl", allow_remote_lookup=True)

    assert first["currency_source"] == "AVANZA_SEARCH_EXPLICIT_CURRENCY"
    assert first["currency_verified"] is True
    assert app.orderbook_metadata_refresh_succeeded["ob-ttl"] is True
    assert second["currency"] == "USD"
    assert app.avanza.search_calls == 1
    assert app.orderbook_metadata_checked_at["ob-ttl"] == first_checked_at


@pytest.mark.parametrize("batch_size", [20, 50])
def test_cold_quote_batch_uses_guide_first_and_reuses_ttl_cache(monkeypatch, batch_size):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.quote_calls = 0
            self.search_calls = 0

        def get_market_data(self, order_book_id):
            self.quote_calls += 1
            return {
                "name": f"Guide Corp {order_book_id}",
                "quote": {"last": 100.0, "buy": 99.0, "sell": 101.0},
            }

        def search_for_stock(self, _query, _limit):
            self.search_calls += 1
            return {"stocks": []}

    guide_calls = []

    def fake_private_get(_avanza, path, options=None):
        guide_calls.append((path, options))
        orderbook_id = path.rsplit("/", 1)[-1]
        return {
            "orderbookId": orderbook_id,
            "name": f"Guide Corp {orderbook_id}",
            "tickerSymbol": f"GC{orderbook_id.rsplit('-', 1)[-1]}",
            "instrumentType": "STOCK",
            "listing": {
                "currency": "USD",
                "marketPlaceName": "NASDAQ",
                "countryCode": "US",
            },
        }

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", fake_private_get)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    ids = [f"ob-guide-{index}" for index in range(batch_size)]

    first = app.orderbook_quotes_snapshot(ids, refresh=True)
    first_checked_at = dict(app.orderbook_metadata_checked_at)
    for orderbook_id in ids:
        app.orderbook_metadata_checked_at[orderbook_id] = datetime.now() - timedelta(seconds=61)
    second = app.orderbook_quotes_snapshot(ids, refresh=True)

    assert len(first["quotes"]) == len(ids)
    assert len(second["quotes"]) == len(ids)
    assert app.avanza.quote_calls == len(ids)
    assert len(guide_calls) == len(ids)
    assert app.avanza.search_calls == 0
    assert set(app.orderbook_metadata_checked_at) == set(first_checked_at)
    assert all(app.orderbook_metadata_refresh_succeeded[orderbook_id] for orderbook_id in ids)
    assert all(row["currency_source"] == "MARKET_GUIDE_LISTING_CURRENCY" for row in first["quotes"])
    assert all(row["currency_verified"] is True for row in first["quotes"])


def test_market_guide_failure_falls_back_to_search_and_caches_result(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.search_calls = 0

        def search_for_stock(self, _query, _limit):
            self.search_calls += 1
            return {
                "stocks": [
                    {
                        "id": "ob-guide-fail",
                        "name": "Fallback Corp",
                        "tickerSymbol": "FALL",
                        "marketPlaceName": "XETRA",
                        "countryCode": "DE",
                        "currency": "EUR",
                        "instrumentType": "STOCK",
                    }
                ]
            }

    guide_calls = []

    def failing_guide(_avanza, path, options=None):
        guide_calls.append((path, options))
        raise RuntimeError("guide unavailable")

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", failing_guide)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()

    first = app.orderbook_metadata_for_quote("ob-guide-fail", allow_remote_lookup=True)
    second = app.orderbook_metadata_for_quote("ob-guide-fail", allow_remote_lookup=True)

    assert first["currency"] == "EUR"
    assert first["currency_source"] == "AVANZA_SEARCH_EXPLICIT_CURRENCY"
    assert first["currency_verified"] is True
    assert second["currency"] == "EUR"
    assert len(guide_calls) == 1
    assert app.avanza.search_calls == 1
    assert app.orderbook_metadata_refresh_succeeded["ob-guide-fail"] is True


def test_complete_top_level_guide_currency_skips_search(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.search_calls = 0

        def search_for_stock(self, _query, _limit):
            self.search_calls += 1
            return {"stocks": []}

    monkeypatch.setattr(
        "avanza_mcp.avanza_ext.avanza_private_get",
        lambda *_args, **_kwargs: {
            "orderbookId": "ob-top-guide",
            "name": "Top Level Guide Corp",
            "tickerSymbol": "TLGC",
            "currency": "EUR",
            "marketPlaceName": "XETRA",
            "countryCode": "DE",
            "instrumentType": "STOCK",
        },
    )
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()

    metadata = app.orderbook_metadata_for_quote("ob-top-guide", allow_remote_lookup=True)

    assert metadata["currency"] == "EUR"
    assert metadata["currency_source"] == "MARKET_GUIDE_EXPLICIT_CURRENCY"
    assert metadata["currency_verified"] is True
    assert app.avanza.search_calls == 0
    assert app.orderbook_metadata_refresh_succeeded["ob-top-guide"] is True


def test_verified_tickerless_guide_falls_back_to_search_then_wins(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.search_calls = 0

        def search_for_stock(self, _query, _limit):
            self.search_calls += 1
            return {
                "stocks": [
                    {
                        "id": "ob-tickerless-guide",
                        "name": "Tickerless Guide Corp",
                        "tickerSymbol": "TGC",
                        "marketPlaceName": "NASDAQ",
                        "countryCode": "US",
                        "currency": "USD",
                        "instrumentType": "STOCK",
                    }
                ]
            }

    monkeypatch.setattr(
        "avanza_mcp.avanza_ext.avanza_private_get",
        lambda *_args, **_kwargs: {
            "orderbookId": "ob-tickerless-guide",
            "name": "Tickerless Guide Corp",
            "instrumentType": "STOCK",
            "listing": {
                "currency": "EUR",
                "marketPlaceName": "XETRA",
                "countryCode": "DE",
            },
        },
    )
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()

    metadata = app.orderbook_metadata_for_quote("ob-tickerless-guide", allow_remote_lookup=True)

    assert app.avanza.search_calls == 1
    assert metadata["ticker"] == "TGC"
    assert metadata["currency"] == "EUR"
    assert metadata["currency_source"] == "MARKET_GUIDE_LISTING_CURRENCY"
    assert metadata["currency_verified"] is True
    assert app.orderbook_metadata_refresh_succeeded["ob-tickerless-guide"] is True


def test_failed_currency_enrichment_is_negative_cached_and_live_stop_rejects(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.search_calls = 0

        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 100.0, "buy": 99.0, "sell": 101.0}}

        def search_for_stock(self, _query, _limit):
            self.search_calls += 1
            return {"stocks": []}

    guide_calls = []

    def failing_guide(_avanza, path, options=None):
        guide_calls.append((path, options))
        raise RuntimeError("guide unavailable")

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", failing_guide)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()

    first = app.orderbook_metadata_for_quote("ob-unresolved-cache", allow_remote_lookup=True)
    second = app.orderbook_metadata_for_quote("ob-unresolved-cache", allow_remote_lookup=True)

    assert first["currency_source"] == "UNRESOLVED"
    assert first["currency_verified"] is False
    assert second["currency_source"] == "UNRESOLVED"
    assert len(guide_calls) == 1
    assert app.avanza.search_calls == 1
    assert app.orderbook_metadata_refresh_succeeded["ob-unresolved-cache"] is False
    app.orderbook_metadata_checked_at["ob-unresolved-cache"] = datetime.now() - timedelta(seconds=61)
    third = app.orderbook_metadata_for_quote("ob-unresolved-cache", allow_remote_lookup=True)
    assert third["currency_source"] == "UNRESOLVED"
    assert len(guide_calls) == 2
    assert app.avanza.search_calls == 2
    preview = {
        "account_id": "acc-1",
        "order_book_id": "ob-unresolved-cache",
        "stop_loss_trigger": {"value_type": "MONETARY"},
        "stop_loss_order_event": {"price_type": "MONETARY", "valid_days": 1},
    }
    with pytest.raises(ValueError, match="currency is unresolved"):
        app.apply_stoploss_valid_days_safety(preview, live=True)


def test_stale_verified_currency_is_revalidated_and_corrected_by_market_guide(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def search_for_stock(self, _query, _limit):
            return {
                "stocks": [
                    {
                        "id": "ob-stale",
                        "name": "Stale Currency Corp",
                        "tickerSymbol": "SCC",
                        "marketPlaceName": "NASDAQ",
                        "countryCode": "US",
                        "currency": "USD",
                        "instrumentType": "STOCK",
                    }
                ]
            }

    guide_calls = []

    def fake_private_get(_avanza, path, options=None):
        guide_calls.append((path, options))
        assert path == "/_api/market-guide/stock/ob-stale"
        return {
            "orderbookId": "ob-stale",
            "name": "Stale Currency Corp",
            "listing": {
                "currency": "EUR",
                "marketPlaceName": "XETRA",
                "countryCode": "DE",
            },
        }

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", fake_private_get)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.orderbook_metadata_by_id["ob-stale"] = {
        "orderbook_id": "ob-stale",
        "currency": "USD",
        "currency_source": "MARKET_DATA_EXPLICIT_CURRENCY",
        "currency_verified": True,
        "currency_orderbook_id": "ob-stale",
    }
    app.orderbook_metadata_checked_at["ob-stale"] = datetime.now() - timedelta(days=1)

    refreshed = app.orderbook_metadata_for_quote("ob-stale", allow_remote_lookup=True)

    assert len(guide_calls) == 1
    assert refreshed["currency"] == "EUR"
    assert refreshed["currency_source"] == "MARKET_GUIDE_LISTING_CURRENCY"
    assert refreshed["currency_verified"] is True


def test_stale_verified_currency_demotes_after_failed_revalidation_and_second_cached_call_stays_blocked(monkeypatch):
    from avanza_mcp.market_data import broker_verified_currency_metadata
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.search_calls = 0

        def search_for_stock(self, _query, _limit):
            self.search_calls += 1
            return {"stocks": []}

        def get_market_data(self, _orderbook_id):
            return {
                "orderbookId": "ob-stale-failed",
                "quote": {
                    "last": 100.0,
                    "buy": 99.0,
                    "sell": 101.0,
                    "currency": "EUR",
                },
            }

    guide_calls = []

    def failed_guide(_avanza, path, options=None):
        guide_calls.append((path, options))
        return {}

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", failed_guide)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.orderbook_metadata_by_id["ob-stale-failed"] = {
        "orderbook_id": "ob-stale-failed",
        "name": "Stale Failed Corp",
        "ticker": "SFC",
        "market": "XETRA",
        "country_code": "DE",
        "instrument_type": "STOCK",
        **broker_verified_currency_metadata(
            currency="EUR",
            source="MARKET_GUIDE_LISTING_CURRENCY",
            orderbook_id="ob-stale-failed",
            raw_payload={"orderbookId": "ob-stale-failed", "listing": {"currency": "EUR"}},
            observed_orderbook_ids=["ob-stale-failed"],
        ),
    }
    app.orderbook_metadata_checked_at["ob-stale-failed"] = datetime.now() - timedelta(days=1)
    app.orderbook_metadata_refresh_succeeded["ob-stale-failed"] = True

    first = app.orderbook_metadata_for_quote("ob-stale-failed", allow_remote_lookup=True)
    first_guide_calls = len(guide_calls)
    first_search_calls = app.avanza.search_calls
    second = app.orderbook_metadata_for_quote("ob-stale-failed", allow_remote_lookup=True)

    assert first["currency"] == second["currency"] == "EUR"
    assert first["currency_source"] == second["currency_source"] == "STALE_MARKET_GUIDE_LISTING_CURRENCY"
    assert first["currency_verified"] is second["currency_verified"] is False
    assert len(guide_calls) == first_guide_calls
    assert app.avanza.search_calls == first_search_calls
    preview = {
        "order_book_id": "ob-stale-failed",
        "stop_loss_trigger": {"value_type": "MONETARY"},
        "stop_loss_order_event": {"price_type": "MONETARY", "valid_days": 1},
    }
    with pytest.raises(ValueError, match="EUR is unverified.*MARKET_DATA_EXPLICIT_CURRENCY"):
        app.apply_stoploss_valid_days_safety(preview, live=True)


@pytest.mark.parametrize("source_tool", ["movers", "index"])
def test_live_monetary_stop_rejects_heuristic_mover_or_index_cache(monkeypatch, source_tool):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 100.0, "buy": 99.0, "sell": 101.0}}

    def fake_private_post(_avanza, path, body=None):
        assert source_tool == "movers"
        assert path == "/_api/market-stock-filter/stocks/gainers-losers"
        return {
            "gainers": [
                {
                    "orderBookId": "ob-heuristic-cache",
                    "name": "Heuristic Corp",
                    "countryCode": "US",
                    "marketPlaceName": "NASDAQ",
                    "lastPrice": 100.0,
                    "oneDayChangePercent": 2.0,
                    "totalValueTraded": 1_000_000,
                }
            ],
            "losers": [],
        }

    def fake_private_get(_avanza, path, options=None):
        if path == "/_api/market-stock-filter/stocks/filter-options":
            return {"marketPlaces": ["NASDAQ"]}
        if path == "/_api/market-index/19002/constituents":
            assert source_tool == "index"
            return [
                {
                    "orderBookId": "ob-heuristic-cache",
                    "name": "Heuristic Corp",
                    "countryCode": "US",
                    "marketPlaceName": "NASDAQ",
                    "tickerSymbol": "HEUR",
                }
            ]
        raise AssertionError(path)

    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_post", fake_private_post)
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", fake_private_get)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    if source_tool == "movers":
        rows = app.execute_mcp_tool("avanza_market_movers", {"countryCodes": ["US"]})["gainers"]
    else:
        rows = app.execute_mcp_tool("avanza_index_constituents", {"index_id": "19002"})["constituents"]

    assert rows[0]["currency"] == "USD"
    assert rows[0]["currency_source"] == "MARKET_COUNTRY_INFERENCE"
    assert rows[0]["currency_verified"] is False
    cached = app.orderbook_metadata_by_id["ob-heuristic-cache"]
    assert cached["currency"] == "USD"
    assert cached["currency_source"] == "MARKET_COUNTRY_INFERENCE"
    assert cached["currency_verified"] is False
    # Keep the live guard on the cached provenance; no unrelated enrichment is needed.
    app.orderbook_metadata_checked_at["ob-heuristic-cache"] = datetime.now()
    preview = {
        "account_id": "acc-1",
        "order_book_id": "ob-heuristic-cache",
        "stop_loss_trigger": {"value_type": "MONETARY"},
        "stop_loss_order_event": {"price_type": "MONETARY", "valid_days": 1},
    }
    with pytest.raises(ValueError, match="USD is unverified.*MARKET_COUNTRY_INFERENCE"):
        app.apply_stoploss_valid_days_safety(preview, live=True)


def test_mcp_orderbook_quotes_enriches_metadata_from_cache():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 100.0, "buy": 99.9, "sell": 100.1}}

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app._cache_orderbook_metadata(
        "5269",
        {
            "name": "Volvo B",
            "ticker": "VOLV B",
            "market": "NASDAQ Stockholm",
            "currency": "SEK",
            "country_code": "SE",
            "instrument_type": "STOCK",
        },
    )
    result = app.execute_mcp_tool("avanza_orderbook_quotes", {"orderbook_ids": ["5269"], "refresh": False})
    row = result["quotes"][0]
    assert row["name"] == "Volvo B"
    assert row["ticker"] == "VOLV B"
    assert row["market"] == "NASDAQ Stockholm"
    assert row["currency"] == "SEK"
    assert row["country"] == "SE"
    assert row["instrument_type"] == "STOCK"
    assert row["display_symbol"] == "VOLV B"


def test_mcp_orderbook_quotes_enriches_known_scalp_ids():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, order_book_id):
            return {"quote": {"last": float(int(order_book_id) % 1000) + 1.0, "buy": 10.0, "sell": 10.2}}

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    ids = ["5269", "5247", "5401", "488235", "804998", "4478", "529720", "1211627", "1138439"]
    result = app.execute_mcp_tool("avanza_orderbook_quotes", {"orderbook_ids": ids, "refresh": False})
    rows = {row["orderbook_id"]: row for row in result["quotes"]}
    expected_currencies = {
        "5269": "SEK",
        "5247": "SEK",
        "5401": "SEK",
        "488235": "SEK",
        "804998": "SEK",
        "4478": "USD",
        "529720": "USD",
        "1211627": "USD",
        "1138439": "USD",
    }
    for orderbook_id in ids:
        row = rows[orderbook_id]
        assert row["name"]
        assert row["ticker"]
        assert row["market"]
        assert row["currency"] == expected_currencies[orderbook_id]
        assert row["country"] in {"SE", "US"}
        assert row["instrument_type"] == "STOCK"
        assert row["display_symbol"]


def test_mcp_fee_estimate_infers_currency_from_metadata_and_warns_if_unknown():
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.avanza = object()

    swedish = app.execute_mcp_tool(
        "avanza_fee_estimate",
        {
            "account_id": "acc-1",
            "orderbook_id": "5269",
            "side": "buy",
            "price": 100.0,
            "quantity": 10,
        },
    )
    assert swedish["resolved_currency"] == "SEK"
    assert swedish["exact"] is False
    assert swedish["basis"] == "MODELED_ESTIMATE"
    assert swedish["provenance"] == {
        "calculation": "LOCAL_CONFIGURATION_MODEL",
        "courtage_basis": "CONSERVATIVE_PERCENTAGE_MINIMUM_ASSUMPTION",
        "brokerage_class_source": "UNAVAILABLE",
        "broker_fee_preview_used": False,
        "broker_tariff_readback_used": False,
        "currency_source": "KNOWN_ORDERBOOK_METADATA",
        "currency_verified": False,
    }

    us = app.execute_mcp_tool(
        "avanza_fee_estimate",
        {
            "account_id": "acc-1",
            "orderbook_id": "4478",
            "side": "buy",
            "price": 100.0,
            "quantity": 10,
        },
    )
    assert us["resolved_currency"] == "USD"
    assert us["estimated_fx_fee"] > 0

    for orderbook_id in ("529720", "1211627", "1138439"):
        us_row = app.execute_mcp_tool(
            "avanza_fee_estimate",
            {
                "account_id": "acc-1",
                "orderbook_id": orderbook_id,
                "side": "buy",
                "price": 100.0,
                "quantity": 10,
            },
        )
        assert us_row["resolved_currency"] == "USD"
        assert us_row["estimated_fx_fee"] > 0

    unknown = app.execute_mcp_tool(
        "avanza_fee_estimate",
        {
            "account_id": "acc-1",
            "orderbook_id": "99999999",
            "side": "buy",
            "price": 100.0,
            "quantity": 10,
        },
    )
    assert unknown["resolved_currency"] == "USD"
    assert unknown["estimated_fx_fee"] > 0
    assert unknown["provenance"]["currency_source"] == "CONSERVATIVE_NON_SWEDISH_FALLBACK"
    assert unknown["provenance"]["currency_verified"] is False
    assert any("conservative" in str(item).lower() for item in unknown.get("warnings", []))

    caller_currency = app.execute_mcp_tool(
        "avanza_fee_estimate",
        {
            "account_id": "acc-1",
            "orderbook_id": "99999999",
            "side": "buy",
            "price": 100.0,
            "quantity": 10,
            "currency": "EUR",
        },
    )
    assert caller_currency["provenance"]["currency_source"] == "CALLER_ARGUMENT"
    assert caller_currency["provenance"]["currency_verified"] is False


def test_mcp_fee_estimate_require_exact_fails_closed_and_is_declared_in_schema():
    from avanza_mcp.mcp.catalog import MCP_TOOLS
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.avanza = object()

    with pytest.raises(ValueError, match="Exact fee unavailable"):
        app.execute_mcp_tool(
            "avanza_fee_estimate",
            {
                "account_id": "acc-1",
                "orderbook_id": "4478",
                "side": "buy",
                "price": 100.0,
                "quantity": 10,
                "brokerage_class": "MINI",
                "require_exact": True,
            },
        )

    tool = next(item for item in MCP_TOOLS if item["name"] == "avanza_fee_estimate")
    require_exact = tool["inputSchema"]["properties"]["require_exact"]
    assert require_exact["type"] == "boolean"
    assert require_exact["default"] is False
    assert tool["inputSchema"]["additionalProperties"] is False


def test_mcp_search_stock_parses_display_symbol_from_parenthesized_name():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def search_for_stock(self, query, _limit):
            q = str(query).upper()
            rows = [
                {"name": "NVIDIA (NVDA)", "id": "4478", "marketPlaceName": "NASDAQ", "countryCode": "US", "instrumentType": "stock"},
                {
                    "name": "Advanced Micro Devices (AMD)",
                    "id": "529720",
                    "marketPlaceName": "NASDAQ",
                    "countryCode": "US",
                    "instrumentType": "stock",
                },
                {
                    "name": "Coinbase Global, Inc. - Class A (COIN)",
                    "id": "1211627",
                    "marketPlaceName": "NASDAQ",
                    "countryCode": "US",
                    "instrumentType": "stock",
                },
                {
                    "name": "Palantir Technologies (PLTR)",
                    "id": "1138439",
                    "marketPlaceName": "NYSE",
                    "countryCode": "US",
                    "instrumentType": "stock",
                },
                {
                    "name": "Sivers Semiconductors (SIVE)",
                    "id": "804998",
                    "marketPlaceName": "NASDAQ Stockholm",
                    "countryCode": "SE",
                    "instrumentType": "stock",
                },
                {
                    "name": "Volvo B (VOLV B)",
                    "id": "5269",
                    "marketPlaceName": "NASDAQ Stockholm",
                    "countryCode": "SE",
                    "instrumentType": "stock",
                },
                {
                    "name": "Investor B (INVE B)",
                    "id": "5247",
                    "marketPlaceName": "NASDAQ Stockholm",
                    "countryCode": "SE",
                    "instrumentType": "stock",
                },
            ]
            return {"stocks": [row for row in rows if q.split()[0] in row["name"].upper()]}

        def get_market_data(self, order_book_id):
            return {"quote": {"buy": 100.0, "sell": 100.5, "last": 100.2}}

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    expectations = {
        "NVIDIA": "NVDA",
        "AMD": "AMD",
        "Coinbase": "COIN",
        "Palantir": "PLTR",
        "Sivers": "SIVE",
        "VOLV B": "VOLV B",
        "Investor B": "INVE B",
    }
    for query, symbol in expectations.items():
        result = app.execute_mcp_tool("avanza_search_stock", {"query": query, "limit": 5})
        assert result["results"], query
        row = result["results"][0]
        assert row["display_symbol"] == symbol
        assert row["ticker"] == symbol
        assert row["currency"] in {"SEK", "USD"}


def test_mcp_quote_metadata_flows_from_search_cache():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def search_for_stock(self, query, _limit):
            _ = query
            return {
                "stocks": [
                    {
                        "name": "NVIDIA (NVDA)",
                        "id": "4478",
                        "marketPlaceName": "NASDAQ",
                        "countryCode": "US",
                        "instrumentType": "stock",
                    }
                ]
            }

        def get_market_data(self, order_book_id):
            assert order_book_id == "4478"
            return {"quote": {"buy": 198.4, "sell": 198.6, "last": 198.5}}

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    _ = app.execute_mcp_tool("avanza_search_stock", {"query": "NVIDIA", "limit": 5})
    quotes = app.execute_mcp_tool("avanza_orderbook_quotes", {"orderbook_ids": ["4478"], "refresh": False})
    row = quotes["quotes"][0]
    assert row["name"] == "NVIDIA (NVDA)"
    assert row["display_symbol"] == "NVDA"
    assert row["market"] == "NASDAQ"
    assert row["country"] == "US"
    assert row["currency"] == "USD"


def test_mcp_select_account_switches_context():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_overview(self):
            return {
                "accounts": [
                    {"id": "7616265", "name": {"defaultName": "Main"}, "type": "KF", "status": "ACTIVE"},
                    {"id": "931965", "name": {"defaultName": "DayTrading"}, "type": "ISK", "status": "ACTIVE"},
                ]
            }

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    switched = app.execute_mcp_tool("avanza_select_account", {"account_id": "931965"})
    assert switched["selected_account_id"] == "931965"
    assert switched["selected_account_name"] == "DayTrading"
    status = app.execute_mcp_tool("avanza_status", {})
    assert status["selected_account_id"] == "931965"


def test_mcp_tools_catalog_exposes_tenant_session_scope_fields():
    from avanza_mcp.mcp.catalog import MCP_TOOLS, PAPER_SESSION_ID_TOOLS, TENANT_SESSION_SCOPED_TOOLS
    from avanza_mcp.mcp.server import mcp_tools_catalog

    raw_tools = {tool["name"]: tool for tool in MCP_TOOLS}
    scoped_tools = {tool["name"]: tool for tool in mcp_tools_catalog()}

    assert set(scoped_tools) == set(raw_tools)
    campaign = scoped_tools["avanza_position_strategy_reconcile_campaign"]["inputSchema"]
    assert "avanza_position_strategy_reconcile_campaign" in TENANT_SESSION_SCOPED_TOOLS
    assert set(campaign["required"]) == {"tenant_session_id", "account_id", "orderbook_id", "execution_ids",
                                        "protection_reason", "next_gate"}
    assert campaign["additionalProperties"] is False

    for name, tool in scoped_tools.items():
        if not name.startswith("avanza_"):
            continue
        schema = tool.get("inputSchema", {})
        properties = schema.get("properties", {})
        if name in TENANT_SESSION_SCOPED_TOOLS and name != "avanza_select_session":
            assert "tenant_session_id" in properties
        if name in TENANT_SESSION_SCOPED_TOOLS and name not in PAPER_SESSION_ID_TOOLS and name != "avanza_select_session":
            assert "session_id" in properties
        if name == "avanza_instrument_chart_bundle":
            # Instrument reads are public; private overlays have explicit conditional scope.
            assert "tenant_session_id" in properties
            assert "session_id" not in properties
            assert properties["include_private_markers"]["default"] is False
        elif name not in TENANT_SESSION_SCOPED_TOOLS:
            assert "tenant_session_id" not in properties
            if name != "avanza_select_session":
                assert "session_id" not in properties

    # Generic market-data tools are intentionally not tenant-scoped.
    for name in ("avanza_search_stock", "avanza_orderbook_quotes", "avanza_market_movers", "avanza_index_constituents"):
        props = scoped_tools[name]["inputSchema"]["properties"]
        assert "tenant_session_id" not in props
        assert "session_id" not in props

    transactions_schema = scoped_tools["avanza_transactions"]["inputSchema"]
    assert transactions_schema["additionalProperties"] is False
    assert transactions_schema["properties"]["include_raw"]["default"] is False
    assert "unnormalized broker transaction payload" in transactions_schema["properties"]["include_raw"]["description"]

    venue_schema = scoped_tools["avanza_venue_state"]["inputSchema"]
    assert {"tenant_session_id", "account_id", "orderbook_id", "side"} <= set(
        venue_schema["required"]
    )
    assert venue_schema["additionalProperties"] is False


def test_mcp_venue_state_exact_tenant_is_diagnostic_without_official_evidence():
    from datetime import timezone

    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _orderbook_id):
            return {
                "orderbookId": "ob-1",
                "ticker": "TEST",
                "marketPlaceName": "NASDAQ",
                "quote": {
                    "last": 100,
                    "updated": datetime.now(timezone.utc).isoformat(),
                    "tradingStatus": "REGULAR_TRADING",
                },
            }

    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, FakeAvanza())
    result = app.execute_mcp_tool(
        "avanza_venue_state",
        {
            "tenant_session_id": session.session_id,
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "side": "BUY",
            "official_sources": False,
        },
    )
    assert result["tenant_session_id"] == session.session_id
    assert result["account_id"] == "acc-1"
    assert result["ready_for_regular_order"] is False
    assert "CALENDAR_EVIDENCE_MISSING" in result["blockers"]
    assert "HALT_EVIDENCE_MISSING" in result["blockers"]
    assert "BROKER_SIDE_ELIGIBILITY_UNPROVEN" in result["blockers"]
    with pytest.raises(ValueError, match="authenticated tenant session"):
        app.execute_mcp_tool(
            "avanza_venue_state",
            {
                "tenant_session_id": session.session_id,
                "account_id": "foreign-account",
                "orderbook_id": "ob-1",
                "side": "BUY",
            },
        )


def _native_listing_client(**fields):
    class NativeListing:
        book = {
            "id": "ob-native", "name": "Example", "marketPlace": "XNYS",
            "tickerSymbol": "V", "countryCode": "US", "instrumentType": "STOCK",
            "currency": "USD", **fields,
        }

        def get_order_book(self, book):
            assert book == "ob-native"
            return self.book

        def get_market_data(self, book):
            return {"quote": {"last": 105, "updated": datetime.now(timezone.utc).isoformat()}}

        def search_for_stock(self, query, limit):
            return {"stocks": []}

    return NativeListing()


@pytest.mark.parametrize(("side", "exchange", "expected"), [
    ("BUY", "XNYS", "NYSE"),
    ("SELL", "NASDAQ Global Select Market", "NASDAQ"),
])
def test_mcp_venue_native_book_restores_listing_not_tradability(monkeypatch, side, exchange, expected):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 19, 16, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr("avanza_mcp.core.bridge.datetime", Clock)
    client = _native_listing_client(marketPlace=exchange, orderbookStatus="OPEN", buyable=True, sellable=True)
    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, client)
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *a, **k: {"marketPlaceName": "OTHER"})

    def official(*, now, symbol, market):
        assert (symbol, market) == ("V", expected)
        return {
            "calendar_evidence": {
                "source_url": ("https://www.nyse.com/trade/hours-calendars" if market == "NYSE"
                               else "https://www.nasdaq.com/market-activity/stock-market-holiday-schedule"),
                "session_kind": "FULL_SESSION", "session_date": "2026-10-19", "fetched_at": now.isoformat(),
            },
            "listing_evidence": {"state": "EXACT_LISTED", "symbol": symbol, "matched_market": market},
            "halt_evidence": None, "official_sources": [],
        }

    monkeypatch.setattr("avanza_mcp.core.bridge.fetch_official_us_venue_evidence", official)
    result = app.execute_mcp_tool("avanza_venue_state", {
        "tenant_session_id": session.session_id, "account_id": "acc-1",
        "orderbook_id": "ob-native", "side": side,
    })
    assert (result["symbol"], result["market"]) == ("V", expected)
    assert result["exchange_session"] == "REGULAR"
    assert result["listing_evidence"]["state"] == "EXACT_LISTED"
    assert result["broker_quote_identity"] == result["broker_guide_identity"] == "UNVERIFIED"
    assert result["broker_orderbook_diagnostic"]["used_for_listing_identity"] is True
    assert result["broker_orderbook_diagnostic"]["used_for_readiness"] is False
    assert result["broker_state"] == result["halt_state"] == "UNKNOWN"
    assert {"BROKER_STATUS_MISSING", "BROKER_SIDE_ELIGIBILITY_UNPROVEN", "HALT_EVIDENCE_MISSING"} <= set(result["blockers"])
    assert "EXACT_SCOPE_MISSING" not in result["blockers"]
    assert result["ready_for_regular_order"] is False


@pytest.mark.parametrize("book_fields", [
    {"id": "wrong"},
    {"orderbook": {"id": "wrong"}},
    {"tickerSymbol": "OTHER"},
    {"marketPlace": "NASDAQ"},
    {"listing": {"tickerSymbol": "OTHER"}},
])
def test_mcp_venue_native_book_conflicts_block_resolution_and_currency(monkeypatch, book_fields):
    from avanza_mcp.tui.app import AvanzaTradingTui

    client = _native_listing_client(**book_fields)
    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, client)
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *a, **k: {
        "orderbookId": "ob-native", "tickerSymbol": "V", "marketPlaceName": "NYSE",
    })
    result = app.execute_mcp_tool("avanza_venue_state", {
        "tenant_session_id": session.session_id, "account_id": "acc-1",
        "orderbook_id": "ob-native", "side": "BUY",
    })
    assert result["broker_identity_conflict"] is True
    assert result["symbol"] == result["market"] == ""
    assert result["official_sources"] == []
    assert result["ready_for_regular_order"] is False
    metadata = app.orderbook_metadata_for_quote("ob-native")
    _assert_conflicted_currency_rejected_by_live_guard(metadata, "ob-native", "BROKER_LISTING_CONFLICT")


@pytest.mark.parametrize("guide", [{}, {"listing": {"currency": "USD"}}])
def test_exact_orderbook_currency_reaches_both_quote_and_console_guards(monkeypatch, guide):
    from avanza_mcp.market_data import currency_metadata_evidence
    from avanza_mcp.records import stoploss_instrument_metadata
    from avanza_mcp.tui.app import AvanzaTradingTui

    client = _native_listing_client()
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *a, **k: guide)
    app = AvanzaTradingTui()
    app.avanza = client
    row = app.orderbook_quotes_snapshot(["ob-native"])["quotes"][0]
    assert (row["ticker"], row["market"], row["currency"], row["currency_verified"]) == ("V", "NYSE", "USD", True)
    assert row["currency_orderbook_id"] == "ob-native"
    assert not any(key.startswith("_currency_evidence") for key in row)
    for metadata in [app.stoploss_metadata_for_orderbook("ob-native"), stoploss_instrument_metadata(client, "ob-native")]:
        assert currency_metadata_evidence(metadata) == ("USD", "AVANZA_ORDERBOOK_EXPLICIT_CURRENCY", True)


@pytest.mark.parametrize("bad_quote", [
    {"quote": {"currency": "EUR"}},
    {"orderbookId": "foreign"},
    {"orderbookId": "ob-native", "ticker": "OTHER"},
    {"orderbookId": "ob-native", "marketPlace": "NASDAQ"},
])
def test_warm_orderbook_currency_conflict_survives_price_only_quotes(monkeypatch, bad_quote):
    from avanza_mcp.market_data import currency_metadata_evidence
    from avanza_mcp.tui.app import AvanzaTradingTui

    client = _native_listing_client()
    app = AvanzaTradingTui()
    app.avanza = client
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *a, **k: {})
    price_only = {"quote": {"last": 105}}
    first = app.orderbook_metadata_for_quote("ob-native", price_only)
    assert currency_metadata_evidence(first) == ("USD", "AVANZA_ORDERBOOK_EXPLICIT_CURRENCY", True)
    conflict = app.orderbook_metadata_for_quote("ob-native", bad_quote)
    _assert_conflicted_currency_rejected_by_live_guard(conflict, "ob-native", "BROKER_LISTING_CONFLICT")
    third = app.orderbook_metadata_for_quote("ob-native", price_only)
    _assert_conflicted_currency_rejected_by_live_guard(third, "ob-native", "BROKER_LISTING_CONFLICT")

    # Once the failure TTL elapses, neither a missing book nor a search
    # hit for the same ID can restore the disputed native proof.
    client.search_for_stock = lambda *_: {"stocks": [{"id": "ob-native", "currency": "USD"}]}
    book, client.book = client.book, {}
    app.orderbook_metadata_checked_at["ob-native"] -= timedelta(seconds=61)
    failed = app.orderbook_metadata_for_quote("ob-native", price_only)
    _assert_conflicted_currency_rejected_by_live_guard(failed, "ob-native", "BROKER_LISTING_CONFLICT")
    client.book = book
    app.orderbook_metadata_checked_at["ob-native"] -= timedelta(seconds=61)
    recovered = app.orderbook_metadata_for_quote("ob-native", price_only)
    assert currency_metadata_evidence(recovered) == ("USD", "AVANZA_ORDERBOOK_EXPLICIT_CURRENCY", True)


@pytest.mark.parametrize("book_fields", [
    {"id": None}, {"id": None, "listing": {"orderbookId": "ob-native"}},
    {"id": "wrong"}, {"instrument": {"orderbookId": "wrong"}},
    {"id": True, "orderbookId": "ob-native"}, {"currency": None},
    {"currency": "invalid"}, {"listing": {"currency": "EUR"}},
])
def test_orderbook_currency_rejects_unbound_or_contradictory_evidence(monkeypatch, book_fields):
    from avanza_mcp.market_data import currency_metadata_evidence
    from avanza_mcp.records import stoploss_instrument_metadata
    from avanza_mcp.tui.app import AvanzaTradingTui

    client = _native_listing_client(**book_fields)
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *a, **k: {})
    app = AvanzaTradingTui()
    app.avanza = client
    assert currency_metadata_evidence(app.stoploss_metadata_for_orderbook("ob-native"))[2] is False
    assert currency_metadata_evidence(stoploss_instrument_metadata(client, "ob-native"))[2] is False


def test_native_listing_conflict_requires_another_exact_refresh(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    client = _native_listing_client()
    app.avanza = client
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *a, **k: {})
    conflict = app.orderbook_metadata_for_quote("ob-native", {"currency": "EUR"})
    _assert_conflicted_currency_rejected_by_live_guard(conflict, "ob-native", "CURRENCY_CROSS_BRANCH_CONFLICT")
    assert app.orderbook_metadata_for_quote("ob-native")["currency_verified"] is False
    app.orderbook_metadata_checked_at["ob-native"] -= timedelta(days=1)
    actual = app.orderbook_metadata_for_quote("ob-native", {"currency": "USD"})
    assert actual["currency_verified"] is True
    assert actual["currency"] == "USD"


def test_orderbook_currency_revalidates_stale_guide_and_demotes_on_loss(monkeypatch):
    from avanza_mcp.market_data import currency_metadata_evidence
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    client = _native_listing_client()
    app.avanza = client
    guide = {**client.book, "marketPlaceName": "NYSE", "currency": "EUR"}
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *a, **k: guide)
    initial = app.orderbook_metadata_for_quote("ob-native")
    assert currency_metadata_evidence(initial) == ("EUR", "MARKET_GUIDE_EXPLICIT_CURRENCY", True)
    guide.clear()
    app.orderbook_metadata_checked_at["ob-native"] -= timedelta(days=1)
    refreshed = app.orderbook_metadata_for_quote("ob-native")
    assert currency_metadata_evidence(refreshed) == ("USD", "AVANZA_ORDERBOOK_EXPLICIT_CURRENCY", True)
    client.book.clear()
    app.orderbook_metadata_checked_at["ob-native"] -= timedelta(days=1)
    assert not currency_metadata_evidence(app.orderbook_metadata_for_quote("ob-native"))[2]


def test_mcp_venue_state_resolves_cold_exact_book_metadata_and_rejects_conflict(monkeypatch):
    from datetime import timezone

    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        quote_orderbook_id = "ob-1"

        def get_market_data(self, _orderbook_id):
            return {
                "orderbook": {"id": self.quote_orderbook_id},
                "quote": {
                    "updated": datetime.now(timezone.utc).isoformat(),
                    "tradingStatus": None,
                },
            }

    app = AvanzaTradingTui()
    avanza = FakeAvanza()
    session = register_synthetic_tenant(app, avanza)
    guide = {
        "orderbook": {"id": "ob-1"},
        "tickerSymbol": "CRWV",
        "marketPlaceName": "NASDAQ",
    }
    monkeypatch.setattr(
        "avanza_mcp.core.bridge.avanza_ext.avanza_private_get",
        lambda *_args, **_kwargs: guide,
    )
    args = {
        "tenant_session_id": session.session_id,
        "account_id": "acc-1",
        "orderbook_id": "ob-1",
        "side": "BUY",
        "official_sources": False,
    }
    result = app.execute_mcp_tool("avanza_venue_state", args)
    assert result["symbol"] == "CRWV"
    assert result["market"] == "NASDAQ"
    assert result["broker_quote_identity"] == "EXACT"
    assert result["broker_guide_identity"] == "EXACT"
    assert result["broker_identity_conflict"] is False
    assert result["broker_quote_error"] is None
    assert result["broker_quote_timestamp_source"] == "RAW_BROKER_UPDATED_OR_TIME_OF_LAST"
    assert result["ready_for_regular_order"] is False

    guide["orderbook"] = {"id": "wrong-book"}
    conflicted = app.execute_mcp_tool("avanza_venue_state", args)
    assert conflicted["broker_identity_conflict"] is True
    assert conflicted["broker_guide_identity"] == "CONFLICT"
    assert conflicted["symbol"] == ""
    assert conflicted["market"] == ""
    assert "BROKER_STATUS_SOURCE_OR_SCOPE_INVALID" in conflicted["blockers"]
    assert conflicted["ready_for_regular_order"] is False

    guide["orderbook"] = {"id": "ob-1"}
    avanza.quote_orderbook_id = "wrong-book"
    app.quote_payload_checked_at.clear()
    quote_conflicted = app.execute_mcp_tool("avanza_venue_state", args)
    assert quote_conflicted["broker_quote_identity"] == "CONFLICT"
    assert quote_conflicted["broker_identity_conflict"] is True
    assert quote_conflicted["ready_for_regular_order"] is False


@pytest.mark.parametrize(
    ("orderbook_payload", "expected_identity", "expected_status_time"),
    [
        (
            {
                "id": "ob-1", "orderbookStatus": "OPEN",
                "orderbookStatusUpdatedAt": "2026-10-19T16:00:00Z",
                "buyable": True, "sellable": True,
            },
            "EXACT",
            "2026-10-19T16:00:00+00:00",
        ),
        ({"orderbookStatus": "OPEN", "buyable": True}, "UNVERIFIED", None),
        ({"id": "wrong-book", "orderbookStatus": "OPEN"}, "CONFLICT", None),
        ({"id": "ob-1", "orderbookStatus": "OPEN", "statusUpdatedAt": "2026-10-19T16:00:00"}, "EXACT", None),
    ],
)
def test_mcp_venue_orderbook_status_is_sanitized_diagnostic_only(
    monkeypatch, orderbook_payload, expected_identity, expected_status_time
):
    from datetime import timezone

    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _orderbook_id):
            return {
                "orderbookId": "ob-1",
                "ticker": "TEST",
                "marketPlaceName": "NASDAQ",
                "quote": {
                    "updated": datetime.now(timezone.utc).isoformat(),
                    "tradingStatus": "REGULAR_TRADING",
                },
            }

        def get_order_book(self, _orderbook_id):
            return orderbook_payload

    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, FakeAvanza())
    monkeypatch.setattr("avanza_mcp.core.bridge.avanza_ext.avanza_private_get", lambda *_a, **_k: None)
    result = app.execute_mcp_tool(
        "avanza_venue_state",
        {
            "tenant_session_id": session.session_id,
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "side": "BUY",
            "official_sources": False,
        },
    )
    diagnostic = result["broker_orderbook_diagnostic"]
    assert diagnostic["source"] == "AUTHENTICATED_AVANZA_ORDERBOOK"
    assert diagnostic["identity"] == expected_identity
    assert diagnostic["status_field"] == "orderbookStatus"
    assert diagnostic["status_value"] == "OPEN"
    assert diagnostic["status_as_of"] == expected_status_time
    assert diagnostic["field_inventory_scope"] == "ROOT_AND_ONE_LEVEL_NESTED"
    assert {row["path"] for row in diagnostic["field_inventory"]} >= {"orderbookStatus"}
    assert diagnostic["field_inventory_truncated"] is False
    assert diagnostic["account_scope_verified"] is False
    assert diagnostic["side_eligibility_verified"] is False
    assert diagnostic["used_for_readiness"] is False
    assert result["ready_for_regular_order"] is False
    assert "BROKER_SIDE_ELIGIBILITY_UNPROVEN" in result["blockers"]
    if expected_identity == "CONFLICT":
        assert result["broker_identity_conflict"] is True
        assert result["symbol"] == result["market"] == ""
        assert {"MARKET_UNVERIFIED", "SYMBOL_UNVERIFIED"} <= set(result["blockers"])
    else:
        assert (result["symbol"], result["market"]) == ("TEST", "NASDAQ")
        assert "CALENDAR_EVIDENCE_MISSING" in result["blockers"]
    assert "HALT_EVIDENCE_MISSING" in result["blockers"]
    assert "buyable" not in diagnostic and "sellable" not in diagnostic


def test_mcp_venue_orderbook_field_inventory_is_bounded_sanitized_and_not_readiness(monkeypatch):
    from datetime import timezone

    from avanza_mcp.tui.app import AvanzaTradingTui

    secret = "private-broker-value-never-returned"
    orderbook_payload = {
        "id": "ob-1",
        "quote": {
            "tradingStatus": secret,
            "statusUpdatedAt": "2026-10-19T16:00:00Z",
            "statusDetails": {"nestedStatus": secret},
        },
        "bad.status.key": secret,
        **{f"statusAux{index:03d}": secret for index in range(70)},
    }

    class FakeAvanza:
        def get_market_data(self, _orderbook_id):
            return {
                "orderbookId": "ob-1", "ticker": "TEST", "marketPlaceName": "NASDAQ",
                "quote": {"updated": datetime.now(timezone.utc).isoformat()},
            }

        def get_order_book(self, _orderbook_id):
            return orderbook_payload

    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, FakeAvanza())
    monkeypatch.setattr("avanza_mcp.core.bridge.avanza_ext.avanza_private_get", lambda *_a, **_k: None)
    result = app.execute_mcp_tool(
        "avanza_venue_state",
        {"tenant_session_id": session.session_id, "account_id": "acc-1", "orderbook_id": "ob-1", "side": "SELL", "official_sources": False},
    )
    diagnostic = result["broker_orderbook_diagnostic"]
    inventory = diagnostic["field_inventory"]
    assert len(inventory) == 48
    assert diagnostic["field_inventory_truncated"] is True
    assert {row["path"] for row in inventory} >= {"quote.tradingStatus", "quote.statusUpdatedAt"}
    assert {row["value_type"] for row in inventory} == {"TEXT", "OBJECT"}
    assert all(set(row) == {"path", "value_type"} for row in inventory)
    assert "bad.status.key" not in {row["path"] for row in inventory}
    assert secret not in str(result)
    assert diagnostic["status_field"] is None
    assert diagnostic["status_as_of"] is None
    assert diagnostic["account_scope_verified"] is False
    assert diagnostic["side_eligibility_verified"] is False
    assert diagnostic["used_for_readiness"] is False
    assert result["ready_for_regular_order"] is False


def test_mcp_venue_orderbook_unavailable_does_not_borrow_quote_time(monkeypatch):
    from datetime import timezone

    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _orderbook_id):
            return {
                "orderbookId": "ob-1",
                "ticker": "TEST",
                "marketPlaceName": "NASDAQ",
                "quote": {"updated": datetime.now(timezone.utc).isoformat()},
            }

        def get_order_book(self, _orderbook_id):
            raise RuntimeError("route unavailable")

    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, FakeAvanza())
    monkeypatch.setattr("avanza_mcp.core.bridge.avanza_ext.avanza_private_get", lambda *_a, **_k: None)
    result = app.execute_mcp_tool(
        "avanza_venue_state",
        {
            "tenant_session_id": session.session_id,
            "account_id": "acc-1",
            "orderbook_id": "ob-1",
            "side": "SELL",
            "official_sources": False,
        },
    )
    diagnostic = result["broker_orderbook_diagnostic"]
    assert diagnostic["route_available"] is False
    assert diagnostic["identity"] == "UNVERIFIED"
    assert diagnostic["status_field"] is None
    assert diagnostic["status_as_of"] is None
    assert diagnostic["field_inventory"] == []
    assert diagnostic["field_inventory_truncated"] is False
    assert diagnostic["used_for_readiness"] is False
    assert result["broker_quote_timestamp_source"] == "RAW_BROKER_UPDATED_OR_TIME_OF_LAST"
    assert result["ready_for_regular_order"] is False


def test_mcp_venue_binds_official_calendar_listing_but_rss_no_match_stays_unknown(monkeypatch):
    from datetime import timezone
    from zoneinfo import ZoneInfo

    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_market_data(self, _orderbook_id):
            return {"orderbookId": "ob-1", "ticker": "CRWD", "marketPlaceName": "NASDAQ",
                    "quote": {"updated": datetime.now(timezone.utc).isoformat(),
                              "tradingStatus": "REGULAR_TRADING"}}

    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, FakeAvanza())
    monkeypatch.setattr("avanza_mcp.core.bridge.avanza_ext.avanza_private_get", lambda *_a, **_k: None)

    def official(*, now, symbol, market):
        assert (symbol, market) == ("CRWD", "NASDAQ")
        return {
            "calendar_evidence": {
                "source_url": "https://www.nasdaq.com/market-activity/stock-market-holiday-schedule",
                "fetched_at": now.isoformat(),
                "session_date": now.astimezone(ZoneInfo("America/New_York")).date().isoformat(),
                "session_kind": "FULL_SESSION",
            },
            "listing_evidence": {"state": "EXACT_LISTED", "symbol": "CRWD", "market": "NASDAQ"},
            "halt_evidence": None,
            "halt_rss_diagnostic": {"matching_items": 0, "complete": False,
                                    "feed_scope": "HALTS_INITIATED_TODAY_ONLY"},
            "official_sources": [{"source_id": "NASDAQ_CALENDAR", "source_sha256": "a" * 64}],
        }

    monkeypatch.setattr("avanza_mcp.core.bridge.fetch_official_us_venue_evidence", official)
    result = app.execute_mcp_tool(
        "avanza_venue_state",
        {"tenant_session_id": session.session_id, "account_id": "acc-1",
         "orderbook_id": "ob-1", "side": "BUY"},
    )
    assert result["calendar_state"] in {"FULL_SESSION", "UNKNOWN"}  # Actual wall clock may be outside 2026.
    assert result["listing_evidence"]["state"] == "EXACT_LISTED"
    assert result["halt_rss_diagnostic"]["matching_items"] == 0
    assert "HALT_EVIDENCE_MISSING" in result["blockers"]
    assert "BROKER_SIDE_ELIGIBILITY_UNPROVEN" in result["blockers"]
    assert result["ready_for_regular_order"] is False


def _campaign_cash_withdrawal_fixture():
    return {
        "transactionId": "posted-cash-1",
        "account": {"id": "acc-1"},
        "type": "WITHDRAW",
        "backofficeType": "PARTIAL_REPURCHASE_DATA_CLEARING",
        "tradeDate": "2026-10-16",
        "amount": {"value": -500, "unit": "SEK", "unitType": "MONETARY"},
        "orderbook": None,
        "instrumentName": None,
        "isin": None,
        "volume": None,
        "priceInTradedCurrency": None,
        "priceInTransactionCurrency": None,
        "commission": None,
        "noteId": None,
        "intraday": False,
        "cancelled": False,
    }


@pytest.mark.parametrize("override,error", [
    ({}, None),
    ({"account": None}, "without exact account ID"),
    ({"type": "UNKNOWN"}, "without orderbook ID"),
    ({"type": "BUY"}, "without orderbook ID"),
    ({"type": "SELL"}, "without orderbook ID"),
    ({"backofficeType": "SECURITY_REDEMPTION"}, "without orderbook ID"),
    ({"volume": 1}, "without orderbook ID"),
    ({"volume": "invalid"}, "without orderbook ID"),
    ({"volume": 0}, "without orderbook ID"),
    ({"priceInTradedCurrency": {"value": 1}}, "without orderbook ID"),
    ({"priceInTransactionCurrency": 0}, "without orderbook ID"),
    ({"isin": "TEST-ISIN"}, "without orderbook ID"),
    ({"instrument": {"id": "security-1"}}, "without orderbook ID"),
    ({"instrument": {}}, "without orderbook ID"),
    ({"instrument": "malformed"}, "without orderbook ID"),
    ({"orderId": "execution-order"}, "without orderbook ID"),
    ({"executionId": "execution-1"}, "without orderbook ID"),
    ({"side": "SELL"}, "without orderbook ID"),
    ({"orderbook": {"id": "ob-1"}}, "unclassified same-book execution"),
    ({"amount": {"value": 500, "unit": "SEK", "unitType": "MONETARY"}}, "without orderbook ID"),
    ({"amount": {"value": float("nan"), "unit": "SEK", "unitType": "MONETARY"}}, "without orderbook ID"),
    ({"amount": {"value": -500, "unit": "SEK", "unitType": "UNITS"}}, "without orderbook ID"),
    ({"tradeDate": "invalid"}, "without orderbook ID"),
    ({"transactionId": "intra-day-cash"}, "without orderbook ID"),
    ({"intraday": True}, "without orderbook ID"),
    ({"intraday": None}, "without orderbook ID"),
    ({"cancelled": True}, "without orderbook ID"),
    ({"cancelled": None}, "without orderbook ID"),
    ({"status": "REJECTED"}, "without orderbook ID"),
])
def test_mcp_campaign_sell_source_cash_withdrawal_boundary(monkeypatch, override, error):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_transactions_details(self, **_kwargs):
            return {"totalCount": 2, "transactions": [
                {"transactionId": "posted-sale-1", "account": {"id": "acc-1"},
                 "orderbook": {"id": "ob-1"}, "type": "SELL",
                 "tradeDate": "2026-10-16", "volume": 3,
                 "priceInTransactionCurrency": 100, "amount": 300},
                {**_campaign_cash_withdrawal_fixture(), **override},
            ]}

    app = AvanzaTradingTui()
    session = register_synthetic_tenant(app, FakeAvanza())
    monkeypatch.setattr(app.position_strategy_registry, "lookup", lambda *_a: {
        "tenant_session_id": session.session_id, "source": "MCP_REVIEWED_CLEAN_SHEET",
        "updated_at": "2026-10-15T14:00:00+00:00",
    })
    kwargs = dict(account_id="acc-1", orderbook_id="ob-1", transition={
        "source_transaction_id": "posted-sale-1", "source_transaction_at": "2026-10-16",
        "source_antal": 3, "stop_terminal_cause": "UNKNOWN",
    })
    if error:
        with pytest.raises(ValueError, match=error):
            app.verified_campaign_sell_source(session.avanza, **kwargs)
    else:
        proof = app.verified_campaign_sell_source(session.avanza, **kwargs)
        assert proof["chronology_complete"] is True
        assert proof["intervening_source_ids"] == ["posted-sale-1"]
        assert proof["excluded_cash_source_ids"] == ["posted-cash-1"]


def test_mcp_campaign_sell_source_requires_durable_exact_raw_transaction(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.total_count = None
            self.rows = [
                {
                    "transactionId": "posted-sale-1",
                    "account": {"id": "acc-1"},
                    "orderbook": {"id": "ob-1"},
                    "type": "SELL",
                    "tradeDate": "2026-10-16",
                    "volume": 3,
                    "priceInTransactionCurrency": 100,
                    "amount": 300,
                }
            ]

        def get_transactions_details(self, **_kwargs):
            payload = {"transactions": self.rows}
            if self.total_count is not None:
                payload["totalCount"] = self.total_count
            return payload

    app = AvanzaTradingTui()
    avanza = FakeAvanza()
    session = register_synthetic_tenant(app, avanza)
    existing_entry = {
        "tenant_session_id": session.session_id,
        "source": "MCP_REVIEWED_CLEAN_SHEET",
        "source_snapshot_at": "2026-10-15T13:59:00+00:00",
        "updated_at": "2026-10-15T14:00:00+00:00",
    }
    monkeypatch.setattr(
        app.position_strategy_registry,
        "lookup",
        lambda _account, _book: existing_entry,
    )
    proof = app.verified_campaign_sell_source(
        session.avanza,
        account_id="acc-1",
        orderbook_id="ob-1",
        transition={
            "source_transaction_id": "posted-sale-1",
            "source_transaction_at": "2026-10-16",
            "source_antal": 3,
            "stop_terminal_cause": "UNKNOWN",
        },
    )
    assert proof["durable"] is True
    assert proof["tenant_session_id"] == session.session_id
    assert proof["transaction_id"] == "posted-sale-1"
    assert proof["chronology_complete"] is True
    assert proof["chronology_anchor"] == "2026-10-15T14:00:00+00:00"
    assert proof["intervening_source_ids"] == ["posted-sale-1"]
    avanza.total_count = "2"
    with pytest.raises(ValueError, match="chronology is truncated"):
        app.verified_campaign_sell_source(
            session.avanza,
            account_id="acc-1",
            orderbook_id="ob-1",
            transition={
                "source_transaction_id": "posted-sale-1",
                "source_transaction_at": "2026-10-16",
                "source_antal": 3,
                "stop_terminal_cause": "UNKNOWN",
            },
        )
    avanza.total_count = None

    with pytest.raises(ValueError, match="durable broker SELL ID"):
        app.verified_campaign_sell_source(
            session.avanza,
            account_id="acc-1",
            orderbook_id="ob-1",
            transition={
                "source_transaction_id": "intra-day-123",
                "source_transaction_at": "2026-10-16",
                "source_antal": 3,
                "stop_terminal_cause": "UNKNOWN",
            },
        )
    with pytest.raises(ValueError, match="exact account, book, date and Antal"):
        app.verified_campaign_sell_source(
            session.avanza,
            account_id="acc-1",
            orderbook_id="ob-1",
            transition={
                "source_transaction_id": "posted-sale-1",
                "source_transaction_at": "2026-10-16",
                "source_antal": 4,
                "stop_terminal_cause": "UNKNOWN",
            },
        )
    avanza.rows.append(
        {
            "transactionId": "posted-sale-2",
            "account": {"id": "acc-1"},
            "orderbook": {"id": "ob-1"},
            "type": "SELL",
            "tradeDate": "2026-10-16",
            "volume": 2,
            "priceInTransactionCurrency": 99,
            "amount": 198,
        }
    )
    avanza.rows.append(
        {
            "transactionId": "posted-buy-1",
            "account": {"id": "acc-1"},
            "orderbook": {"id": "ob-1"},
            "type": "BUY",
            "tradeDate": "2026-10-16",
            "volume": 2,
            "priceInTransactionCurrency": 98,
            "amount": -196,
        }
    )
    with pytest.raises(ValueError, match="MULTI_FILL_TRANSITION_REQUIRED"):
        app.verified_campaign_sell_source(
            session.avanza,
            account_id="acc-1",
            orderbook_id="ob-1",
            transition={
                "source_transaction_id": "posted-sale-1",
                "source_transaction_at": "2026-10-16",
                "source_antal": 3,
                "stop_terminal_cause": "UNKNOWN",
            },
        )
    avanza.rows = avanza.rows[:1]
    avanza.rows[0]["status"] = "REJECTED"
    with pytest.raises(ValueError, match="confirmed execution status"):
        app.verified_campaign_sell_source(
            session.avanza,
            account_id="acc-1",
            orderbook_id="ob-1",
            transition={
                "source_transaction_id": "posted-sale-1",
                "source_transaction_at": "2026-10-16",
                "source_antal": 3,
                "stop_terminal_cause": "UNKNOWN",
            },
        )
    existing_entry["updated_at"] = "2026-10-16T15:00:00+02:00"
    existing_entry["source_snapshot_at"] = None
    avanza.rows[0]["status"] = "FILLED"
    with pytest.raises(ValueError, match="Same-day broker chronology"):
        app.verified_campaign_sell_source(
            session.avanza,
            account_id="acc-1",
            orderbook_id="ob-1",
            transition={
                "source_transaction_id": "posted-sale-1",
                "source_transaction_at": "2026-10-16",
                "source_antal": 3,
                "stop_terminal_cause": "UNKNOWN",
            },
        )
    existing_entry["updated_at"] = "2026-10-16T00:00:01+02:00"
    avanza.rows = [
        {
            **avanza.rows[0],
            "transactionId": "posted-sale-1",
            "tradeDate": "2026-10-17",
            "status": "FILLED",
        },
        {
            **avanza.rows[0],
            "transactionId": "prior-sale",
            "tradeDate": "2026-10-15",
            "volume": 2,
            "amount": 200,
            "status": "FILLED",
        },
        {
            **avanza.rows[0],
            "transactionId": "prior-buy",
            "tradeDate": "2026-10-15",
            "type": "BUY",
            "volume": 2,
            "amount": -200,
            "status": "FILLED",
        },
    ]
    with pytest.raises(ValueError, match="MULTI_FILL_TRANSITION_REQUIRED"):
        app.verified_campaign_sell_source(
            session.avanza,
            account_id="acc-1",
            orderbook_id="ob-1",
            transition={
                "source_transaction_id": "posted-sale-1",
                "source_transaction_at": "2026-10-17",
                "source_antal": 3,
                "stop_terminal_cause": "UNKNOWN",
            },
        )


def test_mcp_registry_write_reports_committed_if_post_audit_fails(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.avanza = object()
    app.selected_account_id = "acc-1"
    live_state = {
        "account_id": "acc-1",
        "orderbook_id": "ob-1",
        "stock": "Test Corp",
        "holding": 10,
        "active_buy_volume": 0,
        "active_sell_volume": 0,
        "active_buy_count": 0,
        "active_sell_count": 0,
        "open_buy_volume": 0,
        "open_sell_volume": 0,
        "open_buy_count": 0,
        "open_sell_count": 0,
    }
    reads = 0

    def audit(*_args, **_kwargs):
        nonlocal reads
        reads += 1
        if reads == 2:
            raise RuntimeError("broker readback unavailable")
        return {
            "stoploss_strategy": {"complete": True},
            "stop_error_count": 0,
            "order_error_count": 0,
            "position_strategy": {"positions": [live_state]},
        }

    monkeypatch.setattr(app, "require_mcp_metadata_write", lambda _confirmed: None)
    monkeypatch.setattr(app, "position_strategy_live_snapshot", audit)
    monkeypatch.setattr(app, "preview_existing_position_strategies", lambda *_a, **_k: [{"holding": 10}])
    monkeypatch.setattr(app, "ensure_position_strategy_registry_writable", lambda: None)
    monkeypatch.setattr(app, "persist_existing_position_strategies", lambda *_a, **_k: [{"holding": 10}])
    result = app._execute_mcp_tool_inner(
        "avanza_position_strategy_register_batch",
        {
            "account_id": "acc-1",
            "confirm": True,
            "items": [
                {
                    "order_book_id": "ob-1",
                    "instrument": "Test Corp",
                    **{
                        field: live_state[field]
                        for field in (
                            "holding", "active_buy_volume", "active_sell_volume",
                            "active_buy_count", "active_sell_count", "open_buy_volume",
                            "open_sell_volume", "open_buy_count", "open_sell_count",
                        )
                    },
                }
            ],
        },
    )
    assert result["ok"] is False
    assert result["registry_write_committed"] is True
    assert result["post_audit_available"] is False
    assert result["campaign_transition_readback_confirmed"] is False
    assert result["registered_count"] == 1
    assert reads == 2


@pytest.mark.parametrize("post_write_change", ["offsetting_trades", "cash_only", "ambiguous_cash"])
def test_mcp_campaign_transition_rechecks_chronology_after_registry_write(monkeypatch, post_write_change):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.rows = [
                {
                    "transactionId": "posted-sale-1",
                    "account": {"id": "acc-1"},
                    "orderbook": {"id": "ob-1"},
                    "type": "SELL",
                    "tradeDate": "2026-10-16",
                    "volume": 3,
                    "priceInTransactionCurrency": 100,
                    "amount": 300,
                    "status": "FILLED",
                }
            ]
            self.reads = 0

        def get_transactions_details(self, **_kwargs):
            self.reads += 1
            return {"transactions": list(self.rows), "totalCount": len(self.rows)}

    app = AvanzaTradingTui()
    avanza = FakeAvanza()
    avanza.rows.append(_campaign_cash_withdrawal_fixture())
    session = register_synthetic_tenant(app, avanza)
    prior_entry = {
        "tenant_session_id": session.session_id,
        "source": "MCP_REVIEWED_CLEAN_SHEET",
        "updated_at": "2026-10-15T14:00:00+00:00",
    }
    monkeypatch.setattr(
        app.position_strategy_registry,
        "lookup",
        lambda _account, _book: prior_entry,
    )
    live_state = {
        "account_id": "acc-1",
        "orderbook_id": "ob-1",
        "stock": "Test Corp",
        "holding": 10,
        "active_buy_volume": 0,
        "active_sell_volume": 0,
        "active_buy_count": 0,
        "active_sell_count": 0,
        "open_buy_volume": 0,
        "open_sell_volume": 0,
        "open_buy_count": 0,
        "open_sell_count": 0,
    }
    transition = {
        "transition_id": "transition-1",
        "source_transaction_id": "posted-sale-1",
        "source_transaction_at": "2026-10-16",
        "source_antal": 3,
        "stop_terminal_cause": "UNKNOWN",
    }

    def audit(*_args, **_kwargs):
        return {
            "complete": True,
            "stoploss_strategy": {"complete": True},
            "stop_error_count": 0,
            "order_error_count": 0,
            "position_strategy": {
                "positions": [
                    {
                        **live_state,
                        "latest_campaign_transition": {
                            "transition_id": "transition-1",
                            "source_transaction_id": "posted-sale-1",
                        },
                    }
                ]
            },
        }

    def persist(*_args, **_kwargs):
        if post_write_change == "cash_only":
            return [{"holding": 10}]
        if post_write_change == "ambiguous_cash":
            avanza.rows[-1]["executionId"] = "new-execution-evidence"
            return [{"holding": 10}]
        # A second SELL and offsetting BUY leave the same net holding.
        for side, source_id, amount in (
            ("SELL", "posted-sale-2", 200),
            ("BUY", "posted-buy-1", -200),
        ):
            avanza.rows.append(
                {
                    **avanza.rows[0],
                    "transactionId": source_id,
                    "type": side,
                    "volume": 2,
                    "amount": amount,
                }
            )
        return [{"holding": 10}]

    monkeypatch.setattr(app, "require_mcp_metadata_write", lambda _confirmed: None)
    monkeypatch.setattr(app, "position_strategy_live_snapshot", audit)
    monkeypatch.setattr(
        app, "preview_existing_position_strategies", lambda *_a, **_k: [{"holding": 10}]
    )
    monkeypatch.setattr(app, "ensure_position_strategy_registry_writable", lambda: None)
    monkeypatch.setattr(app, "persist_existing_position_strategies", persist)
    result = app._execute_mcp_tool_inner(
        "avanza_position_strategy_register_batch",
        {
            "account_id": "acc-1",
            "confirm": True,
            "items": [
                {
                    "order_book_id": "ob-1",
                    "instrument": "Test Corp",
                    **{
                        field: live_state[field]
                        for field in (
                            "holding", "active_buy_volume", "active_sell_volume",
                            "active_buy_count", "active_sell_count", "open_buy_volume",
                            "open_sell_volume", "open_buy_count", "open_sell_count",
                        )
                    },
                    "campaign_transition": transition,
                }
            ],
        },
    )
    assert result["ok"] is (post_write_change == "cash_only")
    assert result["registry_write_committed"] is True
    assert result["campaign_transition_readback_confirmed"] is (post_write_change == "cash_only")
    assert result["campaign_transition_readback"][0]["registry_confirmed"] is True
    assert result["campaign_transition_readback"][0]["chronology_readback_confirmed"] is (post_write_change == "cash_only")
    if post_write_change != "cash_only":
        expected = "MULTI_FILL_TRANSITION_REQUIRED" if post_write_change == "offsetting_trades" else "without orderbook ID"
        assert expected in result["campaign_transition_readback"][0]["chronology_readback_error"]
    assert avanza.reads == 2


@pytest.fixture
def campaign_clock(monkeypatch, request):
    """One deterministic clock for fixture events, broker captures and registry writes."""
    class Clock(datetime):
        instant = datetime.fromisoformat(getattr(request, "param", "2026-12-11T12:00:00+00:00"))

        @classmethod
        def now(cls, tz=None):
            # Distinct captures and fills must remain strictly ordered even in a frozen test.
            cls.instant += timedelta(microseconds=1)
            return cls.instant.astimezone(tz) if tz is not None else cls.instant.replace(tzinfo=None)

    monkeypatch.setattr(sys.modules[__name__], "datetime", Clock)
    for module in ("core.bridge", "core.sessions", "core.snapshots", "position_strategy_registry", "stoploss_strategy_registry"):
        monkeypatch.setattr(f"avanza_mcp.{module}.datetime", Clock)
    return Clock


@pytest.fixture
def position_lifecycle(monkeypatch, campaign_clock):
    """Two durable SELLs close a synthetic plan; the broker has no mutation API."""
    from zoneinfo import ZoneInfo
    from avanza_mcp.tui.app import AvanzaTradingTui

    stockholm = ZoneInfo("Europe/Stockholm")
    now = datetime.now(timezone.utc)
    day = (now.astimezone(stockholm).date() - timedelta(days=2)).isoformat()
    position = {
        "account": {"id": "acc-1"}, "instrument": {"name": "Synthetic", "orderbook": {"id": "book"}},
        "volume": {"value": 10, "unit": "st"},
    }
    sells = [{"source_transaction_id": f"fill-{n}", "source_transaction_at": day, "source_antal": n}
             for n in (6, 4)]
    raw = [{
        "transactionId": item["source_transaction_id"], "account": {"id": "acc-1"}, "orderbook": {"id": "book"},
        "type": "SELL", "tradeDate": day, "date": day + "T00:00:00", "status": "FILLED",
        "volume": {"value": -item["source_antal"], "unit": "", "unitType": "UNITLESS"},
        "priceInTransactionCurrency": {"unit": "SEK", "unitType": "MONETARY", "value": 10},
        "amount": {"unit": "SEK", "unitType": "MONETARY", "value": item["source_antal"] * 10},
        "cancelled": False, "intraday": False, "onCreditAccount": False,
    } for item in sells]
    broker = SimpleNamespace(
        positions=[position], stops=[], orders={"orders": [], "fundOrders": []}, tx={"transactions": raw},
        timezone=stockholm,
    )
    broker.get_accounts_positions = lambda: {"withOrderbook": broker.positions, "withoutOrderbook": []}
    broker.get_all_stop_losses = lambda: broker.stops
    broker.get_orders = lambda: broker.orders
    broker.filter_overrides = {}

    def native_history(**query):
        start, end = query["transactions_from"], query["transactions_to"] or datetime.now(stockholm).date()
        # tradeDate is a broker calendar date, not the UTC day of the instant.
        dated = [(date.fromisoformat((r.get("tradeDate") or r["date"])[:10]), r) for r in broker.tx["transactions"]]
        matching = [r for trade_day, r in dated if start <= trade_day <= end]
        return {
            "transactionsAfterFiltering": len(matching),
            "firstTransactionDate": min((d.isoformat() for d, _ in dated), default=None),
            "transactionsFilter": {
                "accountIds": None, "isin": None, "includeClosedAccounts": False, "includeCancelled": False,
                "transactionTypes": ["UNKNOWN", "SELL", "BUY", "DIVIDEND", "WITHDRAW", "DEPOSIT"],
                "dateRange": {"from": start.isoformat(), "to": end.isoformat()},
                **broker.filter_overrides,
            },
            **broker.tx,  # Negative tests can explicitly contradict the filtered count.
            "transactions": matching[:query["max_elements"]],
        }

    broker.get_transactions_details = native_history
    app = AvanzaTradingTui()
    tenant = register_synthetic_tenant(app, broker)
    scope = {"tenant_session_id": tenant.session_id, "account_id": "acc-1"}
    plan = {
        "order_book_id": "book", "instrument": "Synthetic", "ticker": "SYN", "venue": "TEST",
        "holding": 10, "active_buy_volume": 0, "active_sell_volume": 0,
        "active_buy_count": 0, "active_sell_count": 0, "open_buy_volume": 0, "open_sell_volume": 0,
        "open_buy_count": 0, "open_sell_count": 0, "strategy_class": "TACTICAL",
        "horizon": "Review", "thesis": "Synthetic thesis", "gate": "Fresh native evidence",
        "audit_status": "REVIEW", "recommendation": "Review shortfall", "priority": "A",
        "bucket": "REVIEW", "stance": "REVIEW", "next_gate": "Review exact orders",
        "protection_classification": "REPAIR_REQUIRED", "protection_reason": "Synthetic protection shortfall",
    }
    register = "avanza_position_strategy_register_batch"
    app.mcp_write_enabled = True
    with monkeypatch.context() as dated_review:
        dated_review.setattr(campaign_clock, "instant", now - timedelta(days=4))
        app.execute_mcp_tool(register, {**scope, "items": [plan], "confirm": True})
    return app, broker, scope, plan, sells


@pytest.mark.parametrize("scenario,message", [
    ("later_day", None), ("anchor_day", None), ("legacy", None),
    ("wrong_total", "Antal sum"), ("wrong_delta", "holding delta"), ("wrong_amount", "economics mismatch"),
    ("extra_buy", "review day"), ("later_buy", "intervening BUY"), ("intraday", "durable transaction ID"),
    ("extra_id", "source set"), ("duplicate_id", "unique durable"), ("partial_history", "count"),
    ("stale_native_price", None), ("conflicting_shape", "singular ID/date"),
    ("overlapping_evidence", "every exact sale source"),
])
def test_campaign_transition_split_sell_sources(position_lifecycle, campaign_clock, monkeypatch, scenario, message):
    from copy import deepcopy
    from zoneinfo import ZoneInfo
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry, position_strategy_live_fingerprint

    app, broker, scope, plan, _ = position_lifecycle
    registry = app.position_strategy_registry
    register = "avanza_position_strategy_register_batch"
    now = datetime.now(timezone.utc)
    prior_time = now - timedelta(days=3) if scenario in ("later_day", "legacy", "later_buy") else now
    stockholm_day = now.astimezone(ZoneInfo("Europe/Stockholm")).date().isoformat()
    broker.positions[0]["volume"]["value"] = 24
    broker.stops = [{"id": "slice", "status": "ACTIVE", "account": {"id": "acc-1"},
                     "orderbook": {"id": "book", "name": "Synthetic"}, "order": {"type": "SELL", "volume": 6}}]
    with monkeypatch.context() as dated:
        if prior_time != now:
            dated.setattr(campaign_clock, "instant", prior_time)
        app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
            "stop_loss_id": "slice", "order_book_id": "book", "side": "SELL", "volume": 6,
            "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Reviewed synthetic slice."}]})
        app.execute_mcp_tool(register, {**scope, "confirm": True, "items": [{
            **plan, "holding": 24, "active_sell_volume": 6, "active_sell_count": 1,
            "protection_classification": "CALIBRATED_STOP_PROFIT_LADDER", "protection_target_antal": 6, "retained_core_antal": 18,
        }]})
        baseline = "avanza_position_campaign_baseline_register"
        request = {**scope, "items": [{"orderbook_id": "book", "frozen_core_floor_pct": 0.75, "approval_source_id": "review"}]}
        token = app.execute_mcp_tool(baseline, request)["fingerprint"]
        app.execute_mcp_tool(baseline, {**request, "confirm": True, "expected_fingerprint": token})
    prior = registry.lookup("acc-1", "book")
    broker.stops.clear()
    native = broker.tx["transactions"]
    parts = []
    for row, qty in zip(native, (4, 2), strict=True):
        sid = "intra-day-123" if scenario == "intraday" and qty == 2 else f"posted-{qty}"
        if scenario == "overlapping_evidence" and qty == 2:
            sid = "posted-40"
        row.update(transactionId=sid, tradeDate=stockholm_day, date=stockholm_day + "T00:00:00")
        row["volume"]["value"], row["amount"]["value"] = -qty, 10 * qty
        parts.append({"source_transaction_id": sid, "source_transaction_at": stockholm_day, "source_antal": qty})
    if scenario == "legacy":
        native.pop()
        parts.pop()
    if scenario in ("extra_buy", "later_buy"):
        buy = deepcopy(native[0])
        buy.update(transactionId="opposing", type="BUY")
        buy["volume"]["value"], buy["amount"]["value"] = 1, -10
        native.append(buy)
    elif scenario == "extra_id":
        parts.append({**parts[1], "source_transaction_id": "unposted"})
    elif scenario == "wrong_amount":
        parts[0]["source_antal"] = 5
    elif scenario == "duplicate_id":
        parts[1]["source_transaction_id"] = parts[0]["source_transaction_id"]
    elif scenario == "partial_history":
        broker.tx["transactionsAfterFiltering"] = len(native) + 1
    held = broker.positions[0]["volume"]["value"] = 20 if scenario == "legacy" else 19 if scenario == "wrong_delta" else 18
    pre = position_strategy_live_fingerprint(prior)
    transition = {"transition_id": "synthetic-sale", "source_antal": 4 if scenario == "legacy" else 7 if scenario == "wrong_total" else 6,
                  "pre_fingerprint": pre, "post_fingerprint": {**pre, "holding": held, "active_sell_volume": 0, "active_sell_count": 0},
                  "stop_terminal_cause": "UNKNOWN", "evidence_source_ids": [p["source_transaction_id"] for p in parts]}
    if scenario == "legacy":
        transition.update(parts[0])
    else:
        transition["source_transactions"] = list(reversed(parts))
    if scenario == "conflicting_shape":
        transition["source_transaction_id"] = parts[0]["source_transaction_id"]
    if scenario == "overlapping_evidence":
        transition["evidence_source_ids"] = ["native:posted-40"]
    elif scenario == "anchor_day":
        transition["evidence_source_ids"] = [f"native:{sid}" for sid in transition["evidence_source_ids"]]
    args = {**scope, "items": [{**plan, "holding": held, "campaign_transition": transition}]}
    before = registry.path.read_bytes()
    if message:
        with pytest.raises(ValueError, match=message):
            app.execute_mcp_tool(register, {**args, "confirm": True})
        assert registry.path.read_bytes() == before
        return
    preview = app.execute_mcp_tool(register, args)
    assert preview["dry_run"] and registry.path.read_bytes() == before
    if scenario == "stale_native_price":
        original_read = broker.get_transactions_details
        calls = 0
        def changed_read(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                native[0]["priceInTransactionCurrency"]["value"] += 1
            return original_read(**kwargs)
        broker.get_transactions_details = changed_read
    result = app.execute_mcp_tool(register, {**args, "confirm": True})
    assert result["registry_write_committed"] and not result["broker_mutation"]
    assert result["campaign_transition_readback_confirmed"] is (scenario != "stale_native_price")
    saved = PositionStrategyRegistry(registry.path).lookup("acc-1", "book")
    assert saved["campaign"] == prior["campaign"] and saved["protection_classification"] == "REPAIR_REQUIRED"
    sale = saved["campaign_history"][0]
    assert sale["source_antal"] == 24 - held and sale["stop_terminal_cause"] == "UNKNOWN"
    if scenario == "legacy":
        assert sale["source_transaction_id"] == parts[0]["source_transaction_id"] and "source_transactions" not in sale
        return
    assert sale["source_transactions"] == sorted(parts, key=lambda p: p["source_transaction_id"])
    assert sale["intervening_source_ids"] == ["posted-2", "posted-4"] and "source_transaction_id" not in sale
    assert [r["transaction_id"] for r in sale["verified_sell_sources"]] == ["posted-2", "posted-4"]
    if scenario == "anchor_day":
        assert all(r["chronology_basis"] == "COMPLETE_SELL_INVENTORY_PARITY" and r["executed_at"] == stockholm_day
                   for r in sale["verified_sell_sources"])
    before = registry.path.read_bytes()
    # A new transition ID and one new source cannot reuse any component of the old sale.
    overlap = {**transition, "transition_id": "different-step", "source_transactions": [
        parts[0], {**parts[1], "source_transaction_id": "never-before-posted"}]}
    with pytest.raises(ValueError, match="already allocated"):
        registry.preview_many_existing([{**plan, "campaign_transition": overlap, "live_state": transition["post_fingerprint"]}],
                                       tenant_session_id=scope["tenant_session_id"], source="MCP_REVIEWED_CLEAN_SHEET")
    assert registry.path.read_bytes() == before
    if scenario == "later_day":
        # A second otherwise valid group cannot reuse the six units of allowance.
        next_time = datetime.now(broker.timezone).isoformat()
        next_parts = []
        for i, row in enumerate(native):
            sid = f"subsequent-{i}"
            row.update(transactionId=sid, tradeDate=next_time)
            row["volume"]["value"], row["amount"]["value"] = -1, 10
            next_parts.append({"source_transaction_id": sid, "source_transaction_at": next_time, "source_antal": 1})
        broker.positions[0]["volume"]["value"] = 16
        following = {**transition, "transition_id": "subsequent", "source_transactions": next_parts,
                     "source_antal": 2, "evidence_source_ids": [p["source_transaction_id"] for p in next_parts],
                     "pre_fingerprint": sale["post_fingerprint"], "post_fingerprint": {**sale["post_fingerprint"], "holding": 16}}
        with pytest.raises(ValueError, match="cumulative sale allowance"):
            app.execute_mcp_tool(register, {**scope, "confirm": True, "items": [{**plan, "holding": 16, "campaign_transition": following}]})
        assert registry.path.read_bytes() == before


def test_mcp_campaign_baseline_preview_refresh_and_metadata_only_write(position_lifecycle):
    app, broker, scope, _, _ = position_lifecycle
    tool = "avanza_position_campaign_baseline_register"
    args = {**scope, "items": [{"orderbook_id": "book", "frozen_core_floor_pct": 0.75, "approval_source_id": "approval-1"}]}
    registry = app.position_strategy_registry
    original = registry.path.read_bytes()
    app.mcp_write_enabled = False
    preview = app.execute_mcp_tool(tool, args)
    campaign = preview["items"][0]["campaign"]
    assert (campaign["approved_baseline_antal"], campaign["frozen_core_floor_antal"], campaign["cumulative_sale_allowance_antal"]) == (10, 8, 2)
    assert registry.path.read_bytes() == original and not preview["rejections"]
    confirm = {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]}
    with pytest.raises(PermissionError, match="read-only"):
        app.execute_mcp_tool(tool, confirm)
    app.mcp_write_enabled = True
    broker.positions[0]["volume"]["value"] = 11
    with pytest.raises(ValueError, match="Live fingerprint"):
        app.execute_mcp_tool(tool, confirm)
    assert registry.path.read_bytes() == original
    broker.positions[0]["volume"]["value"] = 10
    with pytest.raises(ValueError, match="tenant_session_id"):
        app.execute_mcp_tool(tool, {k: v for k, v in confirm.items() if k != "tenant_session_id"})
    assert not app.account_live_trading_authorized(scope["account_id"])
    result = app.execute_mcp_tool(tool, confirm)
    assert result["ok"] and result["registry_readback_confirmed"] and result["broker_evidence_confirmed"]
    assert result["registry_write_committed"] and not result["broker_mutation"] and not result["trade_authority"]
    assert registry.lookup(scope["account_id"], "book")["campaign"]["campaign_id"] == campaign["campaign_id"]
    assert app.execute_mcp_tool(tool, args)["rejections"][0]["reason"] == "Campaign already set; baseline is immutable."


@pytest.mark.parametrize("clock", ["2026-03-29T02:30:00.000", "2026-10-25T02:30:00.000"])
def test_campaign_buy_refresh_rejects_nonunique_stockholm_clock(clock):
    from avanza_mcp.records import native_trade_datetime

    with pytest.raises(ValueError, match="native UTC offset"):
        native_trade_datetime(clock)


@pytest.mark.parametrize("event", ["one_buy", "two_buys", "sell", "offsetting", "mismatch", "over_allowance", "truncated", "compact_date_sell",
                                   "anchor_buy", "anchor_multiple", "anchor_partial", "anchor_mixed", "anchor_sell",
                                   "anchor_timed_mix", "anchor_truncated", "anchor_plus_later"])
def test_campaign_buy_refresh_keeps_original_sale_limits(position_lifecycle, event, campaign_clock):
    from copy import deepcopy
    from zoneinfo import ZoneInfo
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry

    app, broker, scope, plan, _ = position_lifecycle
    stockholm = ZoneInfo("Europe/Stockholm")
    review_at = campaign_clock.instant
    if event == "anchor_plus_later":
        # A broker-verified baseline on an earlier day, followed by a later review.
        campaign_clock.instant -= timedelta(days=2)
    registry = app.position_strategy_registry
    register = "avanza_position_strategy_register_batch"
    broker.positions[0]["volume"]["value"] = 5
    broker.stops = [{"id": side, "status": "ACTIVE", "account": {"id": "acc-1"},
                     "orderbook": {"id": "book", "name": "Synthetic"}, "order": {"type": side, "volume": 1}}
                    for side in ("SELL", "BUY")]
    app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [
        {"stop_loss_id": s, "order_book_id": "book", "side": s, "volume": 1,
         "strategy_intent": intent, "strategy_reason": "Independent synthetic review."}
        for s, intent in (("SELL", "TACTICAL_HARVEST"), ("BUY", "TACTICAL_RECOVERY"))]})
    plan.update(holding=5, active_sell_volume=1, active_sell_count=1, active_buy_volume=1, active_buy_count=1,
                protection_classification="CALIBRATED_STOP_PROFIT_LADDER", protection_target_antal=1, retained_core_antal=4)
    app.execute_mcp_tool(register, {**scope, "confirm": True, "items": [plan]})
    baseline = "avanza_position_campaign_baseline_register"
    req = {**scope, "items": [{"orderbook_id": "book", "approval_source_id": "synthetic-approval", "frozen_core_floor_pct": 0.75}]}
    token = app.execute_mcp_tool(baseline, req)["fingerprint"]
    app.execute_mcp_tool(baseline, {**req, "expected_fingerprint": token, "confirm": True})
    prior = registry.lookup("acc-1", "book")
    if event == "anchor_plus_later":
        campaign_clock.instant = review_at
    broker.stops.pop()
    buy = deepcopy(broker.tx["transactions"][0])
    native_local_time = datetime.now(ZoneInfo("Europe/Stockholm")).replace(tzinfo=None).isoformat()
    buy.update(transactionId="buy-1", type="BUY", tradeDate=native_local_time)
    buy["volume"]["value"], buy["amount"]["value"] = 1, -10
    qty = 1
    broker.tx["transactions"] = [buy]
    if event == "two_buys":
        qty += 1
        broker.tx["transactions"].append({**deepcopy(buy), "transactionId": "buy-2"})
    elif event in ("sell", "offsetting"):
        sale = deepcopy(buy)
        sale.update(type="SELL", transactionId="new-sale")
        sale["volume"]["value"], sale["amount"]["value"] = -1, 10
        broker.tx["transactions"] = [sale, buy] if event == "offsetting" else [sale]
        qty = 0 if event == "offsetting" else -1
    elif event == "compact_date_sell":
        sale = deepcopy(buy)
        sale.update(type="SELL", transactionId="ambiguous-sale",
                    tradeDate=datetime.fromisoformat(prior["campaign"]["baseline_at"]).astimezone(ZoneInfo("Europe/Stockholm")).strftime("%Y%m%d"))
        sale["volume"]["value"], sale["amount"]["value"] = -1, 10
        broker.tx["transactions"].append(sale)
    elif event == "mismatch":
        qty += 1
    elif event == "truncated":
        broker.tx["transactionsAfterFiltering"] = 9
    elif event == "over_allowance":
        broker.stops[0]["order"]["volume"] = 2
        app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
            "stop_loss_id": "SELL", "order_book_id": "book", "side": "SELL", "volume": 2,
            "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Separately reviewed synthetic broker change."}]})
    anchor_day = datetime.fromisoformat(prior["campaign"]["baseline_at"]).astimezone(stockholm).date()
    if event.startswith("anchor_"):
        buy["tradeDate"] = anchor_day.isoformat()
        if event == "anchor_truncated":
            broker.tx["transactionsAfterFiltering"] = 2
        elif event == "anchor_sell":
            buy.update(type="SELL")
            buy["volume"]["value"], buy["amount"]["value"] = -1, 10
        elif event != "anchor_buy":
            extra = {**deepcopy(buy), "transactionId": "buy-2"}
            broker.tx["transactions"].insert(0, extra)
            if event == "anchor_multiple":
                qty = 2
            elif event == "anchor_plus_later":
                extra["tradeDate"] = (anchor_day + timedelta(days=1)).isoformat()
                qty = 2
            elif event == "anchor_timed_mix":
                extra["tradeDate"] = native_local_time
                qty = 2
            elif event == "anchor_mixed":
                extra.update(type="SELL")
                extra["volume"]["value"], extra["amount"]["value"] = -1, 10
                qty = 0
    held = broker.positions[0]["volume"]["value"] = 5 + qty
    active = broker.stops[0]["order"]["volume"]
    plan.update(holding=held, retained_core_antal=held - active, protection_target_antal=active,
                active_buy_volume=0, active_buy_count=0, active_sell_volume=active)
    args = {**scope, "items": [plan]}
    before = registry.path.read_bytes()
    if event not in {"one_buy", "two_buys", "anchor_buy", "anchor_multiple", "anchor_plus_later"}:
        with pytest.raises(ValueError):
            app.execute_mcp_tool(register, {**args, "confirm": True})
        assert registry.path.read_bytes() == before
        return
    preview = app.execute_mcp_tool(register, args)
    assert preview["items"][0]["non_sale_refresh"]["sell_count"] == 0 and registry.path.read_bytes() == before
    result = app.execute_mcp_tool(register, {**args, "confirm": True})
    saved = PositionStrategyRegistry(registry.path).lookup("acc-1", "book")
    assert result["non_sale_refresh_readback_confirmed"] and not result["broker_mutation"]
    campaign = saved["campaign"]
    assert campaign == prior["campaign"] and saved["campaign_history"] == prior["campaign_history"]
    assert (campaign["approved_baseline_antal"], campaign["frozen_core_floor_antal"],
            campaign["cumulative_sale_allowance_antal"], campaign["sale_consumed_before_history_antal"]) == (5, 4, 1, 0)
    assert (saved["holding"], saved["active_sell_volume"], saved["active_buy_volume"]) == (5 + qty, 1, 0)
    step = saved["exposure_review_history"][-1]
    assert step["kind"] == "CAMPAIGN_BUY_REFRESH" and step["prior_plan"] == prior
    assert [r["transaction_id"] for r in step["proof"]["fills"]] == [f"buy-{n+1}" for n in range(qty)]
    fills = step["proof"]["fills"]
    if event.startswith("anchor_"):
        inferred = [r for r in fills if r.get("chronology_basis") == "COMPLETE_BUY_INVENTORY_PARITY"]
        assert [r["transaction_id"] for r in inferred] == (["buy-1", "buy-2"] if event == "anchor_multiple" else ["buy-1"])
        assert all(r["executed_at"] == anchor_day.isoformat() for r in inferred)
    else:
        instant = datetime.fromisoformat(fills[0]["executed_at"])
        assert instant.astimezone(stockholm).replace(tzinfo=None).isoformat() == native_local_time


@pytest.mark.parametrize("event", ["removed", "holding_change", "sell", "offsetting", "truncated", "overcommitted"])
def test_campaign_exposure_refresh_after_stop_removal(position_lifecycle, event):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry

    app, broker, scope, plan, _ = position_lifecycle
    registry = app.position_strategy_registry
    register = "avanza_position_strategy_register_batch"
    broker.stops = [{"id": "reviewed-slice", "status": "ACTIVE", "account": {"id": "acc-1"},
                     "orderbook": {"id": "book", "name": "Synthetic"}, "order": {"type": "SELL", "volume": 2}}]
    app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
        "stop_loss_id": "reviewed-slice", "order_book_id": "book", "side": "SELL", "volume": 2,
        "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Reviewed synthetic slice."}]})
    app.execute_mcp_tool(register, {**scope, "confirm": True, "items": [{
        **plan, "active_sell_volume": 2, "active_sell_count": 1, "protection_classification": "CALIBRATED_STOP_PROFIT_LADDER",
        "protection_target_antal": 2, "retained_core_antal": 8}]})
    baseline = "avanza_position_campaign_baseline_register"
    approval = {**scope, "items": [{"orderbook_id": "book", "frozen_core_floor_pct": 0.75, "approval_source_id": "review"}]}
    token = app.execute_mcp_tool(baseline, approval)["fingerprint"]
    app.execute_mcp_tool(baseline, {**approval, "confirm": True, "expected_fingerprint": token})
    prior = registry.lookup("acc-1", "book")
    broker.stops.clear()
    sale = deepcopy(broker.tx["transactions"][0])
    broker.tx["transactions"] = []
    plan.update(protection_classification="NAMED_EXCEPTION", protection_reason="Reviewed synthetic unprotected holding.",
                no_stop_exception_evidence=_typed_no_stop_evidence())
    if event == "holding_change":
        plan["holding"] = broker.positions[0]["volume"]["value"] = 9
    elif event in ("sell", "offsetting"):
        sale.update(transactionId="new-synthetic-sell", tradeDate=datetime.now(timezone.utc).isoformat())
        broker.tx["transactions"].append(sale)
        if event == "offsetting":
            buy = deepcopy(sale)
            buy.update(type="BUY", transactionId="offsetting-synthetic-buy")
            buy["volume"]["value"] *= -1
            buy["amount"]["value"] *= -1
            broker.tx["transactions"].append(buy)
    elif event == "truncated":
        broker.tx["transactionsAfterFiltering"] = 1
    elif event == "overcommitted":
        broker.orders["orders"] = [{"id": "unfilled-sell", "accountId": "acc-1", "orderBookId": "book",
                                     "side": "SELL", "status": "OPEN", "volume": 3}]
        plan.update(open_sell_count=1, open_sell_volume=3)
    request = {**scope, "items": [plan]}
    before = registry.path.read_bytes()
    if event != "removed":
        with pytest.raises(ValueError):
            app.execute_mcp_tool(register, {**request, "confirm": True})
        assert registry.path.read_bytes() == before
        return
    preview = app.execute_mcp_tool(register, request)
    assert preview["items"][0]["non_sale_refresh"]["sell_count"] == 0 and registry.path.read_bytes() == before
    result = app.execute_mcp_tool(register, {**request, "confirm": True})
    saved = PositionStrategyRegistry(registry.path).lookup("acc-1", "book")
    assert result["non_sale_refresh_readback_confirmed"] and not result["broker_mutation"]
    assert saved["campaign"] == prior["campaign"] and saved["campaign_history"] == prior["campaign_history"]
    assert saved["active_sell_volume"] == 0 and saved["protection_classification"] == "NAMED_EXCEPTION"
    step = saved["exposure_review_history"][-1]
    assert step["kind"] == "CAMPAIGN_EXPOSURE_ONLY" and step["proof"]["fills"] == []
    assert step["prior_plan"] == prior and step["proof"]["chronology_anchor"] == saved["campaign"]["baseline_at"]


@pytest.mark.parametrize("active_sell", [0, 2])
def test_mcp_pending_protection_registers_only_a_shortfall(position_lifecycle, active_sell):
    app, broker, scope, plan, _sells = position_lifecycle
    now = datetime.now(timezone.utc)
    pending = {"target_sell_antal": 4, "retained_core_antal": 6, "evidence_source_ids": ["review-1"],
               "decision_at": (now - timedelta(minutes=5)).isoformat(),
               "next_review_at": (now + timedelta(days=1)).isoformat()}
    tool = "avanza_position_strategy_register_batch"
    if active_sell:
        broker.stops = [{"id": "reviewed-stop", "orderbook": {"id": "book", "name": "Synthetic"},
                         "account": {"id": "acc-1"}, "status": "ACTIVE",
                         "order": {"type": "SELL", "volume": active_sell}}]
        app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
            "stop_loss_id": "reviewed-stop", "order_book_id": "book", "side": "SELL", "volume": active_sell,
            "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Reviewed synthetic tactical target.",
        }]})
        plan = {**plan, "active_sell_volume": active_sell, "active_sell_count": 1}
        calibrated = {**plan, "protection_classification": "CALIBRATED_STOP_PROFIT_LADDER",
                      "protection_target_antal": active_sell, "retained_core_antal": 10 - active_sell}
        app.execute_mcp_tool(tool, {**scope, "confirm": True, "items": [calibrated]})
    args = {**scope, "items": [{**plan, "pending_protection": pending}]}
    with pytest.raises(ValueError, match="tenant_session_id"):
        app.execute_mcp_tool(tool, {k: v for k, v in args.items() if k != "tenant_session_id"})
    assert app.execute_mcp_tool(tool, args)["items"][0]["pending_protection"] == pending
    result = app.execute_mcp_tool(tool, {**args, "confirm": True})
    assert result["registry_write_committed"] and not result["broker_mutation"]
    assert not result["ok"] and not result["governance_review_eligible"]
    projection = result["position_strategy"]["positions"][0]["broker_sell_protection"]
    assert projection["pending_sell_gap_antal"] == 4 - active_sell and not projection["trade_authority"]
    assert projection["strategy_target_coverage_status"] == "UNDERCOVERED"
    broker.orders["orders"] = [{"id": "unknown", "accountId": "acc-1", "orderBookId": "book",
                                "status": "OPEN", "volume": 5}]
    with pytest.raises(ValueError, match="side"):
        app.execute_mcp_tool(tool, {**args, "confirm": True})


def _mixed_position_case(position_lifecycle, monkeypatch, *, reviewed_absent=True):
    app, broker, scope, plan, sells = position_lifecycle
    registry = app.position_strategy_registry
    prior = registry.lookup("acc-1", "book")
    assert (prior["holding"], prior["active_sell_volume"], prior["active_sell_count"]) == (10, 0, 0)
    buy, sale = broker.tx["transactions"]
    buy.update(transactionId="buy-6", type="BUY")
    buy["amount"]["value"] *= -1
    buy["volume"]["value"] *= -1
    broker.positions[0]["volume"]["value"] += buy["volume"]["value"] + sale["volume"]["value"]
    for row in (buy, sale):
        row["id"] = row.pop("transactionId")
        row.pop("status")
    now = datetime.now(timezone.utc)
    observed_at = (now - timedelta(days=2)).isoformat()
    monkeypatch.setattr("avanza_mcp.stoploss_strategy_registry._utc_timestamp", lambda: observed_at)
    # Both stops were established after the reviewed snapshot. Only the
    # residual remains on the native active list at the time of this review.
    for stop_id, antal, expiry in (("lapsed", 3, -1), ("residual", 2, 7)):
        broker.stops.append({
            "id": stop_id, "status": "ACTIVE", "account": {"id": "acc-1"},
            "orderbook": {"id": "book", "name": "Synthetic"},
            "order": {"type": "SELL", "volume": antal, "price": 54, "priceType": "MONETARY"},
            "trigger": {"type": "LESS_OR_EQUAL", "value": 55, "valueType": "MONETARY",
                        "validUntil": (now + timedelta(days=expiry)).date().isoformat()},
        })
    app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [
        {"stop_loss_id": stop["id"], "order_book_id": "book", "side": "SELL",
         "volume": stop["order"]["volume"], "strategy_intent": "TACTICAL_HARVEST",
         "strategy_reason": "Reviewed synthetic tactical target."} for stop in broker.stops
        if reviewed_absent or stop["id"] != "lapsed"
    ]})
    broker.stops.pop(0)
    current = {
        **plan, "holding": 12, "active_sell_volume": 2, "active_sell_count": 1,
        "pending_protection": {
            "target_sell_antal": 5, "retained_core_antal": 7,
            "decision_at": (now - timedelta(minutes=1)).isoformat(),
            "next_review_at": (now + timedelta(days=1)).isoformat(),
            "evidence_source_ids": ["review-of-synthetic-target", "buy-6", sale["id"], "residual"],
        },
    }
    return app, broker, scope, current, prior, sells


def test_mcp_pending_protection_rejects_mixed_fills_and_expired_stop_drift(position_lifecycle, monkeypatch):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint

    app, broker, scope, current, prior, sells = _mixed_position_case(position_lifecycle, monkeypatch)
    broker_before = deepcopy((broker.positions, broker.stops, broker.orders, broker.tx))
    registry = app.position_strategy_registry
    registry_before = registry.path.read_bytes()
    transition = {
        **sells[1], "transition_id": "review-final-sale", "stop_terminal_cause": "UNKNOWN",
        "evidence_source_ids": [sells[1]["source_transaction_id"]],
        "pre_fingerprint": position_strategy_live_fingerprint(prior),
        "post_fingerprint": position_strategy_live_fingerprint({**current, **scope, "orderbook_id": "book"}),
    }
    for item, reason in (
        (current, "pending_protection requires a current reviewed live fingerprint."),
        ({**current, "campaign_transition": transition},
         "MULTI_FILL_TRANSITION_REQUIRED: exactly one intervening SELL is supported."),
    ):
        for confirm in (False, True):
            with pytest.raises(ValueError) as rejected:
                app.execute_mcp_tool("avanza_position_strategy_register_batch", {
                    **scope, "items": [item], "confirm": confirm,
                })
            assert str(rejected.value) == reason
            assert registry.lookup("acc-1", "book") == prior and registry.path.read_bytes() == registry_before
            assert (broker.positions, broker.stops, broker.orders, broker.tx) == broker_before


@pytest.fixture
def mixed_pending_case(position_lifecycle, monkeypatch, request):
    documented = getattr(request, "param", True)
    app, broker, scope, current, prior, _ = _mixed_position_case(
        position_lifecycle, monkeypatch, reviewed_absent=documented,
    )
    primary = broker.tx["transactions"]
    day = primary[0]["tradeDate"]
    for index, (typ, detail, cash) in enumerate((
        ("DEPOSIT", "DEPOSIT", 100), ("WITHDRAW", "PARTIAL_REPURCHASE_DATA_CLEARING", -20),
        ("UNKNOWN", "RISK_COST", -3), ("UNKNOWN", "PENSION_TAX", -7),
    )):
        base = _campaign_cash_withdrawal_fixture()
        del base["transactionId"]
        primary.append({
            **base, "id": f"cash-{index}", "type": typ, "backofficeType": detail,
            "amount": {"unitType": "MONETARY", "unit": "SEK", "value": cash, "decimalPrecision": 2},
            "onCreditAccount": False, "date": day + "T00:00:00", "tradeDate": day,
            "description": "Synthetic posted cash", "backofficeTypeText": detail,
            "verificationNumber": str(index), "availabilityDate": day, "settlementDate": day,
        })
    # Provider count covers the full native collection before local scoping.
    primary.append({**primary[0], "id": "other-account-fill", "account": {"id": "other-account"}})
    broker.orders.update(cancelledOrders=[], accounts=[{"id": "other-account", "orders": [], "fundOrders": []}])
    args = {**scope, "orderbook_id": "book", **{k: current[k] for k in ("pending_protection", "protection_reason", "next_gate")}}
    if documented:
        args["absent_stop_ids"] = ["lapsed"]
    return app, broker, args, prior


@pytest.mark.parametrize("intraday", [False, True])
def test_mcp_reconcile_pending_withdraw_risk_cost(mixed_pending_case, intraday):
    app, broker, args, _ = mixed_pending_case
    risk = next(row for row in broker.tx["transactions"] if row.get("backofficeType") == "RISK_COST")
    risk.update(type="WITHDRAW", description="Riskpremie", intraday=intraday)
    if intraday:
        with pytest.raises(ValueError, match="without orderbook ID"):
            app.execute_mcp_tool("avanza_position_strategy_reconcile_pending", args)
    else:
        result = app.execute_mcp_tool("avanza_position_strategy_reconcile_pending", args)
        assert risk["id"] in result["verified_proof"]["excluded_cash_source_ids"]


@pytest.fixture
def frozen_campaign_case(position_lifecycle, campaign_clock, monkeypatch):
    from copy import deepcopy

    app, broker, scope, plan, _ = position_lifecycle
    now = datetime.now(broker.timezone)

    base = "avanza_position_campaign_baseline_register"
    approval = {**scope, "items": [{"orderbook_id": "book", "frozen_core_floor_pct": 0.5,
                                    "approval_source_id": "original-review"}]}
    with monkeypatch.context() as dated:
        dated.setattr(campaign_clock, "instant", now.astimezone(timezone.utc) - timedelta(days=3))
        token = app.execute_mcp_tool(base, approval)["fingerprint"]
        app.execute_mcp_tool(base, {**approval, "confirm": True, "expected_fingerprint": token})
    prior = app.position_strategy_registry.lookup("acc-1", "book")
    rows = broker.tx["transactions"]
    rows.append(deepcopy(rows[0]))
    for i, (row, qty) in enumerate(zip(rows, (-2, -1, 2), strict=True)):
        row.update(transactionId=f"posted-{i}", type="BUY" if qty > 0 else "SELL",
                   tradeDate=(now - timedelta(days=1, minutes=3-i)).isoformat())
        row["volume"]["value"], row["amount"]["value"] = qty, -10 * qty
    broker.positions[0]["volume"]["value"] = 9
    for side in ("BUY", "SELL"):
        sid = "reviewed-" + side
        broker.stops.append({
            "id": sid, "status": "ACTIVE", "account": {"id": scope["account_id"]},
            "orderbook": {"id": "book", "name": "Synthetic"},
            "order": {"type": side, "volume": 1, "price": 55, "priceType": "MONETARY"},
            "trigger": {"type": "LESS_OR_EQUAL", "value": 55, "valueType": "MONETARY",
                        "validUntil": (now + timedelta(days=5)).date().isoformat()},
        })
        app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
            "stop_loss_id": sid, "order_book_id": "book", "side": side, "volume": 1,
            "strategy_intent": "TACTICAL_RECOVERY" if side == "BUY" else "TACTICAL_HARVEST",
            "strategy_reason": "Independently reviewed synthetic order."}]})
    args = {**scope, "orderbook_id": "book", "execution_ids": [r["transactionId"] for r in rows],
            "next_gate": plan["next_gate"], "protection_reason": plan["protection_reason"]}
    return app, broker, args, prior


@pytest.mark.parametrize(("changes", "cash_only"), [
    ({"volume": None}, True),
    ({"volume": {"value": 0}}, True),
    ({"volume": {"value": 8, "unit": "", "unitType": "UNITLESS"}}, True),
    ({"volume": {"value": 8, "unit": "", "unitType": "UNITLESS"}, "in_window": True}, True),
    ({"volume": {"value": -1}}, False),
    ({"volume": {"value": 1}, "backofficeType": "SPLIT"}, False),
    ({"type": "UNKNOWN", "backofficeType": "INSTRUMENT_EXCHANGE", "volume": 1}, False),
    ({"volume": "invalid"}, False),
    ({"amount": {"value": -1, "unit": "SEK"}}, False),
    ({"date": "2000-01-01"}, False),
    ({"tradeDate": "2099-12-31"}, False),
    ({"side": "BUY"}, False),
    ({"type": "BUY", "volume": 1}, False),
    ({"type": "SELL", "volume": -1}, False),
])
def test_campaign_replay_distinguishes_earlier_ex_date_from_execution(frozen_campaign_case, changes, cash_only):
    app, broker, args, _ = frozen_campaign_case
    history = broker.get_transactions_details

    def paid_in_window(**query):
        result = history(**query)
        fields = dict(changes)
        ex_date = query["transactions_from"] - timedelta(days=0 if fields.pop("in_window", False) else 10)
        result["transactions"].append({
            "id": "distribution", "account": {"id": "acc-1"}, "orderbook": {"id": "book"},
            "type": "DIVIDEND", "backofficeType": "DIVIDEND", "date": query["transactions_to"].isoformat() + "T00:00:00",
            "tradeDate": ex_date.isoformat(), "amount": {"value": 5, "unit": "SEK", "unitType": "MONETARY"},
            "intraday": False, "cancelled": False, **fields,
        })
        result["transactionsAfterFiltering"] += 1
        return result

    broker.get_transactions_details = paid_in_window
    tool = "avanza_position_strategy_reconcile_campaign"
    if not cash_only:
        with pytest.raises(ValueError, match="outside the complete native window|invalid finite native quantity"):
            app.execute_mcp_tool(tool, args)
        return
    proof = app.execute_mcp_tool(tool, args)["verified_proof"]
    assert set(proof["native_chronology"]["excluded_cash_hashes"]) == {"distribution"}
    assert [row["transaction_id"] for row in proof["fills"]] == args["execution_ids"]


@pytest.fixture
def dividend_pair(frozen_campaign_case):
    app, broker, args, _ = frozen_campaign_case
    history = broker.get_transactions_details
    day = datetime.fromisoformat(broker.tx["transactions"][0]["tradeDate"]).date()
    common = {"account": {"id": "acc-1"}, "orderbook": {"id": "book"}, "intraday": False, "cancelled": False,
              "tradeDate": (day - timedelta(days=14)).isoformat(), "date": day.isoformat() + "T00:00:00"}
    credit = {**common, "id": "credit", "type": "DIVIDEND", "backofficeType": "CASH_DIVIDEND",
              "volume": {"value": 8, "unit": "", "unitType": "UNITLESS"}, "noteId": "note", "volumeFactor": 1,
              "priceInTradedCurrency": {"unit": "USD", "value": 1.25},
              "amount": {"value": 10, "unit": "USD", "unitType": "MONETARY"}}
    tax = {**common, "id": "tax", "type": "FOREIGN_TAX", "amount": {"value": -1.5, "unit": "USD", "unitType": "MONETARY"}}

    def paid_in_window(**query):
        result = history(**query)
        return {**result, "transactions": [tax, *result["transactions"], credit],
                "transactionsAfterFiltering": result["transactionsAfterFiltering"] + 2}

    broker.get_transactions_details = paid_in_window
    return app, args, credit, tax


@pytest.mark.parametrize("shape", [
    {}, {"type": "DIVIDEND", "backofficeType": "FOREIGN_TAX", "quantity": 0},
    {"type": "UNKNOWN", "backofficeType": "FOREIGN_TAX"},
    {"type": "WITHDRAW", "backofficeType": "WITHHOLDING_TAX", "volume": {"value": 0}},
])
def test_campaign_replay_excludes_paired_dividend_and_withholding_tax(dividend_pair, shape):
    from avanza_mcp.core.position_strategy import evidence_digest

    app, args, credit, tax = dividend_pair
    tax.update(shape)
    proof = app.execute_mcp_tool("avanza_position_strategy_reconcile_campaign", args)["verified_proof"]
    assert proof["native_chronology"]["excluded_cash_hashes"] == {
        "credit": evidence_digest(credit), "tax": evidence_digest(tax)}
    assert proof["excluded_cash_source_ids"] == ["credit", "tax"]
    assert [row["transaction_id"] for row in proof["fills"]] == args["execution_ids"]


@pytest.mark.parametrize("changes", [
    {"date": "2000-01-01"}, {"date": "2099-12-31"}, {"date": None}, {"tradeDate": "2000-01-01"},
    {"id": "intra-day-tax"}, {"cancelled": True}, {"intraday": True}, {"quantity": 1}, {"volume": -1},
    {"type": "UNKNOWN", "backofficeType": "SPLIT"}, {"side": "SELL"}, {"amount": {"value": 1, "unit": "USD"}},
])
def test_campaign_replay_rejects_unpaired_or_unsafe_withholding(dividend_pair, changes):
    app, args, _, tax = dividend_pair
    tax.update(changes)
    with pytest.raises(ValueError):
        app.execute_mcp_tool("avanza_position_strategy_reconcile_campaign", args)


def test_mcp_reconcile_frozen_campaign_gross_replay(frozen_campaign_case):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry

    app, broker, args, prior = frozen_campaign_case
    before = deepcopy((broker.positions, broker.stops, broker.orders, broker.tx))
    tool = "avanza_position_strategy_reconcile_campaign"
    app.mcp_write_enabled = False
    preview = app.execute_mcp_tool(tool, args)
    assert preview["dry_run"] and app.position_strategy_registry.lookup("acc-1", "book") == prior
    confirm = {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]}
    with pytest.raises(PermissionError, match="read-only"):
        app.execute_mcp_tool(tool, confirm)
    app.mcp_write_enabled = True
    with pytest.raises(ValueError, match="expected_fingerprint"):
        app.execute_mcp_tool(tool, {**confirm, "next_gate": "Different decision"})
    assert app.position_strategy_registry.lookup("acc-1", "book") == prior
    assert not app.account_live_trading_authorized(args["account_id"])
    result = app.execute_mcp_tool(tool, confirm)
    assert result["registry_write_committed"] and result["metadata_readback_confirmed"]
    assert not any(result[k] for k in ("broker_mutation", "trade_authority", "governance_complete"))
    entry = PositionStrategyRegistry(app.position_strategy_registry.path).lookup("acc-1", "book")
    assert entry == result["position_strategy"] and entry["campaign"] == prior["campaign"]
    assert entry["protection_classification"] == "REPAIR_REQUIRED"
    assert (entry["holding"], entry["active_sell_volume"], entry["active_buy_volume"]) == (9, 1, 1)
    assert [r["source_antal"] for r in entry["campaign_history"]] == [3]
    proof = entry["exposure_review_history"][-1]["proof"]
    assert [(r["transaction_id"], r["signed_antal"]) for r in proof["fills"]] == [
        ("posted-0", -2), ("posted-1", -1), ("posted-2", 2)]
    assert [r["stop_loss_id"] for r in proof["current_buy_stops"]] == ["reviewed-BUY"]
    assert proof["current_stops"][0]["reviewed_stop_record"]["strategy_intent"] == "TACTICAL_HARVEST"
    assert (broker.positions, broker.stops, broker.orders, broker.tx) == before
    # A subsequent BUY-stop-only drift replays and preserves the exact prefix,
    # without charging those SELLs again or turning the recorded BUY into recovery credit.
    broker.stops.pop(0)
    args = {**args, "execution_ids": []}
    old_history = entry["campaign_history"]
    review = app.execute_mcp_tool(tool, args)
    after = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": review["fingerprint"]})
    assert after["metadata_readback_confirmed"] and after["position_strategy"]["campaign_history"] == old_history
    assert after["position_strategy"]["exposure_review_history"][:-1] == entry["exposure_review_history"]
    assert after["remaining_sale_allowance_antal"] == 2
    broker.tx["transactions"].pop(0)
    broker.stops.clear()
    with pytest.raises(ValueError):
        app.execute_mcp_tool(tool, args)


def _campaign_postings(case, *postings):
    """Replace the synthetic feed with signed fills relative to the frozen Stockholm day."""
    from copy import deepcopy
    from zoneinfo import ZoneInfo

    _, broker, args, prior = case
    day = datetime.fromisoformat(prior["campaign"]["baseline_at"]).astimezone(ZoneInfo("Europe/Stockholm")).date()
    template = broker.tx["transactions"][0]
    rows = []
    for sid, offset, delta in postings:
        row = deepcopy(template)
        row.update(transactionId=sid, type="BUY" if delta > 0 else "SELL",
                   tradeDate=(day + timedelta(days=offset)).isoformat(), status="SETTLED")
        row["volume"]["value"], row["amount"]["value"] = delta, -10 * delta
        rows.append(row)
    broker.tx["transactions"] = rows
    broker.stops.clear()
    broker.positions[0]["volume"]["value"] = prior["holding"] + sum(delta for _, _, delta in postings)
    args["execution_ids"] = [row["transactionId"] for row in rows]
    return rows


@pytest.mark.parametrize("deltas", [(2, 3), (-1, -2)])
def test_campaign_replay_new_baseline_day_group_requires_exact_parity(frozen_campaign_case, deltas):
    app, broker, args, prior = frozen_campaign_case
    tool = "avanza_position_strategy_reconcile_campaign"
    rows = _campaign_postings(frozen_campaign_case, ("first", 0, deltas[0]), ("second", 0, deltas[1]))
    broker.positions[0]["volume"]["value"] += 1
    with pytest.raises(ValueError, match="holding change"):
        app.execute_mcp_tool(tool, args)
    broker.positions[0]["volume"]["value"] -= 1
    preview = app.execute_mcp_tool(tool, args)
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert result["metadata_readback_confirmed"]
    assert result["position_strategy"]["campaign"] == prior["campaign"]
    assert result["remaining_sale_allowance_antal"] == 5 + min(0, sum(deltas))
    fills = result["verified_proof"]["fills"]
    assert [r["transaction_id"] for r in fills] == ["first", "second"]
    assert all(r["chronology_basis"] == f"COMPLETE_{rows[0]['type']}_INVENTORY_PARITY" for r in fills)
    with pytest.raises(ValueError, match="execution_ids"):
        app.execute_mcp_tool(tool, args)
    rows.append({**rows[0], "transactionId": "unexpected"})
    broker.positions[0]["volume"]["value"] += deltas[0]
    with pytest.raises(ValueError, match="Date-only"):
        app.execute_mcp_tool(tool, {**args, "execution_ids": ["unexpected"]})


def test_campaign_replay_new_checkpoint_day_buy_after_verified_baseline(frozen_campaign_case):
    from zoneinfo import ZoneInfo

    app, broker, args, _ = frozen_campaign_case
    tool = "avanza_position_strategy_reconcile_campaign"
    rows = _campaign_postings(frozen_campaign_case, ("earlier", 0, 16))
    preview = app.execute_mcp_tool(tool, args)
    saved = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    entry = saved["position_strategy"]
    assert entry["holding"] == 26
    stamp = datetime.fromisoformat(entry["campaign_inventory_verified_at"]).astimezone(ZoneInfo("Europe/Stockholm"))
    rows.append({**rows[0], "transactionId": "new", "tradeDate": stamp.date().isoformat(),
                 "volume": {**rows[0]["volume"], "value": 5}, "amount": {**rows[0]["amount"], "value": -50}})
    broker.positions[0]["volume"]["value"] = 31
    result = app.execute_mcp_tool(tool, {**args, "execution_ids": ["new"]})
    proof = result["verified_proof"]
    assert proof["fills"][0]["chronology_basis"] == "COMPLETE_BUY_INVENTORY_PARITY"
    assert proof["replayed_source_hashes"] == {"earlier": saved["verified_proof"]["fills"][0]["native_row_sha256"]}
    assert result["remaining_sale_allowance_antal"] == 5


@pytest.mark.parametrize("event", ["buy", "sell", "opposite", "drift", "overlap"])
def test_campaign_date_only_fill_on_legacy_review_window_end(frozen_campaign_case, position_lifecycle, event):
    app, broker, args, prior = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    # A legacy stop review has a native through-date but no capture timestamp.
    broker.stops.pop(0)
    template = broker.tx["transactions"][-1]
    broker.tx["transactions"] = []
    broker.positions[0]["volume"]["value"] = prior["holding"]
    review = app.verified_position_review(broker, {**scope, "orderbook_id": "book"}, prior, campaign_review=True)
    [legacy] = app.position_strategy_registry.register_many_existing([{
        **plan, "live_state": {**review["post_fingerprint"], "stock": "Synthetic"}, "verified_exposure_review": review,
    }], tenant_session_id=scope["tenant_session_id"], source="MCP_REVIEWED_CLEAN_SHEET")
    assert "campaign_inventory_verified_at" not in legacy
    assert legacy["exposure_review_history"][-1]["kind"] == "CAMPAIGN_EXPOSURE_ONLY"
    day = review["native_chronology"]["date_range"]["to"]
    delta = -1 if event == "sell" else 5
    row = {**template, "transactionId": "new", "tradeDate": day, "status": None, "type": "SELL" if delta < 0 else "BUY",
           "volume": {**template["volume"], "value": delta}, "amount": {**template["amount"], "value": -10 * delta}}
    broker.tx["transactions"] = [row]
    broker.positions[0]["volume"]["value"] += delta
    args["execution_ids"] = ["new"]
    tool = "avanza_position_strategy_reconcile_campaign"
    if event == "opposite":
        broker.tx["transactions"].append({**row, "type": "SELL", "transactionId": "opposite",
                                          "volume": {**row["volume"], "value": -1},
                                          "amount": {**row["amount"], "value": 10}})
        broker.positions[0]["volume"]["value"] -= 1
        args["execution_ids"].append("opposite")
        with pytest.raises(ValueError, match="single side"):
            app.execute_mcp_tool(tool, args)
    elif event == "drift":
        broker.positions[0]["volume"]["value"] -= 1
        with pytest.raises(ValueError, match="holding change"):
            app.execute_mcp_tool(tool, args)
    else:
        preview = app.execute_mcp_tool(tool, args)
        fill, = preview["verified_proof"]["fills"]
        assert fill["chronology_basis"] == f"COMPLETE_{row['type']}_INVENTORY_PARITY"
        assert preview["remaining_sale_allowance_antal"] == 5 + min(delta, 0)
        if event == "overlap":
            app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
            broker.tx["transactions"].append({**row, "transactionId": "additional"})
            broker.positions[0]["volume"]["value"] += delta
            with pytest.raises(ValueError, match="previously recorded IDs"):
                app.execute_mcp_tool(tool, {**args, "execution_ids": ["additional"]})


def test_campaign_mixed_day_split_sales_keep_native_ids_and_charges_on_replay(frozen_campaign_case):
    from avanza_mcp.core.position_strategy import evidence_digest

    app, broker, args, _ = frozen_campaign_case
    tool = "avanza_position_strategy_reconcile_campaign"
    rows = _campaign_postings(frozen_campaign_case, ("later", 2, 2), ("a-buy", 1, 1),
                              ("z-sell", 1, -2), ("b-sell", 1, -1))
    preview = app.execute_mcp_tool(tool, args)
    proof = preview["verified_proof"]
    assert proof["chronology_mode"] == "CONSERVATIVE_SAME_DAY_WORST_CASE"
    assert [r["transaction_id"] for r in proof["fills"]] == ["b-sell", "z-sell", "a-buy", "later"]
    rows.reverse()
    saved = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert saved["metadata_readback_confirmed"] and saved["remaining_sale_allowance_antal"] == 2
    sale, = saved["position_strategy"]["campaign_history"]
    assert sale["source_antal"] == 3 and sale["evidence_source_ids"] == ["b-sell", "z-sell"]
    hashes = {row["transactionId"]: evidence_digest(row) for row in rows}
    rows.append({**rows[-1], "transactionId": "next-buy", "tradeDate": proof["native_chronology"]["date_range"]["to"]})
    broker.positions[0]["volume"]["value"] += 2
    replay = app.execute_mcp_tool(tool, {**args, "execution_ids": ["next-buy"]})
    assert replay["verified_proof"]["replayed_source_hashes"] == hashes
    assert replay["remaining_sale_allowance_antal"] == 2
    assert replay["position_strategy"]["campaign_history"] == [sale]


def test_campaign_replay_mixed_day_charges_sales_once_without_recovery(frozen_campaign_case):
    from avanza_mcp.core.position_strategy import evidence_digest

    app, _, args, prior = frozen_campaign_case
    tool = "avanza_position_strategy_reconcile_campaign"
    rows = _campaign_postings(frozen_campaign_case, ("a-buy", 1, 3), ("z-sell", 1, -3))
    preview = app.execute_mcp_tool(tool, args)
    proof = preview["verified_proof"]
    assert proof["chronology_mode"] == "CONSERVATIVE_SAME_DAY_WORST_CASE"
    assert proof["conservative_days"] == [rows[0]["tradeDate"]]
    assert [(r["transaction_id"], r["native_row_sha256"]) for r in proof["fills"]] == [
        (r["transactionId"], evidence_digest(r)) for r in reversed(rows)]
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert result["metadata_readback_confirmed"] and result["remaining_sale_allowance_antal"] == 2
    entry = result["position_strategy"]
    assert entry["protection_classification"] == "REPAIR_REQUIRED" and entry["campaign"] == prior["campaign"]
    assert [sale["source_antal"] for sale in entry["campaign_history"]] == [3]
    with pytest.raises(ValueError, match="no new executions"):
        app.execute_mcp_tool(tool, {**args, "execution_ids": []})


@pytest.mark.parametrize(("postings", "drift", "error"), [
    ((("sale", 0, -2), ("buy", 0, 2)), 0, "Ambiguous native campaign"),
    ((("buy", 1, 6), ("sale", 1, -6)), 0, "frozen floor"),
    ((("earlier", 1, 4), ("buy", 2, 6), ("sale", 2, -6)), 0, "remaining allowance"),
    ((("buy", 1, 2), ("sale", 1, -2)), 1, "holding change"),
])
def test_campaign_replay_rejects_unsafe_date_only_groups(frozen_campaign_case, postings, drift, error):
    app, broker, args, prior = frozen_campaign_case
    _campaign_postings(frozen_campaign_case, *postings)
    broker.positions[0]["volume"]["value"] += drift
    with pytest.raises(ValueError, match=error):
        app.execute_mcp_tool("avanza_position_strategy_reconcile_campaign", args)
    assert app.position_strategy_registry.lookup("acc-1", "book") == prior


def test_mcp_reconcile_frozen_campaign_charges_round_trip_once(frozen_campaign_case):
    app, broker, args, prior = frozen_campaign_case
    tool = "avanza_position_strategy_reconcile_campaign"
    broker.stops.clear()
    del broker.tx["transactions"][1]  # SELL 2, then BUY 2; all fingerprint fields unchanged
    broker.positions[0]["volume"]["value"] = prior["holding"]
    args["execution_ids"] = ["posted-0", "posted-2"]
    preview = app.execute_mcp_tool(tool, args)
    proof = preview["verified_proof"]
    assert proof["pre_fingerprint"] == proof["post_fingerprint"]
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert result["metadata_readback_confirmed"] and result["remaining_sale_allowance_antal"] == 3
    entry = result["position_strategy"]
    assert entry["campaign_history"][-1]["source_transaction_id"] == "posted-0"
    assert entry["campaign_history"][-1]["source_antal"] == 2
    assert entry["campaign"] == prior["campaign"] and entry["protection_classification"] == "REPAIR_REQUIRED"
    with pytest.raises(ValueError, match="no new executions"):
        app.execute_mcp_tool(tool, {**args, "execution_ids": []})
    assert app.position_strategy_registry.lookup("acc-1", "book") == entry


@pytest.mark.parametrize(("side", "field"), [("BUY", "current_buy_stops"), ("SELL", "current_stops")])
def test_mcp_reconcile_frozen_campaign_same_volume_stop_replacement(frozen_campaign_case, side, field):
    app, broker, args, _ = frozen_campaign_case
    tool = "avanza_position_strategy_reconcile_campaign"
    first = app.execute_mcp_tool(tool, args)
    original = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": first["fingerprint"]})
    row = next(r for r in broker.stops if r["order"]["type"] == side)
    row["id"] = "replacement"
    scope = {k: args[k] for k in ("tenant_session_id", "account_id")}
    terms = original["verified_proof"][field][0]["reviewed_stop_record"]
    app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
        "stop_loss_id": row["id"], "order_book_id": "book", "side": side, "volume": terms["volume"],
        "strategy_intent": terms["strategy_intent"], "strategy_reason": terms["strategy_reason"]}]})
    audit = app.execute_mcp_tool("avanza_position_strategy_audit", {**scope, "orderbook_ids": ["book"]})
    assert audit["position_strategy"]["positions"][0]["position_strategy_mismatches"] == [f"active_{side.lower()}_rows"]
    assert audit["position_strategy"]["stop_exposure_drift_count"] == 1
    args = {**args, "execution_ids": []}
    preview = app.execute_mcp_tool(tool, args)
    proof = preview["verified_proof"]
    assert proof["pre_fingerprint"] == proof["post_fingerprint"] and not proof["fills"]
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    entry = result["position_strategy"]
    assert result["metadata_readback_confirmed"] and entry["campaign_history"] == original["position_strategy"]["campaign_history"]
    assert [step["proof"][field][0]["stop_loss_id"] for step in entry["exposure_review_history"]] == ["reviewed-" + side, "replacement"]
    audit = app.execute_mcp_tool("avanza_position_strategy_audit", {**scope, "orderbook_ids": ["book"]})
    assert not audit["position_strategy"]["positions"][0]["position_strategy_mismatches"]
    with pytest.raises(ValueError, match="no new executions"):
        app.execute_mcp_tool(tool, args)
    assert app.position_strategy_registry.lookup("acc-1", "book") == entry


def _later_campaign_fill(broker, sid, qty):
    from copy import deepcopy
    row = deepcopy(broker.tx["transactions"][0])
    row.update(transactionId=sid, type="SELL" if qty < 0 else "BUY", tradeDate=datetime.now(broker.timezone).isoformat())
    row["volume"]["value"], row["amount"]["value"] = qty, -10 * qty
    broker.tx["transactions"].append(row)


@pytest.mark.parametrize(("campaign_clock", "broker_day"), [
    ("2026-02-11T22:59:00+00:00", date(2026, 2, 11)),
    ("2026-02-11T23:01:00+00:00", date(2026, 2, 12)),
    ("2026-07-14T21:59:00+00:00", date(2026, 7, 14)),
    ("2026-07-14T22:01:00+00:00", date(2026, 7, 15)),
], indirect=["campaign_clock"], ids=["CET-before", "CET-after", "CEST-before", "CEST-after"])
def test_campaign_replay_uses_inclusive_stockholm_window(frozen_campaign_case, broker_day):
    app, broker, args, prior = frozen_campaign_case
    start = broker_day - timedelta(days=3)
    _later_campaign_fill(broker, "on-baseline-day", 1)
    baseline = datetime.fromisoformat(prior["campaign"]["baseline_at"]).astimezone(broker.timezone)
    broker.tx["transactions"][-1]["tradeDate"] = (baseline + timedelta(seconds=1)).isoformat()
    _later_campaign_fill(broker, "on-current-day", 1)
    broker.positions[0]["volume"]["value"] += 2
    for extra_day in (start - timedelta(days=1), broker_day + timedelta(days=1)):
        broker.tx["transactions"].append({
            **broker.tx["transactions"][0], "transactionId": f"outside-{extra_day}", "tradeDate": extra_day.isoformat(),
        })
    ids = ["on-baseline-day", *args["execution_ids"], "on-current-day"]
    result = app.execute_mcp_tool("avanza_position_strategy_reconcile_campaign", {**args, "execution_ids": ids})
    proof = result["verified_proof"]
    assert proof["native_chronology"]["date_range"] == {"from": start.isoformat(), "to": broker_day.isoformat()}
    assert [row["transaction_id"] for row in proof["fills"]] == ids
    assert date.fromisoformat(proof["fills"][-1]["executed_at"][:10]) == broker_day


def test_campaign_replay_rejects_broker_row_outside_acknowledged_window(frozen_campaign_case):
    app, broker, args, _ = frozen_campaign_case
    original = broker.get_transactions_details

    def misfiltered_history(**query):
        response = original(**query)
        stale_day = query["transactions_from"] - timedelta(days=1)
        response["transactions"].append({
            **response["transactions"][0], "transactionId": "unexpected-old-fill", "tradeDate": stale_day.isoformat(),
        })
        response["transactionsAfterFiltering"] += 1  # Count agrees; the row still violates the echoed filter.
        return response

    broker.get_transactions_details = misfiltered_history
    before = app.position_strategy_registry.path.read_bytes()
    with pytest.raises(ValueError, match="execution outside the complete native window"):
        app.execute_mcp_tool("avanza_position_strategy_reconcile_campaign", args)
    assert app.position_strategy_registry.path.read_bytes() == before


@pytest.mark.parametrize(("status", "conflict"), [("ERROR", "currency"), ("FAILED", "validity")])
def test_campaign_audit_reports_malformed_failed_stop(frozen_campaign_case, position_lifecycle, status, conflict):
    from copy import deepcopy
    app, broker, args, _ = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    reconcile = "avanza_position_strategy_reconcile_campaign"
    token = app.execute_mcp_tool(reconcile, args)["fingerprint"]
    app.execute_mcp_tool(reconcile, {**args, "confirm": True, "expected_fingerprint": token})
    app.execute_mcp_tool("avanza_position_strategy_register_batch", {**scope, "confirm": True, "items": [{
        **plan, "holding": 9, "active_buy_volume": 1, "active_buy_count": 1, "active_sell_volume": 1, "active_sell_count": 1,
        "protection_classification": "CALIBRATED_STOP_PROFIT_LADDER", "protection_target_antal": 1, "retained_core_antal": 8}]})
    tool = "avanza_position_strategy_audit"
    assert app.execute_mcp_tool(tool, scope)["complete"]
    failed = deepcopy(broker.stops[0])
    failed.update(id="malformed-failed-stop", status=status)
    if conflict == "currency":
        failed["currency"], failed["orderbook"]["currency"] = "SEK", "USD"
    else:
        failed["order"].update(validDays=1, valid_days=2)
    broker.stops.append(failed)
    audit = app.execute_mcp_tool(tool, scope)
    assert audit["stop_error_count"] == 1
    assert [(r["stop_loss_id"], r["status"]) for r in audit["stop_errors"]] == [(failed["id"], status)]
    assert not audit["complete"] and not audit["governance_complete"]


@pytest.mark.parametrize("campaign_clock", ["2026-12-11T23:51:00+00:00"], indirect=True)
@pytest.mark.parametrize("event", ["skipped_pair", "preserve_stops", "validity_alias", "currency_alias", "cash_reuse"])
def test_campaign_reconciliation_ordinary_review_continuity(frozen_campaign_case, position_lifecycle, event):
    app, broker, args, _ = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    tool = "avanza_position_strategy_reconcile_campaign"
    register = "avanza_position_strategy_register_batch"
    if event == "cash_reuse":
        day = broker.tx["transactions"][0]["tradeDate"][:10]
        cash = {**_campaign_cash_withdrawal_fixture(), "tradeDate": day, "date": day + "T00:00:00", "onCreditAccount": False}
        broker.tx["transactions"].append(cash)
    preview = app.execute_mcp_tool(tool, args)
    original = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    if event == "validity_alias":
        broker.stops[0]["order"].update(validDays=1, valid_days=2)
        with pytest.raises(ValueError, match="order validity"):
            app.execute_mcp_tool("avanza_position_strategy_audit", {**scope, "orderbook_ids": ["book"]})
        return
    if event == "currency_alias":
        broker.stops[0]["currency"] = "SEK"
        broker.stops[0]["orderbook"]["currency"] = "USD"
        with pytest.raises(ValueError, match="stop currency"):
            app.execute_mcp_tool("avanza_position_strategy_audit", {**scope, "orderbook_ids": ["book"]})
        return
    if event == "skipped_pair":
        _later_campaign_fill(broker, "unrecorded-sale", -1)
        _later_campaign_fill(broker, "unrecorded-buy", 1)
    item = {**plan, "thesis": "Metadata only", "holding": 9, "active_buy_volume": 1, "active_buy_count": 1,
            "active_sell_volume": 1, "active_sell_count": 1}
    app.execute_mcp_tool(register, {**scope, "confirm": True, "items": [item]})
    if event == "cash_reuse":
        broker.tx["transactions"].remove(cash)
    _later_campaign_fill(broker, cash["transactionId"] if event == "cash_reuse" else "fresh-buy", 1)
    broker.positions[0]["volume"]["value"] += 1
    update = {**scope, "confirm": True, "items": [{**item, "holding": 10}]}
    if event == "cash_reuse":
        before = app.position_strategy_registry.path.read_bytes()
        with pytest.raises(ValueError, match="cash.*execution"):
            app.execute_mcp_tool(register, update)
        assert app.position_strategy_registry.path.read_bytes() == before
        return
    if event == "skipped_pair":
        with pytest.raises(ValueError, match="accepts no SELL"):
            app.execute_mcp_tool(register, update)
        check = app.execute_mcp_tool(tool, {**args, "execution_ids": ["unrecorded-sale", "unrecorded-buy", "fresh-buy"]})
        assert check["remaining_sale_allowance_antal"] == original["remaining_sale_allowance_antal"] - 1
        return
    assert app.execute_mcp_tool(register, update)["non_sale_refresh_readback_confirmed"]
    broker.stops[0]["id"] = "new-same-volume"
    audit = app.execute_mcp_tool("avanza_position_strategy_audit", {**scope, "orderbook_ids": ["book"]})["position_strategy"]
    assert audit["positions"][0]["position_strategy_mismatches"] == ["active_buy_rows"]
    assert audit["stop_exposure_drift_count"] == 1


@pytest.mark.parametrize("ordinary", [True, False])
def test_campaign_checkpoint_does_not_skip_fill_after_native_read(frozen_campaign_case, position_lifecycle, ordinary):
    from copy import deepcopy
    app, broker, args, _ = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    tool = "avanza_position_strategy_reconcile_campaign"
    if ordinary:
        broker.tx["transactions"] = [broker.tx["transactions"][-1]]
        broker.positions[0]["volume"]["value"] = 12
        call = "avanza_position_strategy_register_batch"
        request = {**scope, "confirm": True, "items": [{**plan, "holding": 12, "active_buy_volume": 1, "active_buy_count": 1,
                                                        "active_sell_volume": 1, "active_sell_count": 1}]}
    else:
        call = tool
        request = {**args, "confirm": True, "expected_fingerprint": app.execute_mcp_tool(tool, args)["fingerprint"]}
    original = broker.get_transactions_details
    def observe_then_fill(**query):
        bound = deepcopy(original(**query))
        broker.get_transactions_details = original
        _later_campaign_fill(broker, "after-read-sell", -1)
        _later_campaign_fill(broker, "after-read-buy", 1)
        return bound
    broker.get_transactions_details = observe_then_fill
    committed = app.execute_mcp_tool(call, request)
    assert committed["registry_write_committed"]
    assert not committed["non_sale_refresh_readback_confirmed" if ordinary else "metadata_readback_confirmed"]
    second = {**args, "execution_ids": ["after-read-sell", "after-read-buy"]}
    token = app.execute_mcp_tool(tool, second)["fingerprint"]
    result = app.execute_mcp_tool(tool, {**second, "confirm": True, "expected_fingerprint": token})
    assert result["metadata_readback_confirmed"] and result["remaining_sale_allowance_antal"] == (4 if ordinary else 1)


def test_campaign_reconciliation_cannot_reuse_cash_outside_replay_window(frozen_campaign_case):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import _campaign_replay, _digest
    app, _, args, prior = frozen_campaign_case
    scope = {k: args[k] for k in ("account_id", "orderbook_id", "tenant_session_id")}
    receipt = app.execute_mcp_tool("avanza_position_strategy_reconcile_campaign", args)
    proof = receipt["verified_proof"]
    old = deepcopy(prior)
    old["exposure_review_history"] = [{"kind": "NO_SELL_REFRESH", "proof": {"fills": [], "native_chronology": {
        "date_range": {"from": "2021-01-01", "to": "2021-01-02"}, "excluded_cash_hashes": {"posted-0": "a" * 64}}}}]
    proof["prior_plan_sha256"] = _digest(old)
    candidate = {"protection_classification": "REPAIR_REQUIRED", "live_state": proof["post_fingerprint"]}
    with pytest.raises(ValueError, match="cash.*execution"):
        _campaign_replay(old, scope, candidate, proof, args["execution_ids"])


def test_campaign_reconciliation_metadata_review_does_not_skip_round_trip(frozen_campaign_case, position_lifecycle):
    from copy import deepcopy

    app, broker, args, _ = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    tool = "avanza_position_strategy_reconcile_campaign"
    token = app.execute_mcp_tool(tool, args)["fingerprint"]
    first = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
    for i, qty in enumerate((-1, 1)):
        row = deepcopy(broker.tx["transactions"][0])
        row.update(transactionId=f"later-{i}", type="SELL" if qty < 0 else "BUY",
                   tradeDate=datetime.now(timezone.utc).isoformat())
        row["volume"]["value"], row["amount"]["value"] = qty, -10 * qty
        broker.tx["transactions"].append(row)
    app.execute_mcp_tool("avanza_position_strategy_register_batch", {**scope, "confirm": True, "items": [{
        **plan, "thesis": "Metadata review only.", "holding": 9,
        "active_buy_volume": 1, "active_buy_count": 1, "active_sell_volume": 1, "active_sell_count": 1}]})
    args = {**args, "execution_ids": ["later-0", "later-1"]}
    token = app.execute_mcp_tool(tool, args)["fingerprint"]
    second = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
    assert second["metadata_readback_confirmed"]
    assert second["remaining_sale_allowance_antal"] == first["remaining_sale_allowance_antal"] - 1
    assert [s["source_antal"] for s in second["position_strategy"]["campaign_history"]] == [3, 1]


@pytest.mark.parametrize("campaign_clock", ["2026-12-11T23:51:00+00:00"], indirect=True)
@pytest.mark.parametrize("case", ["unchanged", "currency", "validity"])
def test_campaign_sell_transition_preserves_surviving_terms(frozen_campaign_case, position_lifecycle, case):
    from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint
    app, broker, args, _ = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    tool = "avanza_position_strategy_reconcile_campaign"
    preview = app.execute_mcp_tool(tool, args)
    prior = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})["position_strategy"]
    _later_campaign_fill(broker, "later-sale", -1)
    broker.positions[0]["volume"]["value"] -= 1
    sell = next(r for r in broker.stops if r["order"]["type"] == "SELL")
    if case == "currency":
        sell["orderbook"]["currency"] = "USD"
    elif case == "validity":
        sell["order"]["validDays"] = 2
    pre = position_strategy_live_fingerprint(prior)
    post = {**pre, "holding": 8}
    transition = {"transition_id": "later-step", "source_transaction_id": "later-sale",
                  "source_transaction_at": broker.tx["transactions"][-1]["tradeDate"], "source_antal": 1,
                  "stop_terminal_cause": "UNKNOWN", "evidence_source_ids": ["later-sale"],
                  "pre_fingerprint": pre, "post_fingerprint": post}
    update = {**scope, "confirm": True, "items": [{**plan, **post, "campaign_transition": transition}]}
    if case != "unchanged":
        with pytest.raises(ValueError, match="surviving SELL"):
            app.execute_mcp_tool("avanza_position_strategy_register_batch", update)
        assert app.position_strategy_registry.lookup("acc-1", "book") == prior
        return
    result = app.execute_mcp_tool("avanza_position_strategy_register_batch", update)
    assert result["campaign_transition_readback_confirmed"]
    saved = app.position_strategy_registry.lookup("acc-1", "book")
    assert [r["source_antal"] for r in saved["campaign_history"]] == [3, 1]


@pytest.mark.parametrize("change", ["currency", "validity"])
def test_campaign_sell_after_mixed_completion_rejects_amended_survivor(repaired_mixed_position, position_lifecycle, change):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint
    app, broker, completion, _ = repaired_mixed_position
    _, _, scope, plan, _ = position_lifecycle
    complete = "avanza_position_strategy_complete_pending"
    token = app.execute_mcp_tool(complete, completion)["fingerprint"]
    app.execute_mcp_tool(complete, {**completion, "confirm": True, "expected_fingerprint": token})
    baseline = "avanza_position_campaign_baseline_register"
    req = {**scope, "items": [{"orderbook_id": "book", "frozen_core_floor_pct": 0.5, "approval_source_id": "approval"}]}
    token = app.execute_mcp_tool(baseline, req)["fingerprint"]
    app.execute_mcp_tool(baseline, {**req, "confirm": True, "expected_fingerprint": token})
    prior = app.position_strategy_registry.lookup("acc-1", "book")
    sold = broker.stops.pop(0)["order"]["volume"]
    survivor = broker.stops[0]
    if change == "currency":
        survivor["orderbook"]["currency"] = "EUR"
    else:
        survivor["order"]["validDays"] = 2
    fill = deepcopy(next(r for r in broker.tx["transactions"] if r.get("type") == "SELL"))
    fill.update(id="new-posted-sale", tradeDate=datetime.now(timezone.utc).isoformat())
    fill["volume"]["value"], fill["amount"]["value"] = -sold, 10 * sold
    broker.tx["transactions"] = [fill]
    broker.positions[0]["volume"]["value"] -= sold
    pre = position_strategy_live_fingerprint(prior)
    post = {**pre, "holding": pre["holding"] - sold, "active_sell_count": 1, "active_sell_volume": survivor["order"]["volume"]}
    transition = {"transition_id": "sale", "source_transaction_id": fill["id"], "source_transaction_at": fill["tradeDate"],
                  "source_antal": sold, "stop_terminal_cause": "UNKNOWN", "evidence_source_ids": [fill["id"]],
                  "pre_fingerprint": pre, "post_fingerprint": post}
    with pytest.raises(ValueError, match="surviving SELL"):
        app.execute_mcp_tool("avanza_position_strategy_register_batch", {**scope, "confirm": True, "items": [{
            **plan, **post, "campaign_transition": transition}]})
    assert app.position_strategy_registry.lookup("acc-1", "book") == prior


@pytest.mark.parametrize("case", ["valid", "stale_confirmation", "hidden_round_trip", "changed_sale_stop", "partial_order",
                                  "ambiguous_order", "different_volume", "two_orders", "new_execution",
                                  "unrecognized_execution", "conflicting_currency", "monetary_volume", "monetary_filled",
                                  "monetary_remaining", "nested_orderbook", "nested_orderBook", "native_share_volume"])
def test_campaign_reconciliation_legacy_open_buy_migration(frozen_campaign_case, position_lifecycle, case):
    app, broker, args, prior = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    # Create an authentic native BUY-only review in the legacy format, which
    # has a bounded history but no independently recorded capture clock.
    broker.stops.pop(0)
    broker.tx["transactions"] = [broker.tx["transactions"][-1]]
    broker.positions[0]["volume"]["value"] = 12
    exact = {**scope, "orderbook_id": "book"}
    proof = app.verified_position_review(broker, exact, prior, campaign_review=True)
    if case == "valid":
        # A legacy receipt committed the broker fingerprint, but not child-order
        # validity or currency. Never manufacture those terms retrospectively.
        proof["current_stops"][0].pop("native_execution_terms")
        proof["current_stops"][0].pop("native_row_sha256")
    [legacy] = app.position_strategy_registry.register_many_existing([{
        **plan, "live_state": {**proof["post_fingerprint"], "stock": "Synthetic"}, "verified_exposure_review": proof,
    }], tenant_session_id=scope["tenant_session_id"], source="MCP_REVIEWED_CLEAN_SHEET")
    assert "campaign_inventory_verified_at" not in legacy
    order = {"orderId": "regular-buy", "accountId": "acc-1", "orderBookId": "book", "side": "BUY", "status": "OPEN",
             "volume": 2, "price": 41, "validUntil": (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()}
    broker.orders["orders"] = [order]
    if case == "hidden_round_trip":
        _later_campaign_fill(broker, "extra-sell", -1)
        _later_campaign_fill(broker, "extra-buy", 1)
    elif case == "changed_sale_stop":
        broker.stops[0]["order"]["validDays"] = 2
    elif case == "partial_order":
        order["filledVolume"] = 1
    elif case == "ambiguous_order":
        order["orderType"] = "SELL"
    elif case == "unrecognized_execution":
        order["executions"] = [{"volume": 1}]
    elif case == "conflicting_currency":
        order.update(currency="SEK", price={"value": 41, "unit": "USD", "unitType": "MONETARY"})
    elif case.startswith("monetary_"):
        key = {"monetary_volume": "volume", "monetary_filled": "filledVolume", "monetary_remaining": "remainingVolume"}[case]
        order[key] = {"value": 0 if key == "filledVolume" else 2, "unit": "SEK"}
    elif case.startswith("nested_"):
        order["instrument"] = {case.removeprefix("nested_"): {"id": order.pop("orderBookId"), "currency": "SEK"}}
        order["price"] = {"value": 41, "unit": "USD", "unitType": "MONETARY"}
    elif case == "native_share_volume":
        order.update(volume={"value": 2, "unit": "st"}, remainingVolume={"value": 2, "unit": "", "unitType": "UNITLESS"})
        order["instrument"] = {"orderBook": {"id": order.pop("orderBookId"), "currency": "SEK"}}
    elif case == "different_volume":
        order["remainingVolume"] = 1
    elif case == "two_orders":
        broker.orders["orders"].append({**order, "orderId": "also-open"})
    elif case == "new_execution":
        _later_campaign_fill(broker, "additional-buy", 1)
        broker.positions[0]["volume"]["value"] += 1
    tool = "avanza_position_strategy_reconcile_campaign"
    args = {**args, "execution_ids": ["additional-buy"] if case == "new_execution" else []}
    if case not in {"valid", "stale_confirmation", "native_share_volume"}:
        reason = "share" if case.startswith("monetary_") else "currency" if case.startswith("nested_") else None
        with pytest.raises(ValueError, match=reason):
            app.execute_mcp_tool(tool, args)
        assert app.position_strategy_registry.lookup("acc-1", "book") == legacy
        return
    token = app.execute_mcp_tool(tool, args)["fingerprint"]
    confirmation = {**args, "confirm": True, "expected_fingerprint": token}
    if case == "stale_confirmation":
        order["price"] += 1
        with pytest.raises(ValueError, match="fingerprint"):
            app.execute_mcp_tool(tool, confirmation)
        assert app.position_strategy_registry.lookup("acc-1", "book") == legacy
        return
    result = app.execute_mcp_tool(tool, confirmation)
    assert result["metadata_readback_confirmed"] and not result["trade_authority"]
    saved = result["position_strategy"]
    assert saved["campaign"] == legacy["campaign"] and saved["campaign_history"] == legacy["campaign_history"]
    assert saved["holding"] == 12 and (saved["open_buy_count"], saved["open_buy_volume"]) == (1, 2)
    receipt = saved["exposure_review_history"][-1]["proof"]
    assert receipt["fills"] == [] and set(receipt["replayed_source_hashes"]) == {"posted-2"}
    assert [r["order_id"] for r in receipt["current_orders"]] == ["regular-buy"]
    if case == "native_share_volume":
        assert receipt["current_orders"][0]["currency"] == "SEK"
    assert saved["protection_classification"] == "REPAIR_REQUIRED"
    if case == "valid":
        def audit():
            return app.execute_mcp_tool("avanza_position_strategy_audit", {**scope, "orderbook_ids": ["book"]})["position_strategy"]

        unchanged = audit()
        assert unchanged["positions"][0]["position_strategy_status"] == "RECORDED"
        assert unchanged["positions"][0]["position_strategy_mismatches"] == []
        assert unchanged["open_order_drift_count"] == 0
        for field, replacement in (("orderId", "replacement-buy"), ("price", 42),
                                   ("validUntil", (date.fromisoformat(order["validUntil"]) + timedelta(days=1)).isoformat())):
            broker.orders["orders"] = [{**order, field: replacement}]
            changed = audit()
            assert changed["positions"][0]["position_strategy_status"] == "STALE_MISMATCH", field
            assert changed["positions"][0]["position_strategy_mismatches"] == ["open_order_rows"], field
            assert changed["open_order_drift_count"] == 1, field
        assert app.position_strategy_registry.lookup("acc-1", "book") == saved


@pytest.mark.parametrize("when", ["before_sale", "after_sale_before_record", "after_record"])
def test_campaign_reconciliation_legacy_singular_sale_boundary(frozen_campaign_case, position_lifecycle, when):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint

    app, broker, args, prior = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    registry = app.position_strategy_registry
    broker.stops.clear()
    sale = broker.tx["transactions"][0]
    broker.tx["transactions"] = [sale]
    broker.positions[0]["volume"]["value"] = 8
    pre = position_strategy_live_fingerprint(prior)
    post = {**pre, "holding": 8}
    transition = {"transition_id": "legacy-singular", "source_transaction_id": sale["transactionId"],
                  "source_transaction_at": sale["tradeDate"], "source_antal": 2, "stop_terminal_cause": "UNKNOWN",
                  "pre_fingerprint": pre, "post_fingerprint": post, "evidence_source_ids": [sale["transactionId"]]}
    # Older singular registrations stored ID/date/Antal but not a native capture clock.
    verified = app.verified_campaign_sell_source(broker, account_id="acc-1", orderbook_id="book",
                                                transition=transition, prior_entry=prior)
    [legacy] = registry.register_many_existing([{
        **plan, "live_state": {**post, "stock": "Synthetic"}, "campaign_transition": transition,
        "verified_sell_source": verified,
    }], tenant_session_id=scope["tenant_session_id"], source="MCP_REVIEWED_CLEAN_SHEET")
    assert "verified_sell_sources" not in legacy["campaign_history"][-1]
    assert "campaign_inventory_verified_at" not in legacy
    if when == "after_record":
        first = datetime.now(timezone.utc)
    else:
        first = datetime.fromisoformat(sale["tradeDate"]) + timedelta(minutes=-2 if when == "before_sale" else 2)
    for i, qty in enumerate((-1, 1)):
        row = deepcopy(sale)
        row.update(transactionId=f"pair-{i}", type="SELL" if qty < 0 else "BUY",
                   tradeDate=(first + timedelta(microseconds=i)).isoformat())
        row["volume"]["value"], row["amount"]["value"] = qty, -qty * 10
        broker.tx["transactions"].append(row)
    args = {**args, "execution_ids": ["pair-0", "pair-1"]}
    tool = "avanza_position_strategy_reconcile_campaign"
    if when != "after_record":
        with pytest.raises(ValueError, match="unambiguously follow"):
            app.execute_mcp_tool(tool, args)
        assert registry.lookup("acc-1", "book") == legacy
        return
    # A subsequent metadata-only review cannot move the upper bound we already have.
    app.execute_mcp_tool("avanza_position_strategy_register_batch", {**scope, "confirm": True, "items": [{
        **plan, "holding": 8, "thesis": "Metadata edit after the independently observed pair."}]})
    preview = app.execute_mcp_tool(tool, args)
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert result["metadata_readback_confirmed"] and result["remaining_sale_allowance_antal"] == 2
    assert [r["source_antal"] for r in result["position_strategy"]["campaign_history"]] == [2, 1]


@pytest.mark.parametrize("event", ["anchor_buy", "anchor_split_sell", "unknown_anchor_id", "changed_anchor_hash",
                                   "changed_cash", "missing_cash"])
def test_campaign_reconciliation_replays_older_native_review(frozen_campaign_case, position_lifecycle, event):
    from copy import deepcopy
    from zoneinfo import ZoneInfo
    from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint

    app, broker, args, prior = frozen_campaign_case
    _, _, scope, plan, _ = position_lifecycle
    tool = "avanza_position_strategy_reconcile_campaign"
    baseline = datetime.fromisoformat(prior["campaign"]["baseline_at"]).astimezone(ZoneInfo("Europe/Stockholm")).date()
    day = baseline.isoformat() if "cash" not in event else (baseline + timedelta(days=1)).isoformat()
    cash = {**_campaign_cash_withdrawal_fixture(), "tradeDate": day, "date": day + "T00:00:00", "onCreditAccount": False}
    buy = broker.tx["transactions"][-1]
    buy["tradeDate"] = day
    old_stops, broker.stops = broker.stops, []
    post = {**plan, "holding": 12}
    if event == "anchor_split_sell":
        rows = broker.tx["transactions"][:2]
        for r in rows:
            r["tradeDate"] = day
        broker.tx["transactions"] = [*rows, cash]
        pre = position_strategy_live_fingerprint(prior)
        parts = [{"source_transaction_id": r["transactionId"], "source_transaction_at": day,
                  "source_antal": -r["volume"]["value"]} for r in rows]
        post.update(holding=7, campaign_transition={"transition_id": "initial-split", "source_antal": 3,
                    "source_transactions": parts, "pre_fingerprint": pre, "post_fingerprint": {**pre, "holding": 7},
                    "stop_terminal_cause": "UNKNOWN", "evidence_source_ids": [r["transactionId"] for r in rows]})
    else:
        broker.tx["transactions"] = [buy, cash]
    broker.positions[0]["volume"]["value"] = post["holding"]
    app.execute_mcp_tool("avanza_position_strategy_register_batch", {**scope, "confirm": True, "items": [post]})
    broker.stops = old_stops
    args = {**args, "execution_ids": []}
    if event == "unknown_anchor_id":
        broker.tx["transactions"].append({**deepcopy(buy), "transactionId": "unproved"})
    elif event == "changed_anchor_hash":
        buy["priceInTransactionCurrency"]["value"] += 1
    elif event == "changed_cash":
        cash["amount"]["value"] -= 1
    elif event == "missing_cash":
        broker.tx["transactions"].remove(cash)
    if event not in {"anchor_buy", "anchor_split_sell"}:
        with pytest.raises(ValueError, match="cash posting" if "cash" in event else "Date-only"):
            app.execute_mcp_tool(tool, args)
        return
    check = app.execute_mcp_tool(tool, args)
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": check["fingerprint"]})
    assert result["metadata_readback_confirmed"] and result["verified_proof"]["fills"] == []
    expected_ids = {"posted-2"} if event == "anchor_buy" else {"posted-0", "posted-1"}
    assert set(result["verified_proof"]["replayed_source_hashes"]) == expected_ids
    assert result["remaining_sale_allowance_antal"] == (5 if event == "anchor_buy" else 2)


def test_campaign_reconciliation_rejects_timestamp_only_stop_refresh(frozen_campaign_case, monkeypatch):
    app, _, args, _ = frozen_campaign_case
    tool = "avanza_position_strategy_reconcile_campaign"
    token = app.execute_mcp_tool(tool, args)["fingerprint"]
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
    scope = {k: args[k] for k in ("account_id", "tenant_session_id")}
    terms = result["verified_proof"]["current_buy_stops"][0]["reviewed_stop_record"]
    stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    monkeypatch.setattr("avanza_mcp.stoploss_strategy_registry._utc_timestamp", lambda: stamp)
    app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
        "stop_loss_id": terms["stop_loss_id"], "order_book_id": "book", "side": "BUY", "volume": terms["volume"],
        "strategy_intent": terms["strategy_intent"], "strategy_reason": terms["strategy_reason"]}]})
    assert app.stoploss_strategy_registry.lookup("acc-1", terms["stop_loss_id"])["updated_at"] != terms["updated_at"]
    with pytest.raises(ValueError, match="no new executions"):
        app.execute_mcp_tool(tool, {**args, "execution_ids": []})
    assert app.position_strategy_registry.lookup("acc-1", "book") == result["position_strategy"]


def test_mcp_reconcile_frozen_campaign_detects_changed_readback(frozen_campaign_case):
    app, broker, args, _ = frozen_campaign_case
    tool = "avanza_position_strategy_reconcile_campaign"
    preview = app.execute_mcp_tool(tool, args)
    original = broker.get_transactions_details
    calls = 0

    def native_history(**query):
        nonlocal calls
        calls += 1
        if calls == 2:
            broker.tx["transactions"][0]["priceInTransactionCurrency"]["value"] += 1
        return original(**query)

    broker.get_transactions_details = native_history
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert result["registry_write_committed"] and result["registry_readback_confirmed"]
    assert not result["metadata_readback_confirmed"] and not result["broker_evidence_confirmed"]
    assert result["position_strategy"]["protection_classification"] == "REPAIR_REQUIRED"


@pytest.mark.parametrize(("change", "reason"), [
    ("duplicate", "Duplicate native source"), ("omitted", "execution_ids"), ("allowance", "remaining allowance"),
    ("floor", "frozen floor"), ("unbooked", "durable transaction ID"), ("metadata", "durable reviewed fingerprint"),
    ("ambiguous_order", "Ambiguous native campaign BUY/SELL"), ("open_order", "zero native regular"),
    ("synthetic_proof", "caller-supplied native proofs"), ("net_zero_omission", "execution_ids"),
])
def test_mcp_reconcile_frozen_campaign_rejects_unsafe_replay(frozen_campaign_case, change, reason):
    app, broker, args, prior = frozen_campaign_case
    rows = broker.tx["transactions"]
    if change == "duplicate":
        rows[0]["transactionId"] = rows[1]["transactionId"]
    elif change == "omitted":
        args["execution_ids"].pop()
    elif change == "allowance":
        # Gross 5 SOLD + 1 still exposed exceeds 5, although net sale is only 3.
        rows[0]["volume"]["value"], rows[0]["amount"]["value"] = -4, 40
        broker.positions[0]["volume"]["value"] = 7
    elif change == "floor":
        rows[0]["volume"]["value"], rows[0]["amount"]["value"] = -5, 50
        broker.positions[0]["volume"]["value"] = 6
    elif change == "unbooked":
        rows[0]["intraday"] = True
    elif change == "metadata":
        broker.stops[0]["order"]["price"] += 1
    elif change == "ambiguous_order":
        # Mixed timestamp precision cannot prove order or use the all-date-only bound.
        day = rows[0]["tradeDate"][:10]
        rows[0]["tradeDate"] = day
        rows[2]["tradeDate"] = day + "T12:00:00+01:00"
    elif change == "open_order":
        broker.orders["orders"] = [{"id": "regular", "accountId": "acc-1", "orderBookId": "book",
                                    "side": "BUY", "volume": 1, "status": "OPEN"}]
    elif change == "synthetic_proof":
        args["pre_fingerprint"] = prior
    else:
        rows[:] = rows[1:2]  # remove offsetting SELL2 + BUY2; net holding still matches
    with pytest.raises(ValueError, match=reason):
        app.execute_mcp_tool("avanza_position_strategy_reconcile_campaign", args)
    assert app.position_strategy_registry.lookup("acc-1", "book") == prior


@pytest.mark.parametrize("mixed_pending_case", [True, False], indirect=True, ids=["reviewed-absent", "undocumented-manual"])
def test_mcp_reconcile_pending_mixed_native_history(mixed_pending_case):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry

    app, broker, args, prior = mixed_pending_case
    broker_before = deepcopy((broker.positions, broker.stops, broker.orders, broker.tx))
    tool = "avanza_position_strategy_reconcile_pending"
    app.mcp_write_enabled = False
    preview = app.execute_mcp_tool(tool, args)
    proof = preview["verified_proof"]
    assert preview["dry_run"] and not preview["recorded"]
    assert preview["pending_sell_gap_antal"] == 3 and not preview["governance_complete"]
    assert preview["prior_plan"] == prior and app.position_strategy_registry.lookup("acc-1", "book") == prior
    assert {(f["side"], f["signed_antal"], f["signed_amount"]) for f in proof["fills"]} == {("BUY", 6, -60), ("SELL", -4, 40)}
    assert all(f["executed_at"] == broker.tx["transactions"][0]["tradeDate"] for f in proof["fills"])
    assert proof["excluded_cash_source_ids"] == [f"cash-{i}" for i in range(4)]
    assert [r["stop_loss_id"] for r in proof["current_stops"]] == ["residual"]
    assert proof["intermediate_stop_lifecycle"] == "UNKNOWN"
    if "absent_stop_ids" in args:
        assert [(r["stop_loss_id"], r["terminal_cause"], r["observation"]) for r in proof["absent_stops"]] == [
            ("lapsed", "UNKNOWN", "ABSENT_AFTER_RECORDED_VALIDITY"),
        ]
    else:
        assert not proof["absent_stops"]
    confirmed = {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]}
    with pytest.raises(PermissionError):
        app.execute_mcp_tool(tool, confirmed)
    app.mcp_write_enabled = True
    with pytest.raises(ValueError, match="fingerprint"):
        app.execute_mcp_tool(tool, {**args, "confirm": True})
    result = app.execute_mcp_tool(tool, confirmed)
    assert result["recorded"] and result["metadata_readback_confirmed"] and result["broker_evidence_confirmed"]
    assert not result["broker_mutation"] and not result["trade_authority"] and not result["governance_complete"]
    saved = PositionStrategyRegistry(app.position_strategy_registry.path).lookup("acc-1", "book")
    assert (saved["holding"], saved["active_sell_volume"], saved["pending_protection"]["target_sell_antal"]) == (12, 2, 5)
    assert saved["protection_classification"] == "REPAIR_REQUIRED"
    assert saved["mixed_reconciliation_history"][0]["prior_plan"] == prior
    assert saved["mixed_reconciliation_history"][0]["verified_proof"] == proof
    assert (broker.positions, broker.stops, broker.orders, broker.tx) == broker_before


@pytest.mark.parametrize("with_credit_account", [False, True])
def test_mcp_reconcile_pending_accepts_non_exposure_portfolio_metadata(mixed_pending_case, with_credit_account):
    app, broker, args, _ = mixed_pending_case
    amount = {"value": 55, "unit": "SEK", "unitType": "MONETARY", "decimalPrecision": 2}
    broker.get_accounts_positions = lambda: {
        "withCreditAccount": with_credit_account,
        "withOrderbook": broker.positions,
        "withoutOrderbook": [{"account": {"id": "different-account"}, "instrument": {"orderbook": None}}],
        "cashPositions": [{"id": "synthetic-cash", "account": {"id": "acc-1"}, "totalBalance": amount}],
        "displayCurrency": "SEK", "totalMarketValue": amount,
        "metadata": {"requestId": "synthetic-request", "schemaVersion": "1.2"},
    }
    preview = app.execute_mcp_tool("avanza_position_strategy_reconcile_pending", args)
    assert preview["dry_run"] and not preview["registry_write_committed"]
    assert preview["verified_proof"]["post_fingerprint"]["holding"] == args["pending_protection"]["target_sell_antal"] + args["pending_protection"]["retained_core_antal"]
    assert preview["pending_sell_gap_antal"] == 3


@pytest.mark.parametrize(("extension", "missing", "diagnostic"), [
    ({}, "withoutOrderbook", "missing required holding collection (field=withoutOrderbook"),
    ({"withCreditAccount": True}, "withoutOrderbook", "missing required holding collection (field=withoutOrderbook"),
    ({"withCreditAccount": False}, "withOrderbook", "missing required holding collection (field=withOrderbook"),
    ({"withCreditAccount": True, "withoutOrderbook": [{"accountId": "acc-1"}]}, None, "unlisted same-account holding"),
    ({"withCreditAccount": 1}, None, "expected a boolean annotation (field=withCreditAccount, type=number"),
    ({"withCreditAccount": "true"}, None, "expected a boolean annotation (field=withCreditAccount, type=text"),
    ({"withCreditAccount": None}, None, "expected a boolean annotation (field=withCreditAccount, type=null"),
    ({"withCreditAccount": {}}, None, "expected a boolean annotation (field=withCreditAccount, type=object"),
    ({"withCreditAccount": []}, None, "expected a boolean annotation (field=withCreditAccount, type=array"),
    ({"meta": {"withCreditAccount": True}}, None, "unsupported metadata field"),
    ({"withOrderbook": {}}, None, "expected a collection (field=withOrderbook, type=object"),
    ({"withoutOrderbook": ["private-value"]}, None, "expected a holding object (field=withoutOrderbook"),
    ({"withoutOrderbook": [{"accountId": "acc-1"}]}, None, "unlisted same-account holding"),
    ({"withOrderbook": [{"accountId": "private-value"}]}, None, "ambiguous account/book identity"),
    ({"otherPositions": [{"id": "private-value"}]}, None, "unsupported envelope field"),
    ({"hasMore": True}, None, "field=hasMore, type=boolean"),
    ({"nextCursor": "private-value"}, None, "field=nextCursor, type=text"),
    ({"totalCount": 315}, None, "field=totalCount, type=number"),
    ({"status": "private-value"}, None, "field=status, type=text"),
    ({"errors": ["private-value"]}, None, "provider error or ambiguous error marker"),
    ({"meta": {"partial": True}}, None, "field=meta.partial, type=boolean"),
    ({"metadata": {"stale": True}}, None, "field=metadata.stale, type=boolean"),
    ({"metadata": {"accountIds": ["private-value"]}}, None, "field=metadata.accountIds, type=array, count=1"),
    ({"metadata": {"privateAccount99": ["private-value"]}}, None, "field=metadata.<unrecognized-key>"),
    ({"totalMarketValue": {"unitType": "MONETARY", "unit": "SEK", "value": 5, "positions": []}}, None, "field=totalMarketValue"),
    ({"cashPositions": [{"instrument": {"id": "private-value"}}]}, None, "unsupported cash row field"),
])
def test_mcp_retire_portfolio_evidence_errors_are_scoped_and_sanitized(position_lifecycle, extension, missing, diagnostic):
    app, broker, scope, _plan, sells = position_lifecycle
    shape = {"withOrderbook": [], "withoutOrderbook": [], **extension}
    if missing:
        del shape[missing]
    broker.get_accounts_positions = lambda: shape
    with pytest.raises(ValueError) as rejected:
        app.execute_mcp_tool("avanza_position_strategy_retire", {**scope, "orderbook_id": "book", "final_sells": sells})
    message = str(rejected.value)
    assert diagnostic in message and "private-value" not in message and "privateAccount99" not in message
    assert "315" not in message and "acc-1" not in message
    assert app.position_strategy_registry.lookup("acc-1", "book") is not None


@pytest.mark.parametrize(("bucket", "book", "markers", "error"), [
    ("orders", "unrelated", {"state": "ACTIVE"}, None),
    ("orders", "unrelated", {"state": " active ", "status": "ACTIVE"}, None),
    ("orders", "book", {"state": "ACTIVE"}, "zero native regular and fund orders"),
    ("orders", "unrelated", {"state": "ACTIVE", "status": "FAILED"}, "Conflicting native order"),
    ("orders", "unrelated", {"state": "REJECTED"}, "Failed or unresolved"),
    ("orders", "unrelated", {}, "Missing native order"),
    ("orders", "unrelated", {"state": True}, "Invalid native order"),
    ("orders", "unrelated", {"state": "", "status": "ACTIVE"}, "Invalid native order"),
    ("orders", "unrelated", {"state": "ACTIVE", "status": None}, "Invalid native order"),
    ("orders", "unrelated", {"state": "ACTIVE", "error": "broker-error"}, "Native order reports"),
    ("fundOrders", "unrelated", {"state": "PENDING"}, None),
    ("fundOrders", "book", {"state": "PENDING"}, "fund order remains"),
    ("fundOrders", "unrelated", {"state": "FAILED"}, "Failed or unresolved"),
    ("fundOrders", "unrelated", {"state": [], "status": "PENDING"}, "Invalid native order"),
    ("cancelledOrders", "book", {"state": "CANCELLED"}, None),
    ("cancelledOrders", "book", {"state": "CANCELED", "status": "cancelled"}, None),
    ("cancelledOrders", "unrelated", {"state": "ACTIVE"}, "Unresolved order"),
    ("cancelledOrders", "unrelated", {"state": "FAILED", "status": "CANCELLED"}, "Conflicting native order"),
    ("cancelledOrders", "book", {"state": "CANCELLED", "errors": [{}]}, "Native order reports"),
])
def test_mcp_reconcile_pending_requires_consistent_native_order_state(mixed_pending_case, bucket, book, markers, error):
    app, broker, args, prior = mixed_pending_case
    broker.orders[bucket] = [{"orderId": "synthetic-order", "account": {"accountId": args["account_id"]},
                             "orderbookId": book, "orderbook": {"id": book}, "side": "BUY", "volume": 2, **markers}]
    if error:
        with pytest.raises(ValueError, match=error):
            app.execute_mcp_tool("avanza_position_strategy_reconcile_pending", args)
    else:
        preview = app.execute_mcp_tool("avanza_position_strategy_reconcile_pending", args)
        assert preview["dry_run"] and preview["verified_proof"]["post_fingerprint"]["open_buy_count"] == 0
        assert preview["pending_sell_gap_antal"] == 3
    assert app.position_strategy_registry.lookup(args["account_id"], args["orderbook_id"]) == prior


@pytest.mark.parametrize("change", ["fill_economics", "unsigned_sell", "cash_unknown", "cash_quantity",
                                     "cash_unexpected_field", "cash_sign", "cash_currency", "provisional",
                                     "truncated", "filtered_types", "registry_stop", "missing_absent",
                                     "active_stop", "open_order", "missing_funds", "malformed_cancelled"])
def test_mcp_reconcile_pending_rejects_changed_or_ambiguous_evidence(mixed_pending_case, change):
    from avanza_mcp.stoploss_strategy_registry import StopLossStrategyRegistry

    app, broker, args, prior = mixed_pending_case
    tool = "avanza_position_strategy_reconcile_pending"
    token = app.execute_mcp_tool(tool, args)["fingerprint"]
    buy, sell, cash, *_ = broker.tx["transactions"]
    if change == "fill_economics":
        buy["priceInTransactionCurrency"]["value"] += 1
    elif change == "unsigned_sell":
        sell["volume"]["value"] = 4
    elif change == "cash_unknown":
        cash.update(type="UNKNOWN", backofficeType="UNCLASSIFIED")
    elif change == "cash_quantity":
        cash["volume"] = {"value": 1}
    elif change == "cash_unexpected_field":
        cash["execution"] = {"id": "not-cash-only"}
    elif change == "cash_sign":
        cash["amount"]["value"] *= -1
    elif change == "cash_currency":
        cash["amount"]["unit"] = "EUR"
    elif change == "provisional":
        sell["intraday"] = True
    elif change == "truncated":
        broker.tx["transactionsAfterFiltering"] = len(broker.tx["transactions"]) + 1
    elif change == "filtered_types":
        broker.filter_overrides["transactionTypes"] = ["BUY", "SELL"]
    elif change == "registry_stop":
        # Another process removes durable intent; the original app's in-memory copy is stale.
        StopLossStrategyRegistry(app.stoploss_strategy_registry_path).remove("acc-1", "residual")
    elif change == "missing_absent":
        args["absent_stop_ids"] = ["no-such-record"]
    elif change == "active_stop":
        broker.stops[0]["trigger"]["value"] += 1
    elif change == "open_order":
        broker.orders["orders"] = [{"id": "open", "accountId": "acc-1", "orderBookId": "book",
                                    "side": "SELL", "volume": 1, "status": "OPEN"}]
    elif change == "missing_funds":
        del broker.orders["fundOrders"]
    elif change == "malformed_cancelled":
        broker.orders["cancelledOrders"] = [{"accountId": "acc-1", "orderBookId": "book", "status": "FAILED"}]
    with pytest.raises((ValueError, RuntimeError)):
        app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
    assert app.position_strategy_registry.lookup("acc-1", "book") == prior


def test_mcp_reconcile_pending_reports_committed_write_if_broker_readback_changes(mixed_pending_case):
    app, broker, args, _ = mixed_pending_case
    tool = "avanza_position_strategy_reconcile_pending"
    token = app.execute_mcp_tool(tool, args)["fingerprint"]
    original = broker.get_transactions_details
    reads = 0

    def history(**query):
        nonlocal reads
        reads += 1
        if reads == 2:
            broker.tx["transactions"][0]["priceInTransactionCurrency"]["value"] += 1
        return original(**query)

    broker.get_transactions_details = history
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
    assert result["registry_write_committed"] and result["registry_readback_confirmed"]
    assert not result["broker_evidence_confirmed"] and not result["metadata_readback_confirmed"]
    assert app.position_strategy_registry.lookup("acc-1", "book")["mixed_reconciliation_history"][0]["fingerprint"] == token


@pytest.fixture
def repaired_mixed_position(mixed_pending_case, monkeypatch, request):
    from copy import deepcopy

    app, broker, args, _ = mixed_pending_case
    variant = getattr(request, "param", None)
    slice_terms = {"three-unit-slice": (3, 1), "four-unit-slice": (4, 2), "five-unit-slice": (5, 1),
                   "dated-rebuy": (3, 1)}.get(variant)
    if slice_terms:
        broker.positions[0]["volume"]["value"] += 1
        buy = broker.tx["transactions"][0]
        buy["volume"]["value"], buy["amount"]["value"] = 7, -70
        args["pending_protection"].update(target_sell_antal=slice_terms[0], retained_core_antal=13 - slice_terms[0])
    now = datetime.now(timezone.utc)
    mixed = "avanza_position_strategy_reconcile_pending"
    with monkeypatch.context() as dated:
        age = timedelta(days=4) if variant == "dated-rebuy" else timedelta(seconds=40)
        dated.setattr("avanza_mcp.position_strategy_registry._utc_timestamp", lambda: (now - age).isoformat())
        token = app.execute_mcp_tool(mixed, args)["fingerprint"]
        pending = app.execute_mcp_tool(mixed, {**args, "confirm": True, "expected_fingerprint": token})["position_strategy"]
    # External synthetic broker state after an independently authorized stop
    # placement, not a trade. No transaction or share quantity changes.
    added = deepcopy(broker.stops[0])
    added["id"] = "additional-guard"
    added["order"]["volume"] = slice_terms[1] if slice_terms else 3
    broker.stops.append(added)
    approved_at = (now - timedelta(seconds=15)).isoformat()
    monkeypatch.setattr("avanza_mcp.stoploss_strategy_registry._utc_timestamp", lambda: approved_at)
    scope = {k: args[k] for k in ("account_id", "tenant_session_id")}
    app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
        "stop_loss_id": added["id"], "order_book_id": "book", "side": "SELL", "volume": added["order"]["volume"],
        "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Independently reviewed additional synthetic SELL.",
    }]})
    request = {
        **scope, "orderbook_id": "book", "added_stop_ids": [added["id"]], "source_snapshot_at": now.isoformat(),
        "protection_reason": "The original and additional SELL stops now implement the reviewed target.",
        "next_gate": "Review new broker or issuer evidence.",
    }
    return app, broker, request, pending


@pytest.mark.parametrize("changed", ["order_valid_days", "monetary_currency"])
def test_complete_pending_refuses_amended_triggered_order_terms(repaired_mixed_position, changed):
    app, broker, args, _ = repaired_mixed_position
    before = app.position_strategy_registry.path.read_bytes()
    tool = "avanza_position_strategy_complete_pending"
    token = app.execute_mcp_tool(tool, args)["fingerprint"]
    if changed == "order_valid_days":
        broker.stops[0]["order"]["validDays"] = 2
    else:
        broker.stops[0]["orderbook"]["currency"] = "EUR"
    with pytest.raises(ValueError, match="execution terms changed"):
        app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
    assert app.position_strategy_registry.path.read_bytes() == before


def test_complete_pending_binds_survivors_not_volatile_native_stop_observations(repaired_mixed_position):
    app, broker, args, pending = repaired_mixed_position
    reads = 0

    def observed_stops():
        nonlocal reads
        reads += 1
        return [{**row, "latestQuote": 100 + reads, "lastUpdated": str(reads)} for row in broker.stops]

    broker.get_all_stop_losses = observed_stops
    tool = "avanza_position_strategy_complete_pending"
    preview = app.execute_mcp_tool(tool, args)
    repaired = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert repaired["metadata_readback_confirmed"] and repaired["pending_sell_gap_antal"] == 0
    assert repaired["position_strategy"]["mixed_reconciliation_history"][:-1] == pending["mixed_reconciliation_history"]


@pytest.mark.parametrize("event", ["net_buy", "net_flat", "incomplete", "mismatch", "possible_reopen", "wrong_target"])
def test_register_closed_campaign_history_after_sell_rebuy(position_lifecycle, event):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry, position_strategy_live_fingerprint

    app, broker, scope, plan, sells = position_lifecycle
    registry = app.position_strategy_registry
    register = "avanza_position_strategy_register_batch"
    previous = registry.lookup("acc-1", "book")
    broker.positions[0]["volume"]["value"] = 6
    broker.tx["transactions"] = [broker.tx["transactions"][1]]
    plan["holding"] = 6
    closed = {**plan, "campaign_transition": {
        **sells[1], "transition_id": "closed-synthetic-sale", "stop_terminal_cause": "UNKNOWN",
        "evidence_source_ids": [sells[1]["source_transaction_id"]], "pre_fingerprint": position_strategy_live_fingerprint(previous),
        "post_fingerprint": position_strategy_live_fingerprint({**plan, **scope, "orderbook_id": "book"}),
    }}
    app.execute_mcp_tool(register, {**scope, "confirm": True, "items": [closed]})
    previous = registry.lookup("acc-1", "book")
    now = datetime.now(timezone.utc)
    expiry = (now + timedelta(days=10)).date().isoformat()
    broker.stops = [{"id": "current-slice", "status": "ACTIVE", "account": {"id": "acc-1"}, "orderbook": {"id": "book", "name": "Synthetic"},
                     "order": {"type": "SELL", "volume": 2, "price": 24, "priceType": "MONETARY"},
                     "trigger": {"type": "FOLLOW_UPWARDS", "value": 15, "valueType": "PERCENTAGE", "validUntil": expiry}}]
    app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
        "stop_loss_id": "current-slice", "order_book_id": "book", "side": "SELL", "volume": 2,
        "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Reviewed synthetic slice."}]})
    sale = deepcopy(broker.tx["transactions"][0])
    sold = 6 if event == "possible_reopen" else 2
    bought = sold if event == "net_flat" else sold + 4
    sale.update(transactionId="new-posted-sale", tradeDate=now.isoformat())
    sale["volume"]["value"], sale["amount"]["value"] = -sold, 10 * sold
    buy = deepcopy(sale)
    buy.update(transactionId="new-posted-buy", type="BUY", tradeDate=datetime.now(timezone.utc).isoformat())
    buy["volume"]["value"], buy["amount"]["value"] = bought, -10 * bought
    broker.tx["transactions"] = [sale, buy]
    held = 6 - sold + bought + int(event == "mismatch")
    broker.positions[0]["volume"]["value"] = held
    plan.update(holding=held, active_sell_volume=2, active_sell_count=1,
                protection_classification="CALIBRATED_STOP_PROFIT_LADDER", protection_target_antal=2 + int(event == "wrong_target"),
                retained_core_antal=held - 2)
    if event == "incomplete":
        broker.tx["transactionsAfterFiltering"] = 3
    before = registry.path.read_bytes()
    args = {**scope, "items": [plan]}
    if event not in {"net_buy", "net_flat"}:
        with pytest.raises(ValueError):
            app.execute_mcp_tool(register, {**args, "confirm": True})
        assert registry.path.read_bytes() == before
        return
    preview = app.execute_mcp_tool(register, args)
    assert preview["items"][0]["mixed_inventory_refresh"]["sell_count"] == 1
    assert registry.path.read_bytes() == before
    result = app.execute_mcp_tool(register, {**args, "confirm": True})
    assert result["mixed_inventory_refresh_readback_confirmed"] and "non_sale_refresh_readback_confirmed" not in result
    saved = PositionStrategyRegistry(registry.path).lookup("acc-1", "book")
    assert saved["campaign_history"] == previous["campaign_history"] and saved["campaign"] is None
    assert saved["campaign_status"] == "BASELINE_UNSET" and not result["broker_mutation"]
    assert saved["protection_target_antal"] == 2 and saved["retained_core_antal"] == held - 2
    assert saved["exposure_review_history"][-1]["kind"] == "MIXED_INVENTORY_REFRESH"


@pytest.mark.parametrize("repaired_mixed_position", ["three-unit-slice"], indirect=True)
@pytest.mark.parametrize("event", ["new_sale", "incomplete", "duplicate", "changed_sale", "matched", "lower_core",
                                   "replenish", "over_target_sale", "overcoverage", "stale_evidence"])
def test_reconcile_pending_supersedes_after_new_native_sale(repaired_mixed_position, event, monkeypatch):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry

    app, broker, completion, original = repaired_mixed_position
    scope = {k: completion[k] for k in ("account_id", "orderbook_id", "tenant_session_id")}
    registry = app.position_strategy_registry
    sale = deepcopy(next(row for row in broker.tx["transactions"] if row.get("type") == "SELL"))
    sale.update(id="separate-durable-sale", tradeDate=datetime.now(timezone.utc).isoformat())
    sold = {"new_sale": 1, "over_target_sale": 4}.get(event, 2)
    sale["volume"]["value"], sale["amount"]["value"] = -sold, 10 * sold
    broker.tx["transactions"] = [sale]
    broker.stops.pop(0)
    broker.positions[0]["volume"]["value"] -= sold
    held, active = broker.positions[0]["volume"]["value"], broker.stops[0]["order"]["volume"]
    target = 3 - sold if event != "over_target_sale" else 1
    if event == "replenish":
        target = 3
    review = dict(original["pending_protection"], target_sell_antal=target, retained_core_antal=held - target,
                  decision_at=datetime.now(timezone.utc).isoformat(), evidence_source_ids=[sale["id"], "new-pending-review"])
    args = {**scope, "pending_protection": review, "protection_reason": "New synthetic pending decision.", "next_gate": "Review gap."}
    if event == "lower_core":
        review["retained_core_antal"] -= 1
    elif event == "overcoverage":
        broker.stops[0]["order"]["volume"] += 1
        app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
            "stop_loss_id": broker.stops[0]["id"], "order_book_id": "book", "side": "SELL", "volume": 2,
            "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Separate synthetic review."}]})
    elif event == "stale_evidence":
        review["next_review_at"] = review["decision_at"]
    if event == "duplicate":
        sale["id"] = original["mixed_reconciliation_history"][-1]["verified_proof"]["fills"][0]["transaction_id"]
    elif event == "incomplete":
        broker.tx["transactionsAfterFiltering"] = 2
    elif event == "changed_sale":
        sale["volume"]["value"] = -3
    before = registry.path.read_bytes()
    tool = "avanza_position_strategy_reconcile_pending"
    if event not in {"new_sale", "matched"}:
        with pytest.raises(ValueError):
            app.execute_mcp_tool(tool, args)
        assert registry.path.read_bytes() == before
        return
    preview = app.execute_mcp_tool(tool, args)
    assert registry.path.read_bytes() == before and not preview["trade_authority"]
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert result["metadata_readback_confirmed"] and not result["governance_review_eligible"]
    saved = PositionStrategyRegistry(registry.path).lookup("acc-1", "book")
    assert saved["mixed_reconciliation_history"][:-1] == original["mixed_reconciliation_history"]
    step = saved["mixed_reconciliation_history"][-1]
    assert step["prior_plan"]["pending_protection"] == original["pending_protection"]
    if event == "matched":
        assert (original["holding"], original["active_sell_volume"]) == (13, 2)
        assert (saved["holding"], saved["active_sell_volume"], saved["protection_target_antal"], saved["retained_core_antal"]) == (11, 1, 1, 10)
        assert saved["protection_classification"] == "CALIBRATED_STOP_PROFIT_LADDER" and saved.get("pending_protection") is None
        assert step["transition_kind"] == "PROTECTION_COMPLETED" and step["post_sale_decision"] == review
        assert [row["transaction_id"] for row in step["verified_proof"]["fills"]] == [sale["id"]]
        assert saved["campaign"] is None and not saved["campaign_history"] and result["pending_sell_gap_antal"] == 0
        assert not result["trade_authority"] and not result["broker_mutation"]
        return
    assert step["transition_kind"] == "PENDING_SUPERSEDED" and not result["governance_complete"]
    assert [row["transaction_id"] for row in step["verified_proof"]["fills"]] == [sale["id"]]
    assert saved["holding"] == held and saved["pending_protection"] == review and result["pending_sell_gap_antal"] == 1
    assert saved["campaign"] is None and not saved["campaign_history"] and not result["broker_mutation"]
    # The superseding step must be usable as the replay anchor of a later
    # stop-only repair; historical fills are not replayed or charged twice.
    final_guard = deepcopy(broker.stops[0])
    final_guard["id"], final_guard["order"]["volume"] = "remaining-gap", 1
    broker.stops.append(final_guard)
    with monkeypatch.context() as fresh:
        fresh.setattr("avanza_mcp.stoploss_strategy_registry._utc_timestamp", lambda: datetime.now(timezone.utc).isoformat())
        app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
            "stop_loss_id": final_guard["id"], "order_book_id": "book", "side": "SELL", "volume": 1,
            "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Independent synthetic gap closure."}]})
    complete_args = {**scope, "added_stop_ids": [final_guard["id"]], "source_snapshot_at": datetime.now(timezone.utc).isoformat(),
                     "protection_reason": "New reviewed terms implemented.", "next_gate": "Review only."}
    complete = "avanza_position_strategy_complete_pending"
    token = app.execute_mcp_tool(complete, complete_args)["fingerprint"]
    done = app.execute_mcp_tool(complete, {**complete_args, "confirm": True, "expected_fingerprint": token})
    assert done["metadata_readback_confirmed"] and done["position_strategy"]["protection_target_antal"] == target
    assert done["position_strategy"]["mixed_reconciliation_history"][:-1] == saved["mixed_reconciliation_history"]


@pytest.mark.parametrize(("repaired_mixed_position", "event", "reason"), [
    ("three-unit-slice", "approve", None),
    ("three-unit-slice", "approve_then_buy", None),
    ("dated-rebuy", "dated_rebuy", None),
    ("dated-rebuy", "same_day_unordered", "ordered"),
    ("dated-rebuy", "reversed_days", "ordered"),
    ("three-unit-slice", "precise_rebuy", None),
    ("three-unit-slice", "truncated", "count"),
    ("three-unit-slice", "buy", "holding change"),
    ("three-unit-slice", "later_anchor", "original pre-sale pending"),
    ("three-unit-slice", "future_anchor", "future pre-sale"),
    ("three-unit-slice", "before_anchor", "expected sides"),
    ("three-unit-slice", "wrong_source", "SELL history"),
    ("three-unit-slice", "weaker_floor", "lower the original retained core"),
    ("four-unit-slice", "active_exceeds_remaining", "SELL exposure exceeds"),
    ("five-unit-slice", "sold_exceeds_allowance", "SELLs exceed the cumulative sale allowance"),
], indirect=["repaired_mixed_position"])
def test_campaign_baseline_anchored_pending_replay(repaired_mixed_position, event, reason, monkeypatch):
    from copy import deepcopy
    from zoneinfo import ZoneInfo
    from avanza_mcp.position_strategy_registry import position_strategy_live_fingerprint
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry

    app, broker, completion, original = repaired_mixed_position
    scope = {k: completion[k] for k in ("account_id", "tenant_session_id")}
    registry = app.position_strategy_registry
    original_decision = original["pending_protection"]
    original_cash = [r for r in broker.tx["transactions"] if r.get("type") not in {"BUY", "SELL"}]
    sold = 4 if event == "sold_exceeds_allowance" else 2
    native = deepcopy(next(row for row in broker.tx["transactions"] if row.get("type") == "SELL"))
    native.update(id="new-anchored-sale", tradeDate=datetime.now(timezone.utc).isoformat())
    native["volume"]["value"], native["amount"]["value"] = -sold, 10 * sold
    broker.tx["transactions"] = [native]
    broker.stops.pop(0)
    broker.positions[0]["volume"]["value"] -= sold
    rebuy_case = event in {"dated_rebuy", "same_day_unordered", "reversed_days", "precise_rebuy"}
    if rebuy_case:
        today = datetime.now(ZoneInfo("Europe/Stockholm")).date()
        buy = deepcopy(native)
        buy.update(id="ordered-rebuy", type="BUY")
        buy["volume"]["value"], buy["amount"]["value"] = 1, -10
        if event == "precise_rebuy":
            local = datetime.now(ZoneInfo("Europe/Stockholm")).replace(tzinfo=None)
            native["tradeDate"] = (local - timedelta(seconds=2)).isoformat()
            buy["tradeDate"] = (local - timedelta(seconds=1)).isoformat()
        else:
            native["tradeDate"] = (today - timedelta(days=2)).isoformat()
            buy["tradeDate"] = (today - timedelta(days=1)).isoformat()
            if event == "same_day_unordered":
                buy["tradeDate"] = native["tradeDate"]
            elif event == "reversed_days":
                native["tradeDate"], buy["tradeDate"] = buy["tradeDate"], native["tradeDate"]
        broker.tx["transactions"].insert(0, buy)  # Provider order is not execution order.
        broker.positions[0]["volume"]["value"] += 1
    remaining = original_decision["target_sell_antal"] - sold
    new_decision = {**original_decision, "decision_at": datetime.now(timezone.utc).isoformat(),
                    "target_sell_antal": remaining, "evidence_source_ids": [native["id"], "synthetic-baseline-review"]}
    if rebuy_case:
        new_decision["retained_core_antal"] += 1
        new_decision["evidence_source_ids"].append(buy["id"])
    reviewed = {**scope, "orderbook_id": "book", "pending_protection": new_decision,
                "protection_reason": "Verified remaining synthetic slice.", "next_gate": "Review only."}
    reconcile = "avanza_position_strategy_reconcile_pending"
    if event in {"same_day_unordered", "reversed_days"}:
        before = registry.path.read_bytes()
        with pytest.raises(ValueError, match="unambiguously precede"):
            app.execute_mcp_tool(reconcile, reviewed)
        assert registry.path.read_bytes() == before
        return
    token = app.execute_mcp_tool(reconcile, reviewed)["fingerprint"]
    saved = app.execute_mcp_tool(reconcile, {**reviewed, "expected_fingerprint": token, "confirm": True})["position_strategy"]
    if rebuy_case:
        assert (saved["holding"], saved["protection_target_antal"], saved["retained_core_antal"]) == (12, 1, 11)
    audit = app.execute_mcp_tool("avanza_position_strategy_audit", {**scope, "orderbook_id": "book", "compact": False})
    anchor = audit["position_strategy"]["positions"][0]["original_pending_review_fingerprint"]
    assert anchor == original["mixed_reconciliation_history"][0]["fingerprint"]
    item = {"orderbook_id": "book", "approval_source_id": "synthetic-owner-approval", "frozen_core_floor_pct": 0.75}
    tool = "avanza_position_campaign_baseline_register"
    request = {**scope, "items": [{**item, "pending_review_fingerprint": anchor}]}
    if event == "buy":
        buy = deepcopy(native)
        buy.update(id="post-anchor-buy", type="BUY")
        buy["volume"]["value"], buy["amount"]["value"] = 1, -10
        broker.tx["transactions"].append(buy)
    elif event == "truncated":
        broker.tx["transactionsAfterFiltering"] = 2
    elif event == "later_anchor":
        request["items"][0]["pending_review_fingerprint"] = saved["mixed_reconciliation_history"][-1]["fingerprint"]
    elif event == "future_anchor":
        class EarlierClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(original["updated_at"]).astimezone(tz) - timedelta(minutes=1)

        monkeypatch.setattr("avanza_mcp.position_strategy_registry.datetime", EarlierClock)
    elif event == "before_anchor":
        native["tradeDate"] = (datetime.fromisoformat(original["updated_at"]) - timedelta(seconds=1)).isoformat()
    elif event == "wrong_source":
        native["id"] = "different-sale-same-size"
    elif event == "weaker_floor":
        request["items"][0]["frozen_core_floor_pct"] = 0.50
    before = registry.path.read_bytes()
    preview = app.execute_mcp_tool(tool, request)
    assert registry.path.read_bytes() == before and not preview["broker_mutation"]
    if reason:
        assert not preview["ok"] and preview["fingerprint"] is None
        assert reason in preview["rejections"][0]["reason"]
        with pytest.raises(ValueError):
            app.execute_mcp_tool(tool, {**request, "confirm": True, "expected_fingerprint": "c" * 64})
        assert registry.path.read_bytes() == before
        return
    fresh = app.execute_mcp_tool(tool, {**scope, "items": [item]})["items"][0]["campaign"]
    assert fresh["approved_baseline_antal"] == saved["holding"] and fresh["sale_consumed_before_history_antal"] == 0
    terms = preview["items"][0]["campaign"]
    assert (terms["approved_baseline_antal"], terms["frozen_core_floor_antal"], terms["cumulative_sale_allowance_antal"],
            terms["sale_consumed_before_history_antal"], preview["items"][0]["remaining_sale_allowance_antal"]) == (13, 10, 3, 2, 1)
    assert terms["baseline_at"] == original["updated_at"] and terms["pending_review_fingerprint"] == anchor
    assert {r["transaction_id"] for r in terms["baseline_replay"]["fills"]} == ({native["id"], buy["id"]} if rebuy_case else {native["id"]})
    # Even identical quantity and date cannot substitute different execution economics on confirm.
    native["priceInTransactionCurrency"]["value"] += 1
    confirm = {**request, "confirm": True, "expected_fingerprint": preview["fingerprint"]}
    with pytest.raises(ValueError, match="SELL history"):
        app.execute_mcp_tool(tool, confirm)
    assert registry.path.read_bytes() == before
    native["priceInTransactionCurrency"]["value"] -= 1
    for order, field, changed in ((broker.stops[0]["order"], "validDays", 2),
                                  (broker.stops[0]["orderbook"], "currency", "EUR")):
        order[field] = changed
        with pytest.raises(ValueError, match="SELL stop identity or execution terms"):
            app.execute_mcp_tool(tool, confirm)
        assert registry.path.read_bytes() == before
        del order[field]
    result = app.execute_mcp_tool(tool, confirm)
    assert result["ok"] and result["broker_evidence_confirmed"] and result["registry_readback_confirmed"]
    assert not result["trade_authority"]
    stored = PositionStrategyRegistry(registry.path).lookup("acc-1", "book")
    assert stored["campaign_status"] == "CURRENT" and stored["campaign"] == result["items"][0]["campaign"]
    assert stored["campaign_history"] == saved["campaign_history"] and stored["mixed_reconciliation_history"] == saved["mixed_reconciliation_history"]
    if event == "approve_then_buy":
        late = deepcopy(native)
        late.update(id="buy-after-registration", type="BUY", tradeDate=datetime.now(timezone.utc).isoformat())
        late["volume"]["value"], late["amount"]["value"] = 1, -10
        broker.tx["transactions"].extend([late, *original_cash])
        broker.positions[0]["volume"]["value"] += 1
        request = {**scope, "orderbook_id": "book", "protection_reason": "Keep unresolved.", "next_gate": "Review.",
                   "execution_ids": [late["id"]]}
        repair = "avanza_position_strategy_reconcile_campaign"
        token = app.execute_mcp_tool(repair, request)["fingerprint"]
        replay = app.execute_mcp_tool(repair, {**request, "confirm": True, "expected_fingerprint": token})
        assert replay["metadata_readback_confirmed"] and replay["remaining_sale_allowance_antal"] == 1
        return
    # A subsequent actual sale may use the remaining one unit, never two.
    # The original two-unit sale stays in immutable mixed evidence, not sale history.
    template = {k: stored[k] for k in ("instrument", "ticker", "venue", "strategy_class", "horizon", "thesis", "gate",
                                        "audit_status", "recommendation", "priority", "bucket", "stance", "protection_reason", "next_gate")}
    broker.stops.clear()
    for next_sale in (2, 1):
        remaining_sale = deepcopy(native)
        remaining_sale.update(id="separate-later-sale", tradeDate=datetime.now(timezone.utc).isoformat())
        remaining_sale["volume"]["value"], remaining_sale["amount"]["value"] = -next_sale, 10 * next_sale
        broker.tx["transactions"] = [remaining_sale]
        broker.positions[0]["volume"]["value"] = saved["holding"] - next_sale
        pre = position_strategy_live_fingerprint(stored)
        post = {**pre, "holding": saved["holding"] - next_sale, "active_sell_volume": 0, "active_sell_count": 0}
        transition = {"transition_id": "separate-later-step", "source_transaction_id": remaining_sale["id"],
                      "source_transaction_at": remaining_sale["tradeDate"], "source_antal": next_sale,
                      "pre_fingerprint": pre, "post_fingerprint": post, "stop_terminal_cause": "UNKNOWN",
                      "evidence_source_ids": [remaining_sale["id"]]}
        after = {**template, **{k: v for k, v in post.items() if k not in ("account_id", "orderbook_id")},
                 "order_book_id": "book", "protection_classification": "REPAIR_REQUIRED", "campaign_transition": transition}
        apply = {**scope, "confirm": True, "items": [after]}
        if next_sale == 2:
            with pytest.raises(ValueError, match="cumulative sale allowance"):
                app.execute_mcp_tool("avanza_position_strategy_register_batch", apply)
        else:
            recorded = app.execute_mcp_tool("avanza_position_strategy_register_batch", apply)
            assert recorded["campaign_transition_readback_confirmed"]
    latest = PositionStrategyRegistry(registry.path).lookup("acc-1", "book")
    assert latest["campaign"] == stored["campaign"] and [r["source_antal"] for r in latest["campaign_history"]] == [1]


def test_mcp_complete_pending_only_after_actual_stop_repair(repaired_mixed_position):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry

    app, broker, request, pending = repaired_mixed_position
    before = deepcopy((broker.positions, broker.stops, broker.orders, broker.tx))
    tool = "avanza_position_strategy_complete_pending"
    preview = app.execute_mcp_tool(tool, request)
    assert preview["dry_run"] and preview["pending_sell_gap_antal"] == 0
    assert app.position_strategy_registry.lookup("acc-1", "book") == pending
    args = {**request, "confirm": True, "expected_fingerprint": preview["fingerprint"]}
    app.mcp_write_enabled = False
    with pytest.raises(PermissionError):
        app.execute_mcp_tool(tool, args)
    app.mcp_write_enabled = True
    with pytest.raises(ValueError, match="fingerprint"):
        app.execute_mcp_tool(tool, {**args, "expected_fingerprint": "0" * 64})
    confirmed = app.execute_mcp_tool(tool, args)
    assert confirmed["registry_write_committed"] and confirmed["metadata_readback_confirmed"]
    assert not confirmed["broker_mutation"] and not confirmed["trade_authority"]
    saved = PositionStrategyRegistry(app.position_strategy_registry.path).lookup("acc-1", "book")
    assert saved["mixed_reconciliation_history"][:-1] == pending["mixed_reconciliation_history"]
    step = saved["mixed_reconciliation_history"][-1]
    assert step["transition_kind"] == "PROTECTION_COMPLETED"
    assert step["verified_proof"]["fills"] == [] and step["verified_proof"]["added_stop_ids"] == ["additional-guard"]
    assert saved["protection_classification"] == "CALIBRATED_STOP_PROFIT_LADDER"
    assert saved["protection_target_antal"] == 5 and saved["retained_core_antal"] == 7
    assert saved["holding"] == 12 and not saved.get("pending_protection")
    audit = app.execute_mcp_tool("avanza_position_strategy_audit", {
        k: request[k] for k in ("account_id", "tenant_session_id", "orderbook_id")
    })
    assert audit["position_strategy"]["positions"][0]["broker_sell_protection"]["strategy_target_coverage_status"] == "MATCHED"
    assert (broker.positions, broker.stops, broker.orders, broker.tx) == before


def _review_after_mixed_repair(case):
    app, broker, completion, _ = case
    tool = "avanza_position_strategy_complete_pending"
    token = app.execute_mcp_tool(tool, completion)["fingerprint"]
    plan = app.execute_mcp_tool(tool, {**completion, "expected_fingerprint": token, "confirm": True})["position_strategy"]
    request = {key: plan[key] for key in (
        "instrument", "ticker", "venue", "strategy_class", "horizon", "thesis", "gate", "audit_status",
        "recommendation", "priority", "bucket", "stance", "protection_reason", "next_gate", "protection_classification",
        "protection_target_antal", "retained_core_antal", "holding", "active_buy_volume", "active_buy_count",
        "active_sell_volume", "active_sell_count", "open_sell_volume", "open_sell_count", "open_buy_volume", "open_buy_count",
    )}
    scope = {k: completion[k] for k in ("account_id", "tenant_session_id")}
    request["order_book_id"] = "book"
    return app, broker, scope, plan, request


@pytest.mark.parametrize("event", ["new-buy", "new-stops", "sell", "decrease", "ambiguous", "spoofed", "truncated"])
def test_mcp_historical_no_sale_refresh_uses_exact_native_evidence(repaired_mixed_position, event):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry

    app, broker, scope, prior, plan = _review_after_mixed_repair(repaired_mixed_position)
    trade = deepcopy(broker.tx["transactions"][0])
    stamp = datetime.now(timezone.utc).isoformat()
    trade.update(id="new-source", type="BUY", tradeDate=stamp)
    trade["volume"]["value"] = 1
    trade["amount"]["value"] = -10
    broker.tx["transactions"] = [trade]
    if event == "new-stops":
        broker.tx["transactions"] = []
        added = deepcopy(broker.stops[0])
        added["id"] = "fresh-extra-stop"
        added["order"]["volume"] = 1
        broker.stops.append(added)
        app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
            "stop_loss_id": added["id"], "order_book_id": "book", "side": "SELL", "volume": 1,
            "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Independent synthetic review.",
        }]})
        plan["active_sell_volume"] += 1
        plan["active_sell_count"] += 1
        plan["protection_target_antal"] += 1
        plan["retained_core_antal"] -= 1
    else:
        delta = -1 if event == "decrease" else 1
        plan["holding"] += delta
        plan["retained_core_antal"] += delta
        broker.positions[0]["volume"]["value"] += delta
    if event == "sell":
        extra = deepcopy(trade)
        extra.update(id="new-sell", type="SELL")
        extra["volume"]["value"], extra["amount"]["value"] = -1, 10
        trade["volume"]["value"] = 2
        broker.tx["transactions"].append(extra)
    elif event == "ambiguous":
        trade["tradeDate"] = prior["updated_at"][:10]
    elif event == "spoofed":
        plan["verified_exposure_review"] = {"sell_count": 0}
    elif event == "truncated":
        broker.tx["transactionsAfterFiltering"] = 3
    args = {**scope, "items": [plan], "confirm": True}
    old = app.position_strategy_registry.path.read_bytes()
    if event not in {"new-buy", "new-stops"}:
        with pytest.raises(ValueError):
            app.execute_mcp_tool("avanza_position_strategy_register_batch", args)
        assert app.position_strategy_registry.path.read_bytes() == old
        return
    result = app.execute_mcp_tool("avanza_position_strategy_register_batch", args)
    assert result["registry_write_committed"] and not result["broker_mutation"]
    assert result["non_sale_refresh_readback_confirmed"]
    entry = PositionStrategyRegistry(app.position_strategy_registry.path).lookup("acc-1", "book")
    assert entry["campaign_history"] == prior["campaign_history"] and entry["campaign"] is None
    assert entry["mixed_reconciliation_history"] == prior["mixed_reconciliation_history"]
    proof = entry["exposure_review_history"][-1]["proof"]
    assert proof["sell_count"] == 0 and proof["chronology_complete"] and proof["native_chronology"]["date_range"]["to"]
    assert sum(row["antal"] for row in proof["fills"]) == plan["holding"] - prior["holding"]
    assert entry["holding"] == plan["holding"] and entry["active_sell_volume"] == plan["active_sell_volume"]


@pytest.mark.parametrize(("changed_survivor", "split"), [(False, False), (True, False), (False, True), (True, True)])
def test_mcp_campaign_sale_after_mixed_completion_and_baseline_survives_reload(repaired_mixed_position, changed_survivor, split):
    from copy import deepcopy
    from avanza_mcp.position_strategy_registry import PositionStrategyRegistry, position_strategy_live_fingerprint

    app, broker, scope, before, plan = _review_after_mixed_repair(repaired_mixed_position)
    baseline = {**scope, "items": [{"orderbook_id": "book", "frozen_core_floor_pct": 0.50, "approval_source_id": "sale-review"}]}
    tool = "avanza_position_campaign_baseline_register"
    token = app.execute_mcp_tool(tool, baseline)["fingerprint"]
    terms = app.execute_mcp_tool(tool, {**baseline, "expected_fingerprint": token, "confirm": True})["items"][0]["campaign"]
    sale = deepcopy(next(row for row in broker.tx["transactions"] if row.get("type") == "SELL"))
    stamp = datetime.now(timezone.utc).isoformat()
    sale.update(id="independent-new-fill", tradeDate=stamp)
    sale["volume"]["value"], sale["amount"]["value"] = -2, 20
    broker.tx["transactions"] = [sale]
    broker.positions[0]["volume"]["value"] -= 2
    broker.stops.pop(0)
    plan.update(holding=plan["holding"] - 2, active_sell_volume=plan["active_sell_volume"] - 2,
                active_sell_count=plan["active_sell_count"] - 1, protection_classification="REPAIR_REQUIRED")
    del plan["retained_core_antal"], plan["protection_target_antal"]
    plan["campaign_transition"] = {
        "transition_id": "later-sale", "source_transaction_id": sale["id"], "source_transaction_at": stamp,
        "source_antal": 2, "pre_fingerprint": position_strategy_live_fingerprint(before),
        "post_fingerprint": position_strategy_live_fingerprint({**plan, **scope, "orderbook_id": "book"}),
        "stop_terminal_cause": "UNKNOWN", "evidence_source_ids": [sale["id"]],
    }
    if split:
        sale["volume"]["value"], sale["amount"]["value"] = -1, 10
        other = {**deepcopy(sale), "id": "second-independent-fill"}
        broker.tx["transactions"].append(other)
        t = plan["campaign_transition"]
        del t["source_transaction_id"], t["source_transaction_at"]
        t["source_transactions"] = [{"source_transaction_id": r["id"], "source_transaction_at": stamp, "source_antal": 1}
                                    for r in (sale, other)]
        t["evidence_source_ids"] = [sale["id"], other["id"]]
    if changed_survivor:
        surviving = broker.stops[0]
        surviving["trigger"]["value"] += 1
        app.execute_mcp_tool("avanza_stoploss_strategy_register_batch", {**scope, "confirm": True, "items": [{
            "stop_loss_id": surviving["id"], "order_book_id": "book", "side": "SELL", "volume": surviving["order"]["volume"],
            "strategy_intent": "TACTICAL_HARVEST", "strategy_reason": "Separate synthetic stop review.",
        }]})
        registry_before = app.position_strategy_registry.path.read_bytes()
        with pytest.raises(ValueError, match="surviving SELL rows"):
            app.execute_mcp_tool("avanza_position_strategy_register_batch", {**scope, "items": [plan], "confirm": True})
        assert app.position_strategy_registry.path.read_bytes() == registry_before
        return
    result = app.execute_mcp_tool("avanza_position_strategy_register_batch", {**scope, "items": [plan], "confirm": True})
    assert result["registry_write_committed"] and result["campaign_transition_readback_confirmed"]
    entry = PositionStrategyRegistry(app.position_strategy_registry.path).lookup("acc-1", "book")
    assert entry["campaign"] == terms and entry["mixed_reconciliation_history"] == before["mixed_reconciliation_history"]
    if split:
        assert entry["campaign_history"][0]["intervening_source_ids"] == sorted((sale["id"], other["id"]))
    else:
        assert [row["source_transaction_id"] for row in entry["campaign_history"]] == [sale["id"]]
    assert entry["campaign_history"][0]["source_antal"] == 2 and entry["campaign_status"] == "CURRENT"
    assert entry["exposure_review_history"][0]["kind"] == "CAMPAIGN_SELL"


@pytest.mark.parametrize("changed", ["intervening_fill", "survivor_terms", "same_aggregate_replacement", "new_stop_ids", "new_size"])
def test_mcp_complete_pending_rejects_later_drift(repaired_mixed_position, changed):
    from copy import deepcopy

    app, broker, request, pending = repaired_mixed_position
    tool = "avanza_position_strategy_complete_pending"
    preview = app.execute_mcp_tool(tool, request)
    if changed == "intervening_fill":
        extra = deepcopy(broker.tx["transactions"][0])
        extra.update(id="new-durable-buy", tradeDate=request["source_snapshot_at"][:10])
        extra["date"] = extra["tradeDate"] + "T00:00:00"
        broker.tx["transactions"].append(extra)
        broker.positions[0]["volume"]["value"] += extra["volume"]["value"]
    elif changed == "survivor_terms":
        broker.stops[0]["order"]["price"] += 1
    elif changed == "same_aggregate_replacement":
        broker.stops[0]["id"] = "substitute"
    elif changed == "new_stop_ids":
        request["added_stop_ids"] = ["residual"]
    elif changed == "new_size":
        broker.stops[1]["order"]["volume"] = 4
    with pytest.raises(ValueError):
        app.execute_mcp_tool(tool, {**request, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert app.position_strategy_registry.lookup("acc-1", "book") == pending


def test_mcp_retire_bounded_native_envelope_only_accepts_final_sells(mixed_pending_case):
    app, broker, scope, _ = mixed_pending_case
    broker.positions.clear()
    broker.stops.clear()
    buy, sell = broker.tx["transactions"][:2]
    args = {k: scope[k] for k in ("tenant_session_id", "account_id", "orderbook_id")}
    args["final_sells"] = [{"source_transaction_id": row["id"], "source_transaction_at": row["tradeDate"],
                            "source_antal": abs(row["volume"]["value"])} for row in (buy, sell)]
    tool = "avanza_position_strategy_retire"
    with pytest.raises(ValueError, match="final SELL"):
        app.execute_mcp_tool(tool, args)
    buy["type"] = "SELL"
    buy["amount"]["value"] *= -1
    buy["volume"]["value"] *= -1
    token = app.execute_mcp_tool(tool, args)["fingerprint"]
    broker.tx["transactionsAfterFiltering"] = len(broker.tx["transactions"]) + 1
    with pytest.raises(ValueError, match="unfiltered result count"):
        app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
    del broker.tx["transactionsAfterFiltering"]
    bounded_history = broker.get_transactions_details
    for downgrade in (broker.tx, broker.tx["transactions"]):
        broker.get_transactions_details = lambda **kwargs: downgrade
        with pytest.raises(ValueError, match="filter|unfiltered"):
            app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
        assert app.position_strategy_registry.lookup("acc-1", "book") is not None
    broker.get_transactions_details = bounded_history
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": token})
    assert result["archive_readback_confirmed"] and result["broker_evidence_confirmed"]
    assert {row["signed_antal"] for row in result["verified_sell_sources"]} == {-6, -4}
    assert not result["broker_mutation"]


def test_mcp_retire_reports_committed_archive_after_unavailable_readback(position_lifecycle):
    app, broker, scope, _plan, sells = position_lifecycle
    broker.positions.clear()
    tool = "avanza_position_strategy_retire"
    args = {**scope, "orderbook_id": "book", "final_sells": sells}
    preview = app.execute_mcp_tool(tool, args)
    order_reads = iter([broker.orders, {"error": "Source unavailable"}])
    broker.get_orders = lambda: next(order_reads)
    result = app.execute_mcp_tool(tool, {**args, "confirm": True, "expected_fingerprint": preview["fingerprint"]})
    assert result["archived"] and result["registry_write_committed"] and result["archive_readback_confirmed"]
    assert not result["ok"] and not result["broker_evidence_confirmed"]
    assert app.position_strategy_registry.lookup("acc-1", "book") is None


def test_mcp_retire_binds_all_fills_and_keeps_reopened_book_unplanned(position_lifecycle):
    app, broker, scope, _plan, sells = position_lifecycle
    position = broker.positions.pop()
    tool = "avanza_position_strategy_retire"
    args = {**scope, "orderbook_id": "book", "final_sells": sells}
    app.mcp_write_enabled = False
    preview = app.execute_mcp_tool(tool, args)
    assert preview["dry_run"] and not preview["archived"] and not preview["trade_authority"]
    assert preview["prior_plan"]["holding"] == 10
    assert {s["source_amount"] for s in preview["verified_sell_sources"]} == {60, 40}
    confirmed = {**args, "expected_fingerprint": preview["fingerprint"], "confirm": True}
    with pytest.raises(PermissionError):
        app.execute_mcp_tool(tool, confirmed)
    app.mcp_write_enabled = True
    with pytest.raises(ValueError, match="fingerprint"):
        app.execute_mcp_tool(tool, {**args, "confirm": True})
    source = broker.tx["transactions"][0]
    source["amount"]["value"] += 1
    with pytest.raises(ValueError, match="fingerprint"):
        app.execute_mcp_tool(tool, confirmed)
    source["amount"]["value"] -= 1
    result = app.execute_mcp_tool(tool, confirmed)
    assert result["archived"] and result["archive_readback_confirmed"] and result["broker_evidence_confirmed"]
    assert result["ok"] and result["registry_write_committed"] and not result["broker_mutation"]
    assert result["prior_plan"] == preview["prior_plan"] and result["fingerprint"] == preview["fingerprint"]
    broker.positions.append(position)
    audit = app.execute_mcp_tool("avanza_position_strategy_audit", scope)
    assert audit["position_strategy"]["missing_orderbook_ids"] == ["book"]
    history = app.position_strategy_registry.lookup_archive_history(**scope, orderbook_id="book")
    assert [row["prior_plan"] for row in history] == [preview["prior_plan"]]


@pytest.mark.parametrize("problem", [
    "holding", "stop", "regular", "fund", "missing_funds", "missing_regular", "paginated_orders",
    "contradictory_scope", "missing_book", "failed_foreign_book", "unresolved", "partial_history",
    "provisional", "cancelled", "missing_date", "wrong_side", "wrong_account", "wrong_book", "duplicate_fill",
    "unlisted_fill", "partial_quantity", "wrong_tenant", "unscoped", "prune",
])
def test_mcp_retire_rejects_ambiguous_closure_before_writing(position_lifecycle, problem):
    app, broker, scope, _plan, sells = position_lifecycle
    if problem != "holding":
        broker.positions.clear()
    args = {**scope, "orderbook_id": "book", "final_sells": sells}
    row = {"id": "order", "accountId": "acc-1", "orderBookId": "book", "status": "OPEN",
           "type": "SELL", "volume": 1}
    if problem == "stop":
        broker.stops = [{**row, "status": "ACTIVE", "order": {"type": "BUY", "volume": 1}}]
    elif problem == "regular":
        broker.orders["orders"].append(row)
    elif problem == "fund":
        broker.orders["fundOrders"].append(row)
    elif problem == "missing_funds":
        del broker.orders["fundOrders"]
    elif problem == "missing_regular":
        del broker.orders["orders"]
    elif problem == "paginated_orders":
        broker.orders["hasMore"] = True
    elif problem == "contradictory_scope":
        broker.orders["orders"].append({**row, "accountId": "different", "account": {"id": "acc-1"}})
    elif problem == "missing_book":
        broker.orders["orders"].append({k: v for k, v in row.items() if k != "orderBookId"})
    elif problem in {"failed_foreign_book", "unresolved"}:
        broker.orders["orders"].append({**row, "orderBookId": "other",
                                       "status": "REJECTED" if problem == "failed_foreign_book" else "?"})
    elif problem == "partial_history":
        broker.tx["totalCount"] = 3
    elif problem == "provisional":
        broker.tx["transactions"][0]["intraday"] = True
    elif problem == "cancelled":
        broker.tx["transactions"][0]["cancelled"] = True
    elif problem == "missing_date":
        del broker.tx["transactions"][0]["tradeDate"]
    elif problem == "wrong_side":
        broker.tx["transactions"][0]["type"] = "BUY"
    elif problem in {"wrong_account", "wrong_book"}:
        field = "account" if problem == "wrong_account" else "orderbook"
        broker.tx["transactions"][0][field]["id"] = "other"
    elif problem == "duplicate_fill":
        broker.tx["transactions"].append(broker.tx["transactions"][0])
    elif problem == "unlisted_fill":
        args["final_sells"] = sells[:1]
    elif problem == "partial_quantity":
        args["final_sells"] = sells[:1]
        broker.tx["transactions"] = broker.tx["transactions"][:1]
    elif problem == "wrong_tenant":
        args["session_id"] = "other"
    elif problem == "unscoped":
        del args["tenant_session_id"]
    elif problem == "prune":
        args["prune_stale"] = True
    prior = app.position_strategy_registry.lookup("acc-1", "book")
    with pytest.raises((ValueError, RuntimeError)):
        app.execute_mcp_tool("avanza_position_strategy_retire", args)
    assert app.position_strategy_registry.lookup("acc-1", "book") == prior
    assert app.position_strategy_registry.lookup_archive_history(**scope, orderbook_id="book") == []


def test_position_strategy_schema_keeps_audit_exception_holding_only():
    from avanza_mcp.mcp.catalog import MCP_TOOLS

    tool = next(item for item in MCP_TOOLS if item["name"] == "avanza_position_strategy_register_batch")
    item_schema = tool["inputSchema"]["properties"]["items"]["items"]
    exception = item_schema["properties"]["audit_exception"]
    protection = item_schema["properties"]["protection_classification"]

    assert exception["properties"]["rebaseline_authorized"] == {"const": False}
    assert exception["properties"]["allowed_mismatches"]["items"]["enum"] == ["holding"]
    assert "rebaseline_authorized" not in exception["required"]
    assert protection["enum"] == [
        "CALIBRATED_STOP_PROFIT_LADDER",
        "CORE_HOLD_EXCEPTION",
        "MARKER_EXCEPTION",
        "NAMED_EXCEPTION",
        "NON_STOP_ELIGIBLE",
        "REPAIR_REQUIRED",
    ]
    assert "protection_classification" in item_schema["required"]
    assert "protection_reason" in item_schema["required"]
    no_stop = item_schema["properties"]["no_stop_exception_evidence"]
    assert no_stop["additionalProperties"] is False
    assert no_stop["required"] == [
        "decision_at",
        "evidence_as_of",
        "next_review_at",
        "valid_until",
        "gap_risk_statement",
        "evidence_source_ids",
        "protection_choice",
    ]
    assert no_stop["properties"]["protection_choice"]["enum"] == [
        "DELIBERATELY_UNPROTECTED_CORE",
        "TACTICAL_PROFIT_SLICE",
        "WIDER_CALIBRATED_CORE_ROW",
    ]
    non_stop = item_schema["properties"]["non_stop_eligible_evidence"]
    assert non_stop["additionalProperties"] is False
    assert non_stop["required"] == [
        "evidence_as_of",
        "valid_until",
        "capability_statement",
        "evidence_source_ids",
    ]
    assert item_schema["properties"]["protection_target_antal"][
        "exclusiveMinimum"
    ] == 0
    assert item_schema["properties"]["retained_core_antal"]["minimum"] == 0
    pending = item_schema["properties"]["pending_protection"]
    assert set(pending["required"]) == set(pending["properties"]) == {
        "target_sell_antal", "retained_core_antal", "decision_at", "next_review_at", "evidence_source_ids",
    }
    assert not pending["additionalProperties"]
    assert any(branch.get("required") == ["pending_protection"]
               for branch in item_schema["allOf"][0]["then"]["anyOf"])
    reconcile = next(item for item in MCP_TOOLS if item["name"] == "avanza_position_strategy_reconcile_pending")["inputSchema"]
    assert set(reconcile["required"]) == {"tenant_session_id", "account_id", "orderbook_id",
                                          "pending_protection", "protection_reason", "next_gate"}
    assert not reconcile["additionalProperties"] and "verified_proof" not in reconcile["properties"]
    assert reconcile["allOf"][0]["then"]["required"] == ["expected_fingerprint"]
    retire = next(item for item in MCP_TOOLS if item["name"] == "avanza_position_strategy_retire")["inputSchema"]
    assert set(retire["required"]) == {"tenant_session_id", "account_id", "orderbook_id", "final_sells"}
    assert not retire["additionalProperties"] and "prune_stale" not in retire["properties"]
    assert retire["allOf"][0]["then"]["required"] == ["expected_fingerprint"]
    assert item_schema["properties"]["preserve_audit_exception_fingerprint"] == {
        "type": "boolean",
        "default": False,
        "description": (
            "Update semantic plan fields while preserving an existing reviewed "
            "fingerprint and holding-only audit exception. Refuses missing or "
            "changed exception metadata and any non-holding live drift."
        ),
    }


def test_live_stop_schemas_require_strategy_metadata_when_confirmed():
    from avanza_mcp.mcp.catalog import MCP_TOOLS

    tool_map = {tool["name"]: tool for tool in MCP_TOOLS}
    for name in ("avanza_stoploss_set", "avanza_stoploss_delete", "avanza_stoploss_edit"):
        schema = tool_map[name]["inputSchema"]
        condition = schema["allOf"][0]
        assert condition["if"] == {
            "properties": {"confirm": {"const": True}},
            "required": ["confirm"],
        }
        assert condition["then"]["required"] == ["strategy_intent", "strategy_reason"]

    batch_schema = tool_map["avanza_stoploss_set_batch"]["inputSchema"]
    batch_condition = batch_schema["allOf"][0]
    assert batch_condition["if"]["properties"]["confirm"] == {"const": True}
    assert batch_condition["then"]["properties"]["items"]["items"]["required"] == [
        "strategy_intent",
        "strategy_reason",
    ]


def test_mcp_status_can_be_scoped_by_tenant_session_without_switching_active():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self, account_id: str, account_name: str):
            self._account_id = account_id
            self._account_name = account_name

    app = AvanzaTradingTui()
    first = app.register_tenant_session(
        FakeAvanza("acc-1", "Personal"),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Personal"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Personal",
    )
    second = app.register_tenant_session(
        FakeAvanza("acc-2", "Company"),
        {"accounts": [{"id": "acc-2", "name": {"defaultName": "Company"}, "type": "KF", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Company",
    )
    app.load_active_state_from_tenant(first)

    scoped_status = app.execute_mcp_tool("avanza_status", {"tenant_session_id": second.session_id})
    assert scoped_status["active_session_id"] == second.session_id
    assert scoped_status["selected_account_id"] == "acc-2"
    assert scoped_status["selected_account_name"] == "Company"

    # Status scope call should not mutate active TUI context.
    assert app.active_session_id == first.session_id
    assert app.selected_account_id == "acc-1"


def test_mcp_legacy_session_id_alias_scopes_non_paper_tools():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self, account_id: str, account_name: str):
            self._account_id = account_id
            self._account_name = account_name

        def get_overview(self):
            return {
                "accounts": [
                    {
                        "id": self._account_id,
                        "name": {"defaultName": self._account_name},
                        "type": "ISK",
                        "status": "ACTIVE",
                    }
                ]
            }

    app = AvanzaTradingTui()
    first = app.register_tenant_session(
        FakeAvanza("acc-1", "Personal"),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Personal"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Personal",
    )
    second = app.register_tenant_session(
        FakeAvanza("acc-2", "Company"),
        {"accounts": [{"id": "acc-2", "name": {"defaultName": "Company"}, "type": "KF", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Company",
    )
    app.load_active_state_from_tenant(first)

    scoped_accounts = app.execute_mcp_tool("avanza_accounts", {"session_id": second.session_id})
    assert scoped_accounts[0]["ID"] == "acc-2"
    assert scoped_accounts[0]["Name"] == "Company"

    # Legacy scope alias should not mutate active TUI context.
    assert app.active_session_id == first.session_id
    assert app.selected_account_id == "acc-1"


def test_generic_avanza_tools_ignore_tenant_session_scope_argument():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self, label: str):
            self.label = label

        def search_for_stock(self, query, _limit):
            return {
                "stocks": [
                    {
                        "name": f"{self.label} Result ({self.label[:3].upper()})",
                        "id": "1",
                        "tickerSymbol": self.label[:3].upper(),
                        "marketPlaceName": "NASDAQ Stockholm",
                        "countryCode": "SE",
                        "instrumentType": "stock",
                    }
                ]
            }

        def get_market_data(self, _order_book_id):
            return {"quote": {"buy": 100.0, "sell": 100.2, "last": 100.1}}

    app = AvanzaTradingTui()
    first = app.register_tenant_session(
        FakeAvanza("Personal"),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Personal"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Personal",
    )
    second = app.register_tenant_session(
        FakeAvanza("Company"),
        {"accounts": [{"id": "acc-2", "name": {"defaultName": "Company"}, "type": "KF", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Company",
    )
    app.load_active_state_from_tenant(first)

    result = app.execute_mcp_tool("avanza_search_stock", {"query": "x", "tenant_session_id": second.session_id})
    assert result["results"][0]["name"].startswith("Personal")
    assert app.active_session_id == first.session_id


def test_mcp_sessions_list_and_select_session_without_mounted_tui():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self, account_id: str, account_name: str):
            self._account_id = account_id
            self._account_name = account_name

        def get_overview(self):
            return {
                "accounts": [
                    {
                        "id": self._account_id,
                        "name": {"defaultName": self._account_name},
                        "type": "ISK",
                        "status": "ACTIVE",
                    }
                ]
            }

    app = AvanzaTradingTui()
    first = app.register_tenant_session(
        FakeAvanza("acc-1", "Personal"),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Personal"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Personal",
    )
    second = app.register_tenant_session(
        FakeAvanza("acc-2", "Company"),
        {"accounts": [{"id": "acc-2", "name": {"defaultName": "Company"}, "type": "KF", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Company",
    )
    app.load_active_state_from_tenant(first)

    listed = app.execute_mcp_tool("avanza_sessions", {})
    assert listed["sessions_loaded"] == 2
    assert listed["active_session_id"] == first.session_id
    assert {row["session_id"] for row in listed["sessions"]} == {first.session_id, second.session_id}
    assert all("auth_valid" in row and "auth_error" in row for row in listed["sessions"])

    switched = app.execute_mcp_tool("avanza_select_session", {"session_id": second.session_id})
    assert switched["active_session_id"] == second.session_id
    assert app.active_session_id == second.session_id


def test_tui_ignores_stale_account_select_event_after_session_switch():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    overview_one = {
        "accounts": [
            {
                "id": "5227886",
                "name": {"userDefinedName": "Previous"},
                "totalValue": {"value": 1000, "unit": "SEK"},
            }
        ]
    }
    overview_two = {
        "accounts": [
            {
                "id": "7616265",
                "name": {"userDefinedName": "Active"},
                "totalValue": {"value": 2000, "unit": "SEK"},
            }
        ]
    }
    portfolio = {"withOrderbook": [], "withoutOrderbook": []}

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test():
            previous = app.register_tenant_session(FakeAvanza(), overview_one, portfolio, [], [], label="Previous")
            active = app.register_tenant_session(FakeAvanza(), overview_two, portfolio, [], [], label="Active")
            app.load_active_state_from_tenant(active)
            app.query_one("#login-screen").display = False
            app.query_one("#workspace").display = True
            app.apply_accounts_overview({"accounts": app.accounts}, announce=False)

            logs: list[str] = []
            app.write_log = lambda message: logs.append(str(message))  # type: ignore[method-assign]
            stale_event = SimpleNamespace(select=SimpleNamespace(id="account-select"), value=previous.selected_account_id)

            app.on_select_changed(stale_event)

            assert app.selected_account_id == active.selected_account_id
            assert app.query_one("#account-select", Select).value == active.selected_account_id
            assert not any("Account switch failed" in message for message in logs)

    asyncio.run(run_app())


def test_live_refresh_is_deferred_during_mcp_scope():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.active_session_id = "session-1"
    app.selected_account_id = "acc-1"
    app.mcp_scope_depth = 1

    app.refresh_selected_account_live()

    assert app.live_refresh_deferred_by_mcp_scope is True
    assert app.live_refresh_inflight is False
    assert app.live_refresh_thread is None


def test_live_refresh_payload_is_not_applied_during_mcp_scope():
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.active_session_id = "visible-session"
    app.mcp_scope_depth = 1

    calls: list[str] = []
    app.mark_tenant_session_auth_ok = lambda _session_id: calls.append("auth")  # type: ignore[method-assign]
    app.apply_portfolio_data = lambda *args, **kwargs: calls.append("portfolio")  # type: ignore[method-assign]
    app.apply_stoploss_orders_data = lambda *args, **kwargs: calls.append("orders")  # type: ignore[method-assign]
    app._finish_live_refresh_cycle = lambda: calls.append("finish")  # type: ignore[method-assign]

    app._apply_live_refresh_payload({}, {}, {}, [], [], 0.01, "visible-session")

    assert app.live_refresh_deferred_by_mcp_scope is True
    assert calls == ["finish"]


def test_mcp_unauthorized_marks_scoped_session_expired():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class UnauthorizedAvanza:
        def get_overview(self):
            raise HTTPError(
                "https://www.avanza.se/_api/account-overview/overview/categorizedAccounts",
                401,
                "Unauthorized",
                hdrs=None,
                fp=io.BytesIO(b""),
            )

    app = AvanzaTradingTui()
    context = app.register_tenant_session(
        UnauthorizedAvanza(),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Expired"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Expired Session",
    )
    app.load_active_state_from_tenant(context)
    assert context.auth_valid is True

    with pytest.raises(HTTPError):
        app.execute_mcp_tool("avanza_accounts", {"tenant_session_id": context.session_id})

    assert context.auth_valid is False
    assert context.session_id in app.live_refresh_auth_blocked_sessions
    assert "unauthorized" in context.auth_error.lower()

    status = app.execute_mcp_tool("avanza_status", {})
    session_rows = {row["session_id"]: row for row in status["sessions"]}
    assert session_rows[context.session_id]["auth_valid"] is False
    assert "unauthorized" in session_rows[context.session_id]["auth_error"].lower()


def test_background_session_heartbeat_marks_inactive_session_expired(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class HealthyAvanza:
        def get_overview(self):
            return {"accounts": [{"id": "acc-1", "name": {"defaultName": "Healthy"}, "type": "ISK", "status": "ACTIVE"}]}

    class UnauthorizedAvanza:
        def get_overview(self):
            raise HTTPError(
                "https://www.avanza.se/_api/account-overview/overview/categorizedAccounts",
                401,
                "Unauthorized",
                hdrs=None,
                fp=io.BytesIO(b""),
            )

    app = AvanzaTradingTui()
    first = app.register_tenant_session(
        HealthyAvanza(),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Healthy"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Healthy",
    )
    second = app.register_tenant_session(
        UnauthorizedAvanza(),
        {"accounts": [{"id": "acc-2", "name": {"defaultName": "Expired"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Expired",
    )
    app.load_active_state_from_tenant(first)

    monkeypatch.setattr(app, "safe_call_from_thread", lambda callback, *args: (callback(*args), True)[1])
    app._background_session_heartbeat_worker()

    assert first.auth_valid is True
    assert second.auth_valid is False
    assert second.session_id in app.live_refresh_auth_blocked_sessions


def test_background_session_refresh_updates_inactive_cache_without_visible_switch(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class VisibleAvanza:
        def get_overview(self):
            return {"accounts": [{"id": "acc-1", "name": {"defaultName": "Visible"}, "type": "ISK", "status": "ACTIVE"}]}

    class BackgroundAvanza:
        def get_overview(self):
            return {
                "accounts": [
                    {"id": "acc-2", "name": {"defaultName": "Company A"}, "type": "KF", "status": "ACTIVE"},
                    {"id": "acc-3", "name": {"defaultName": "Company B"}, "type": "ISK", "status": "ACTIVE"},
                ]
            }

        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": "pos-2",
                        "account": {"id": "acc-2", "name": "Company A"},
                        "instrument": {"name": "Cached A", "orderbook": {"id": "ob-2"}},
                        "volume": {"value": 4, "unit": "st"},
                    },
                    {
                        "id": "pos-3",
                        "account": {"id": "acc-3", "name": "Company B"},
                        "instrument": {"name": "Cached B", "orderbook": {"id": "ob-3"}},
                        "volume": {"value": 8, "unit": "st"},
                    },
                ],
                "withoutOrderbook": [],
            }

        def get_all_stop_losses(self):
            return [
                {
                    "id": "sl-2",
                    "account": {"id": "acc-2", "name": "Company A"},
                    "orderbook": {"id": "ob-2", "name": "Cached A"},
                    "status": "ACTIVE",
                    "order": {"type": "SELL"},
                },
                {
                    "id": "sl-3",
                    "account": {"id": "acc-3", "name": "Company B"},
                    "orderbook": {"id": "ob-3", "name": "Cached B"},
                    "status": "ACTIVE",
                    "order": {"type": "SELL"},
                },
            ]

        def get_orders(self):
            return {
                "buyOrders": [
                    {
                        "orderId": "ord-2",
                        "accountId": "acc-2",
                        "orderbook": {"id": "ob-2", "name": "Cached A"},
                        "volume": 1,
                        "status": "PENDING",
                    }
                ],
                "sellOrders": [
                    {
                        "orderId": "ord-3",
                        "accountId": "acc-3",
                        "orderbook": {"id": "ob-3", "name": "Cached B"},
                        "volume": 2,
                        "status": "PENDING",
                    }
                ],
            }

    app = AvanzaTradingTui()
    visible = app.register_tenant_session(
        VisibleAvanza(),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Visible"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Visible",
    )
    background = app.register_tenant_session(
        BackgroundAvanza(),
        {"accounts": [{"id": "acc-2", "name": {"defaultName": "Company A"}, "type": "KF", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Background",
    )
    app.load_active_state_from_tenant(visible)

    def fail_activate(*_args, **_kwargs):
        raise AssertionError("background refresh must not activate a visible TUI session")

    app.activate_tenant_session = fail_activate  # type: ignore[method-assign]
    monkeypatch.setattr(app, "safe_call_from_thread", lambda callback, *args: (callback(*args), True)[1])

    app._background_session_heartbeat_worker()

    assert app.active_session_id == visible.session_id
    assert app.selected_account_id == "acc-1"
    assert background.selected_account_id == "acc-2"
    assert sorted(background.account_snapshots) == ["acc-2", "acc-3"]
    assert background.account_snapshots["acc-2"].stoploss_items[0]["id"] == "sl-2"
    assert background.account_snapshots["acc-3"].stoploss_items[0]["id"] == "sl-3"
    assert background.account_snapshots["acc-2"].open_order_items[0]["orderId"] == "ord-2"
    assert background.account_snapshots["acc-3"].open_order_items[0]["orderId"] == "ord-3"
    assert background.latest_stoploss_items[0]["id"] == "sl-2"
    assert background.latest_open_order_items[0]["orderId"] == "ord-2"


def test_mcp_account_scoped_portfolio_uses_matching_tenant_session():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self, account_id: str, stock_name: str, orderbook_id: str):
            self._account_id = account_id
            self._stock_name = stock_name
            self._orderbook_id = orderbook_id

        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": f"pos-{self._account_id}",
                        "account": {"id": self._account_id, "name": self._account_id},
                        "instrument": {"name": self._stock_name, "orderbook": {"id": self._orderbook_id}},
                        "volume": {"value": 1, "unit": "st"},
                        "value": {"value": 100.0, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 90.0, "unit": "SEK"},
                        "acquiredValue": {"value": 90.0, "unit": "SEK"},
                        "lastTradingDayPerformance": {
                            "relative": {"value": 1.0, "unit": "%"},
                            "absolute": {"value": 1.0, "unit": "SEK"},
                        },
                        "profit": {
                            "absolute": {"value": 10.0, "unit": "SEK"},
                            "relative": {"value": 11.11, "unit": "%"},
                        },
                    }
                ],
                "withoutOrderbook": [],
            }

    app = AvanzaTradingTui()
    first = app.register_tenant_session(
        FakeAvanza("acc-1", "Stock A", "ob-a"),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Personal"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Personal",
    )
    second = app.register_tenant_session(
        FakeAvanza("acc-2", "Stock B", "ob-b"),
        {"accounts": [{"id": "acc-2", "name": {"defaultName": "Company"}, "type": "KF", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Company",
    )
    app.load_active_state_from_tenant(first)

    # Exercise a cold scoped read; valid empty login snapshots are cacheable.
    second.account_snapshots["acc-2"].portfolio_refreshed_at = None
    snapshot = app.execute_mcp_tool("avanza_portfolio", {"account_id": "acc-2"})
    assert snapshot["account_id"] == "acc-2"
    assert snapshot["positions"][0]["Stock"] == "Stock B"

    # Scoped execution should not change the currently active session context.
    assert app.active_session_id == first.session_id
    assert app.active_tenant_session() is not None
    assert app.active_tenant_session().selected_account_id == "acc-1"
    assert second.selected_account_id == "acc-2"


def test_mcp_account_scoped_portfolio_does_not_activate_visible_session():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self, account_id: str, stock_name: str, orderbook_id: str):
            self._account_id = account_id
            self._stock_name = stock_name
            self._orderbook_id = orderbook_id

        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": f"pos-{self._account_id}",
                        "account": {"id": self._account_id, "name": self._account_id},
                        "instrument": {"name": self._stock_name, "orderbook": {"id": self._orderbook_id}},
                        "volume": {"value": 1, "unit": "st"},
                        "value": {"value": 100.0, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 90.0, "unit": "SEK"},
                        "acquiredValue": {"value": 90.0, "unit": "SEK"},
                        "lastTradingDayPerformance": {
                            "relative": {"value": 1.0, "unit": "%"},
                            "absolute": {"value": 1.0, "unit": "SEK"},
                        },
                        "profit": {
                            "absolute": {"value": 10.0, "unit": "SEK"},
                            "relative": {"value": 11.11, "unit": "%"},
                        },
                    }
                ],
                "withoutOrderbook": [],
            }

    app = AvanzaTradingTui()
    first = app.register_tenant_session(
        FakeAvanza("acc-1", "Visible Stock", "ob-a"),
        {"accounts": [{"id": "acc-1", "name": {"defaultName": "Visible"}, "type": "ISK", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Visible",
    )
    second = app.register_tenant_session(
        FakeAvanza("acc-2", "Scoped Stock", "ob-b"),
        {"accounts": [{"id": "acc-2", "name": {"defaultName": "Scoped"}, "type": "KF", "status": "ACTIVE"}]},
        {"withOrderbook": [], "withoutOrderbook": []},
        [],
        [],
        label="Scoped",
    )
    app.load_active_state_from_tenant(first)

    def fail_activate(*_args, **_kwargs):
        raise AssertionError("scoped MCP reads must not activate the visible TUI session")

    app.activate_tenant_session = fail_activate  # type: ignore[method-assign]

    second.account_snapshots["acc-2"].portfolio_refreshed_at = None
    snapshot = app.execute_mcp_tool("avanza_portfolio", {"account_id": "acc-2"})

    assert snapshot["account_id"] == "acc-2"
    assert snapshot["positions"][0]["Stock"] == "Scoped Stock"
    assert app.active_session_id == first.session_id
    assert app.selected_account_id == "acc-1"
    assert second.selected_account_id == "acc-2"


def test_mcp_paper_ledger_flow_with_risk_state():
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.avanza = object()
    app.selected_account_id = "acc-1"
    create = app.execute_mcp_tool(
        "avanza_paper_order_set",
        {
            "account_id": "acc-1",
            "order_book_id": "111",
            "instrument": "NVIDIA",
            "order_type": "buy",
            "price": 100.0,
            "valid_until": TEST_VALID_UNTIL,
            "volume": 2,
            "condition": "normal",
            "session_id": "scalp-1",
            "entry_reason": "breakout",
            "fill_immediately": True,
        },
    )
    assert create["paper"] is True
    positions = app.execute_mcp_tool(
        "avanza_paper_positions",
        {"account_id": "acc-1", "session_id": "scalp-1", "active_only": True},
    )
    assert len(positions["positions"]) == 1
    position_id = positions["positions"][0]["position_id"]

    risk = app.execute_mcp_tool(
        "avanza_paper_risk_state",
        {
            "account_id": "acc-1",
            "session_id": "scalp-1",
            "max_open_trades": 1,
            "max_trade_notional_sek": 1000,
            "max_loss_per_trade_sek": 200,
            "max_session_loss_sek": 500,
            "stop_after_consecutive_losses": 2,
        },
    )
    assert risk["open_trade_count"] == 1
    assert risk["can_enter_new_trade"] is False
    assert "max_open_trades" in risk["violations"]

    closed = app.execute_mcp_tool(
        "avanza_paper_order_exit",
        {
            "account_id": "acc-1",
            "position_id": position_id,
            "exit_price": 102.0,
            "session_id": "scalp-1",
            "exit_reason": "target hit",
        },
    )
    assert closed["paper"] is True
    assert closed["trade"]["status"] == "CLOSED"
    trades = app.execute_mcp_tool("avanza_paper_trades", {"account_id": "acc-1", "session_id": "scalp-1"})
    assert len(trades["trades"]) == 1
    summary = app.execute_mcp_tool("avanza_paper_session_summary", {"account_id": "acc-1", "session_id": "scalp-1"})
    assert summary["closed_trades"] == 1


def test_tui_tracks_terminal_resize():
    from avanza_mcp.tui.app import AvanzaTradingTui

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            app.on_resize(events.Resize(Size(120, 40), Size(120, 40)))
            await pilot.pause()

            assert app.last_resize == (120, 40)

    asyncio.run(run_app())


def test_orders_overlay_loads_completed_buy_sell_history():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_transactions_details(self, **_kwargs):
            return {
                "transactions": [
                    {
                        "tradeDate": "2026-05-01",
                        "type": "BUY",
                        "instrumentName": "Broadcom",
                        "volume": {"value": 4, "unit": "st"},
                        "priceInTransactionCurrency": {"value": 200, "unit": "USD"},
                        "amount": {"value": 800, "unit": "USD"},
                        "result": {"value": 12, "unit": "SEK"},
                        "account": {"id": "acc-1", "name": "Trading"},
                    },
                    {
                        "tradeDate": "2026-05-01",
                        "type": "DIVIDEND",
                        "instrumentName": "Broadcom",
                        "account": {"id": "acc-1", "name": "Trading"},
                    },
                ]
            }

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            app.avanza = FakeAvanza()
            app.selected_account_id = "acc-1"
            app.open_orders_overlay()
            await pilot.pause()
            table = app.query_one("#orders-history-table", DataTable)
            assert app.query_one("#orders-overlay").display is True
            assert table.row_count == 1
            assert table.get_row_at(0)[2] == "Broadcom"

    asyncio.run(run_app())


def test_transactions_overlay_loads_account_transactions():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_transactions_details(self, **_kwargs):
            return {
                "transactions": [
                    {
                        "tradeDate": "2026-05-01",
                        "type": "DEPOSIT",
                        "description": "Deposit",
                        "amount": {"value": 100000, "unit": "SEK"},
                        "account": {"id": "acc-1", "name": "Trading"},
                    },
                    {
                        "tradeDate": "2026-05-01",
                        "type": "SELL",
                        "instrumentName": "Apple",
                        "volume": {"value": 2, "unit": "st"},
                        "priceInTransactionCurrency": {"value": 270, "unit": "USD"},
                        "amount": {"value": 540, "unit": "USD"},
                        "result": {"value": 25, "unit": "SEK"},
                        "isin": "US0378331005",
                        "account": {"id": "acc-1", "name": "Trading"},
                    },
                ]
            }

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            app.avanza = FakeAvanza()
            app.selected_account_id = "acc-1"
            app.open_transactions_overlay()
            await pilot.pause()
            table = app.query_one("#transactions-history-table", DataTable)
            assert app.query_one("#transactions-overlay").display is True
            assert table.row_count == 2
            assert table.get_row_at(0)[2] in {"DEPOSIT", "SELL"}

    asyncio.run(run_app())


def test_load_mcp_session_requires_existing_session_file(tmp_path):
    with pytest.raises(RuntimeError):
        load_mcp_session(tmp_path / "missing-session.json")


def test_mcp_session_keychain_storage_mode(monkeypatch, tmp_path):
    from avanza_mcp.mcp.proxy import load_mcp_session
    from avanza_mcp.mcp.server import remove_mcp_session_file, write_mcp_session_file

    session_path = tmp_path / "mcp-session.json"
    monkeypatch.setenv("AVANZA_MCP_SESSION_BACKEND", "keychain")
    monkeypatch.setattr("avanza_mcp.external.tradingview_session.tradingview_keychain_supported", lambda: True)

    store: dict[str, str] = {}

    def fake_set(path, token):
        store[str(path)] = token
        return True, ""

    def fake_get(path):
        return store.get(str(path), "")

    def fake_delete(path):
        return (store.pop(str(path), None) is not None), ""

    monkeypatch.setattr("avanza_mcp.mcp.server.mcp_keychain_set_token", fake_set)
    monkeypatch.setattr("avanza_mcp.mcp.server.mcp_keychain_get_token", fake_get)
    monkeypatch.setattr("avanza_mcp.mcp.server.mcp_keychain_delete_token", fake_delete)

    write_mcp_session_file(
        session_path,
        {
            "url": "http://127.0.0.1:62000",
            "token": "super-secret-token",
            "read_write": False,
            "created_at": "2026-05-04T00:00:00",
            "proxy_command": "python avanza_cli.py mcp",
        },
    )
    metadata = json.loads(session_path.read_text(encoding="utf-8"))
    assert metadata["storage"] == "keychain"
    assert metadata["backend"] == "keychain"
    assert "token" not in metadata

    session = load_mcp_session(session_path)
    assert session["url"] == "http://127.0.0.1:62000"
    assert session["token"] == "super-secret-token"

    remove_mcp_session_file(session_path)
    assert not session_path.exists()
    assert store == {}


def test_call_mcp_bridge_handles_non_json_http_error(monkeypatch):
    import urllib.error

    class FakeHttpError(urllib.error.HTTPError):
        def __init__(self):
            super().__init__("http://127.0.0.1/call", 500, "boom", hdrs=None, fp=io.BytesIO(b"internal error"))

    def fake_urlopen(_request, timeout):
        raise FakeHttpError()

    monkeypatch.setattr("avanza_mcp.mcp.proxy.urlopen", fake_urlopen)
    payload = call_mcp_bridge({"url": "http://127.0.0.1", "token": "x"}, "avanza_status", {})
    assert payload["ok"] is False
    assert payload["error"] == "internal error"


def test_mcp_stdio_lists_tools_without_tui_session_file(tmp_path):
    request_stream = io.BytesIO()
    write_mcp_message(
        request_stream,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    write_mcp_message(
        request_stream,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )

    process = subprocess.Popen(
        [
            sys.executable,
            "avanza_cli.py",
            "mcp",
            "--session-file",
            str(tmp_path / "missing-session.json"),
        ],
        cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    output, error = process.communicate(request_stream.getvalue(), timeout=5)

    assert process.returncode == 0, error.decode()
    response_stream = io.BytesIO(output)
    initialize = read_mcp_message(response_stream)
    tools = read_mcp_message(response_stream)

    assert initialize["result"]["serverInfo"]["name"] == "avanza_cli"
    assert any(tool["name"] == "avanza_status" for tool in tools["result"]["tools"])
    tool_map = {tool["name"]: tool for tool in tools["result"]["tools"]}
    chart_bundle = tool_map["avanza_instrument_chart_bundle"]
    assert chart_bundle["annotations"]["readOnlyHint"] is True
    assert chart_bundle["inputSchema"]["properties"]["include_private_markers"]["default"] is False
    portfolio_properties = tool_map["avanza_portfolio"]["inputSchema"]["properties"]
    assert "tenant_session_id" in portfolio_properties
    assert "session_id" in portfolio_properties
    paper_set_properties = tool_map["avanza_paper_order_set"]["inputSchema"]["properties"]
    assert "tenant_session_id" in paper_set_properties
    assert "session_id" in paper_set_properties
    movers_properties = tool_map["avanza_market_movers"]["inputSchema"]["properties"]
    assert "tenant_session_id" not in movers_properties
    assert "session_id" not in movers_properties
    protection_properties = tool_map["avanza_protection_gaps"]["inputSchema"]["properties"]
    assert "coverage_targets" in protection_properties
    assert "coverage_target_percent" in protection_properties
    assert (
        protection_properties["coverage_targets"]["items"]["properties"]["strategy_intent"]["enum"]
        == [
            "PROFIT_PROTECTION",
            "RISK_OFF_EXIT",
            "SPECIAL_APPROVED",
            "TACTICAL_HARVEST",
            "THESIS_BREAK_EXIT",
        ]
    )
    assert any(tool["name"] == "avanza_account_performance" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_instrument_chart" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_account_cost_attribution" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_frozen_holdings_attribution" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_live_snapshot" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_open_orders" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_open_orders_raw" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_ongoing_orders" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_paper_stoploss_set" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_paper_order_set" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_order_set" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_open_order_edit" for tool in tools["result"]["tools"])
    assert any(tool["name"] == "avanza_open_order_cancel" for tool in tools["result"]["tools"])
    stop_delete_properties = tool_map["avanza_stoploss_delete"]["inputSchema"]["properties"]
    assert "strategy_intent" in stop_delete_properties
    assert "strategy_reason" in stop_delete_properties
    paper_stop = tool_map["avanza_paper_stoploss_set"]["inputSchema"]
    assert {"strategy_intent", "strategy_reason"}.issubset(set(paper_stop["required"]))


def test_tui_sorts_table_when_header_is_clicked():
    from avanza_mcp.tui.app import AvanzaTradingTui

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            table = app.query_one("#portfolio-table", DataTable)
            table.add_row(
                "Beta", trade_action_badge("buy"), trade_action_badge("sell"),
                "ob-2", "1 st", Text("2,000.00 SEK"), "", "", "", "", "", "Yes",
            )
            table.add_row(
                "Alpha", trade_action_badge("buy"), trade_action_badge("sell"),
                "ob-1", "1 st", Text("1,000.00 SEK"), "", "", "", "", "", "No",
            )
            value_column = next(
                key for key, column in table.columns.items()
                if getattr(column.label, "plain", str(column.label)) == "Value"
            )
            label = table.columns[value_column].label

            app.on_data_table_header_selected(DataTable.HeaderSelected(table, value_column, 3, label))
            await pilot.pause()
            assert table.get_row_at(0)[0] == "Alpha"

            app.on_data_table_header_selected(DataTable.HeaderSelected(table, value_column, 3, label))
            await pilot.pause()
            assert table.get_row_at(0)[0] == "Beta"

    asyncio.run(run_app())


def test_mcp_account_performance_uses_selected_account_and_period_mapping():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.calls = []

        def get_account_performance_chart_data(self, url_parameters_ids, time_period):
            self.calls.append((url_parameters_ids, time_period))
            return {
                "timePeriod": "ALL_TIME",
                "absoluteSeries": [
                    {
                        "performance": {"value": 100.0, "unit": "SEK", "unitType": "MONETARY"},
                        "timestamp": 1711929600000,
                    },
                    {
                        "performance": {"value": 819745.35, "unit": "SEK", "unitType": "MONETARY"},
                        "timestamp": 1777586400000,
                    },
                ],
                "relativeSeries": [
                    {
                        "performance": {"value": 1.2, "unit": "percentage", "unitType": "PERCENTAGE"},
                        "timestamp": 1711929600000,
                    },
                    {
                        "performance": {"value": 224.406418, "unit": "percentage", "unitType": "PERCENTAGE"},
                        "timestamp": 1777586400000,
                    },
                ],
                "valueSeries": [
                    {
                        "performance": {"value": 900_000.0, "unit": "SEK", "unitType": "MONETARY"},
                        "timestamp": 1711929600000,
                    },
                    {
                        "performance": {"value": 1_173_126.31, "unit": "SEK", "unitType": "MONETARY"},
                        "timestamp": 1777759200000,
                    },
                ],
            }

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-2"
    app.accounts = [
        {
            "id": "acc-2",
            "urlParameterId": "scrambled-acc-2",
            "name": {"defaultName": "ISK", "userDefinedName": "Trading"},
            "type": "ISK",
        }
    ]

    result = app.execute_mcp_tool("avanza_account_performance", {})
    assert app.avanza.calls[0][0] == ["scrambled-acc-2"]
    assert app.avanza.calls[0][1] == TimePeriod.ALL_TIME
    assert result["account_id"] == "acc-2"
    assert result["period"] == "SINCE_START"
    assert result["raw_period"] == "ALL_TIME"
    assert result["development_absolute"]["value"] == pytest.approx(819745.35)
    assert result["development_absolute"]["unit"] == "SEK"
    assert result["development_relative"]["value"] == pytest.approx(224.406418)
    assert result["development_relative"]["unit"] == "%"
    assert len(result["chart_points"]) == 3
    assert result["chart_points"][-1]["account_value"]["value"] == pytest.approx(1_173_126.31)
    assert result["chart_points"][0]["development_absolute"]["value"] == pytest.approx(100.0)
    assert result["chart_points"][0]["development_relative"]["value"] == pytest.approx(1.2)
    assert result["deposits"] is None
    assert result["withdrawals"] is None
    assert result["dividends"] is None


def test_mcp_account_performance_allows_explicit_account_and_period():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.calls = []

        def get_account_performance_chart_data(self, url_parameters_ids, time_period):
            self.calls.append((url_parameters_ids, time_period))
            return {"chartData": [[1711929600000, 1000], [1712016000000, 1100]]}

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-1"
    app.accounts = [
        {
            "id": "acc-1",
            "urlParameterId": "scrambled-acc-1",
            "name": {"defaultName": "ISK", "userDefinedName": "Main"},
            "type": "ISK",
        }
    ]

    result = app.execute_mcp_tool(
        "avanza_account_performance",
        {"account_id": "acc-1", "period": "YEAR_TO_DATE"},
    )
    assert app.avanza.calls[0][0] == ["scrambled-acc-1"]
    assert app.avanza.calls[0][1] == TimePeriod.THIS_YEAR
    assert result["period"] == "YEAR_TO_DATE"
    assert result["raw_period"] == "THIS_YEAR"
    assert result["development_absolute"]["value"] == 100.0


def test_mcp_instrument_chart_normalizes_daily_ohlc_and_stockholm_date():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.calls = []

        def get_chart_data(self, orderbook_id, period, resolution):
            self.calls.append((orderbook_id, period, resolution))
            return {
                "ohlc": [
                    {
                        "timestamp": 1778018400000,
                        "open": 100.0,
                        "high": 105.0,
                        "low": 99.0,
                        "close": 104.0,
                        "totalVolumeTraded": 1234,
                    }
                ],
                "metadata": {"resolution": Resolution.DAY},
                "from": "2026-05-06",
                "to": "2026-08-03",
                "previousClosingPrice": 98.0,
            }

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()

    result = app.execute_mcp_tool(
        "avanza_instrument_chart",
        {"orderbook_id": "4478", "period": "THREE_MONTHS", "resolution": "DAY"},
    )

    assert app.avanza.calls == [("4478", TimePeriod.THREE_MONTHS, Resolution.DAY)]
    assert result["orderbook_id"] == "4478"
    assert result["period"] == "THREE_MONTHS"
    assert result["resolution"] == "DAY"
    assert result["point_count"] == 1
    assert result["points"][0] == {
        "timestamp": 1778018400000,
        "date": "2026-05-06",
        "open": 100.0,
        "high": 105.0,
        "low": 99.0,
        "close": 104.0,
        "volume": 1234.0,
    }


def test_mcp_instrument_chart_rejects_unknown_resolution():
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.avanza = object()

    with pytest.raises(ValueError, match="Invalid chart resolution"):
        app.execute_mcp_tool(
            "avanza_instrument_chart",
            {"orderbook_id": "4478", "period": "THREE_MONTHS", "resolution": "FORTNIGHT"},
        )


def test_mcp_account_cost_attribution_fetches_exact_account_history():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def __init__(self):
            self.transaction_calls = []

        def get_account_performance_chart_data(self, account_ids, period):
            assert account_ids == ["scrambled-acc-1"]
            assert period == TimePeriod.THREE_MONTHS
            return {
                "absoluteSeries": [
                    {"timestamp": 1778018400000, "performance": {"value": 0.0, "unit": "SEK"}},
                    {"timestamp": 1778104800000, "performance": {"value": -10.0, "unit": "SEK"}},
                    {"timestamp": 1778191200000, "performance": {"value": -20.0, "unit": "SEK"}},
                ],
                "relativeSeries": [
                    {"timestamp": 1778018400000, "performance": {"value": 0.0, "unit": "percentage"}},
                    {"timestamp": 1778104800000, "performance": {"value": -1.0, "unit": "percentage"}},
                    {"timestamp": 1778191200000, "performance": {"value": -2.0, "unit": "percentage"}},
                ],
                "valueSeries": [
                    {"timestamp": 1778018400000, "performance": {"value": 1000.0, "unit": "SEK"}},
                    {"timestamp": 1778104800000, "performance": {"value": 990.0, "unit": "SEK"}},
                    {"timestamp": 1778191200000, "performance": {"value": 980.0, "unit": "SEK"}},
                ],
            }

        def get_transactions_details(
            self,
            transaction_details_types=None,
            transactions_from=None,
            transactions_to=None,
            isin=None,
            max_elements=1000,
        ):
            self.transaction_calls.append(
                (transaction_details_types, transactions_from, transactions_to, isin, max_elements)
            )
            if TransactionsDetailsType.BUY not in transaction_details_types:
                return {"firstTransactionDate": "2020-01-01", "transactions": []}
            row = {
                "id": "booking-1", "intraday": False, "cancelled": False,
                "tradeDate": "2026-05-07",
                "account": {"id": "acc-1", "name": "Main"},
                "instrumentName": "Example Inc",
                "type": "BUY",
                "volume": {"value": 1, "unit": "st"},
                "priceInTransactionCurrency": {"value": 1000, "unit": "SEK"},
                "amount": {"value": -1000, "unit": "SEK"},
                "commission": {"value": 10, "unit": "SEK"},
                "isin": "US0000000001",
            }
            return {
                "firstTransactionDate": "2020-01-01",
                "transactions": [
                    row, dict(row), dict(row, id="booking-2"),
                    dict(row, account={"id": "other-account", "name": "Main"}),
                ],
            }

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-1"
    app.accounts = [
        {
            "id": "acc-1",
            "urlParameterId": "scrambled-acc-1",
            "name": "Main",
            "type": "ISK",
        }
    ]

    result = app.execute_mcp_tool(
        "avanza_account_cost_attribution",
        {
            "account_id": "acc-1",
            "period": "THREE_MONTHS",
            "start_date": "2026-05-06",
            "fx_fee_rate": 0.0025,
            "top_cost_days": 5,
        },
    )

    assert result["account_id"] == "acc-1"
    assert result["window"] == {"start": "2026-05-06", "end": "2026-05-08", "performance_points": 3}
    assert result["returns"]["actual_percent"] == pytest.approx(-2.0)
    assert result["costs"]["posted_commission_sek"] == pytest.approx(20.0)
    assert result["costs"]["turnover_sek"] == pytest.approx(2000.0)
    assert result["costs"]["raw_transaction_rows"] == 3
    assert result["costs"]["deduplicated_transaction_rows"] == 2
    assert result["lineage"]["transaction_truncation_risk"] is False
    assert len(app.avanza.transaction_calls) == 2


def test_tradingview_symbol_snapshot_uses_scanner_and_recommendation_labels(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_symbol_snapshot

    def fake_fetch_json(url, **kwargs):
        assert "scanner.tradingview.com/america/scan" in url
        return {
            "totalCount": 1,
            "data": [
                {
                    "s": "NASDAQ:AAPL",
                    "d": [
                        "AAPL",
                        "Apple Inc.",
                        "NASDAQ",
                        "Electronic Technology",
                        "Telecommunications Equipment",
                        280.14,
                        3.24,
                        8.79,
                        79_000_000,
                        4_100_000_000_000,
                        "USD",
                        287.22,
                        278.37,
                        278.855,
                        2.7,
                        10.2,
                        9.7,
                        1.1,
                        2.9,
                        33.9,
                        0.60,
                        0.93,
                        0.27,
                        66.4,
                        4.3,
                        3.4,
                        74.4,
                        72.0,
                    ],
                }
            ],
        }

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)
    snapshot = tradingview_symbol_snapshot("AAPL", exchange="NASDAQ", market="america")

    assert snapshot["symbol"] == "NASDAQ:AAPL"
    assert snapshot["fallback_used"] is False
    assert snapshot["analytics"]["close"] == 280.14
    assert snapshot["technicals"]["overall_score"] == 0.60
    assert snapshot["technicals"]["overall_label"] == "Strong Buy"
    assert snapshot["technicals"]["moving_average_label"] == "Strong Buy"
    assert snapshot["unsafe_for_execution"] is False


def test_tradingview_scan_normalizes_us_market_alias(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_scan

    captured_urls: list[str] = []

    def fake_fetch_json(url, **kwargs):
        captured_urls.append(url)
        return {"totalCount": 0, "data": []}

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)

    snapshot = tradingview_scan(symbols=["NASDAQ:AAPL"], columns=["close"], market="US")

    assert captured_urls == ["https://scanner.tradingview.com/america/scan"]
    assert snapshot["market"] == "america"


def test_tradingview_normalizes_euronext_paris_exchange_aliases():
    from avanza_mcp.external.tradingview_data import normalize_tv_symbol, tradingview_symbol_attempts

    assert normalize_tv_symbol("AIR", "Euronext Paris") == "EURONEXT:AIR"
    assert normalize_tv_symbol("EPA:AIR") == "EURONEXT:AIR"
    assert tradingview_symbol_attempts("AIR", exchange="EPA", market="france")[0] == ("EURONEXT:AIR", "france")


def test_tradingview_symbol_full_snapshot_returns_rich_payload(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_symbol_full_snapshot

    scanner_calls: list[list[str]] = []

    def fake_fetch_json(url, **kwargs):
        payload = kwargs.get("payload", {})
        columns = list(payload.get("columns", []))
        scanner_calls.append(columns)
        if len(scanner_calls) == 1:
            return {"totalCount": 0, "data": None, "error": 'Unknown field "SMA100"'}
        values = []
        for column in columns:
            if column == "name":
                values.append("AAPL")
            elif column == "description":
                values.append("Apple Inc.")
            elif column == "exchange":
                values.append("NASDAQ")
            elif column == "close":
                values.append(280.14)
            elif column == "Recommend.All":
                values.append(0.62)
            elif column == "Recommend.MA":
                values.append(0.80)
            elif column == "Recommend.Other":
                values.append(0.10)
            else:
                values.append(None)
        return {"totalCount": 1, "data": [{"s": "NASDAQ:AAPL", "d": values}]}

    def fake_fetch_text(url, **kwargs):
        return """
        <html>
          <head>
            <title>Apple Inc. (AAPL) Stock Price | TradingView</title>
            <meta name="description" content="AAPL overview page">
            <link rel="canonical" href="https://www.tradingview.com/symbols/NASDAQ-AAPL/">
          </head>
          <body>
            <script>window.initData.symbolInfo = {"pro_symbol":"NASDAQ:AAPL","exchange":"NASDAQ","short_description":"Apple Inc.","flag":"us"};\n</script>
            <script type="application/ld+json">{"@context":"https://schema.org","@type":"FinancialProduct","name":"Apple Inc."}</script>
            <a href="/symbols/NASDAQ-MSFT/">MSFT</a>
            <a href="/symbols/NASDAQ-NVDA/">NVDA</a>
          </body>
        </html>
        """

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)
    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_text", fake_fetch_text)
    snapshot = tradingview_symbol_full_snapshot("AAPL", exchange="NASDAQ", market="america")

    assert snapshot["symbol"] == "NASDAQ:AAPL"
    assert snapshot["fallback_used"] is False
    assert snapshot["analytics"]["close"] == 280.14
    assert snapshot["technicals"]["overall_label"] == "Strong Buy"
    assert snapshot["profile"]["symbol_info"]["pro_symbol"] == "NASDAQ:AAPL"
    assert "NASDAQ:MSFT" in snapshot["related_symbols"]
    assert "SMA100" in snapshot["unsupported_fields"]
    assert snapshot["source"] == "tradingview-scanner+profile-html"
    assert len(scanner_calls) >= 2


def test_tradingview_symbol_snapshot_falls_back_to_crypto_market_for_ethusd(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_symbol_snapshot

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_fetch_json(url, **kwargs):
        payload = kwargs.get("payload", {})
        calls.append((url, payload))
        ticker = payload.get("symbols", {}).get("tickers", [""])[0]
        if "scanner.tradingview.com/america/scan" in url and ticker == "NASDAQ:ETHUSD":
            raise HTTPError(url, 400, "Bad Request", hdrs=None, fp=io.BytesIO(b'{"error":"bad request"}'))
        if "scanner.tradingview.com/crypto/scan" in url and ticker in {"CRYPTO:ETHUSD", "BITSTAMP:ETHUSD", "COINBASE:ETHUSD"}:
            return {
                "totalCount": 1,
                "data": [
                    {
                        "s": ticker,
                        "d": [
                            "Ethereum / U.S. Dollar",
                            "ETHUSD",
                            "CRYPTO",
                            "Crypto",
                            "Layer 1",
                            3123.45,
                            1.1,
                            34.0,
                            123456.0,
                            0.0,
                            "USD",
                            3200.0,
                            3000.0,
                            3050.0,
                            3.0,
                            7.0,
                            10.0,
                            22.0,
                            30.0,
                            70.0,
                            0.55,
                            0.40,
                            0.10,
                            60.0,
                            1.0,
                            1.0,
                            60.0,
                            50.0,
                        ],
                    }
                ],
            }
        return {"totalCount": 0, "data": []}

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)
    snapshot = tradingview_symbol_snapshot("ETHUSD", exchange="NASDAQ", market="america")

    assert snapshot["fallback_used"] is True
    assert snapshot["symbol"].endswith(":ETHUSD")
    assert snapshot["market"] == "crypto"
    assert snapshot["technicals"]["overall_label"] in {"Buy", "Strong Buy"}
    assert any("america/scan" in url for url, _ in calls)
    assert any("crypto/scan" in url for url, _ in calls)


def test_tradingview_symbol_snapshot_crypto_recovers_from_unknown_field_400(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_symbol_snapshot

    def fake_fetch_json(url, **kwargs):
        payload = kwargs.get("payload", {})
        columns = list(payload.get("columns", []))
        ticker = payload.get("symbols", {}).get("tickers", [""])[0]
        if "scanner.tradingview.com/america/scan" in url and ticker == "NASDAQ:ETHUSD":
            raise HTTPError(url, 400, "Bad Request", hdrs=None, fp=io.BytesIO(b'{"error":"bad request"}'))
        if "scanner.tradingview.com/crypto/scan" in url:
            if "industry" in columns:
                raise HTTPError(
                    url,
                    400,
                    "Bad Request",
                    hdrs=None,
                    fp=io.BytesIO(b'{"totalCount":0,"error":"Unknown field \\"industry\\"","data":null}'),
                )
            if ticker not in {"BITSTAMP:ETHUSD", "COINBASE:ETHUSD", "KRAKEN:ETHUSD", "BINANCE:ETHUSDT"}:
                return {"totalCount": 0, "data": []}
            values = []
            for column in columns:
                if column == "name":
                    values.append("Ethereum / U.S. Dollar")
                elif column == "description":
                    values.append("ETHUSD")
                elif column == "exchange":
                    values.append("BITSTAMP")
                elif column == "close":
                    values.append(1983.43)
                elif column == "Recommend.All":
                    values.append(0.36)
                elif column == "Recommend.MA":
                    values.append(0.22)
                elif column == "Recommend.Other":
                    values.append(0.11)
                else:
                    values.append(None)
            return {"totalCount": 1, "data": [{"s": "BITSTAMP:ETHUSD", "d": values}]}
        return {"totalCount": 0, "data": []}

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)
    snapshot = tradingview_symbol_snapshot("ETHUSD", exchange="NASDAQ", market="america")

    assert snapshot["fallback_used"] is True
    assert snapshot["symbol"].endswith(":ETHUSD")
    assert snapshot["market"] == "crypto"
    assert "industry" in snapshot["unsupported_fields"]
    assert snapshot["analytics"]["close"] == 1983.43
    assert snapshot["technicals"]["overall_label"] in {"Buy", "Strong Buy"}


def test_tradingview_field_fallback_cache_skips_known_unsupported_fields(monkeypatch):
    from avanza_mcp.external.tradingview_data import TRADINGVIEW_UNSUPPORTED_FIELD_CACHE, tradingview_scan_with_field_fallback

    TRADINGVIEW_UNSUPPORTED_FIELD_CACHE.clear()
    calls: list[list[str]] = []

    def fake_scan(*, symbols, columns, market, **kwargs):
        calls.append(list(columns))
        if "Bad.Field" in columns:
            return {"error": 'Unknown field "Bad.Field"', "rows": [], "total_count": 0}
        return {"error": None, "rows": [{"name": "AAPL", "close": 10.0}], "total_count": 1}

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_scan", fake_scan)

    first, first_unsupported = tradingview_scan_with_field_fallback(
        symbols=["NASDAQ:AAPL"],
        fields=["name", "Bad.Field", "close"],
        market="america",
    )
    second, second_unsupported = tradingview_scan_with_field_fallback(
        symbols=["NASDAQ:MSFT"],
        fields=["name", "Bad.Field", "close"],
        market="america",
    )

    assert first["rows"][0]["name"] == "AAPL"
    assert first_unsupported == ["Bad.Field"]
    assert second_unsupported == ["Bad.Field"]
    assert calls[0] == ["name", "Bad.Field", "close"]
    assert calls[-1] == ["name", "close"]
    TRADINGVIEW_UNSUPPORTED_FIELD_CACHE.clear()


def test_tradingview_symbol_attempts_for_qualified_symbols_include_market_and_exchange_fallbacks():
    from avanza_mcp.external.tradingview_data import tradingview_symbol_attempts

    attempts = tradingview_symbol_attempts("LSE:BA.", exchange="NASDAQ", market="america")
    assert ("LSE:BA.", "america") in attempts
    assert ("LSE:BA.", "uk") in attempts

    us_attempts = tradingview_symbol_attempts("NASDAQ:W", exchange="NASDAQ", market="america")
    assert ("NASDAQ:W", "america") in us_attempts
    assert any(symbol == "NYSE:W" for symbol, _ in us_attempts)


def test_tradingview_symbol_snapshot_falls_back_from_america_to_exchange_market(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_symbol_snapshot

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_fetch_json(url, **kwargs):
        payload = kwargs.get("payload", {})
        calls.append((url, payload))
        ticker = payload.get("symbols", {}).get("tickers", [""])[0]
        if "scanner.tradingview.com/america/scan" in url and ticker == "LSE:BA.":
            raise HTTPError(url, 400, "Bad Request", hdrs=None, fp=io.BytesIO(b'{"error":"bad request"}'))
        if "scanner.tradingview.com/uk/scan" in url and ticker == "LSE:BA.":
            return {
                "totalCount": 1,
                "data": [
                    {
                        "s": "LSE:BA.",
                        "d": [
                            "BA.",
                            "BAE Systems plc",
                            "LSE",
                            "Electronic Technology",
                            "Aerospace & Defense",
                            16.43,
                            1.82,
                            0.29,
                            15_500_000,
                            49_300_000_000,
                            "GBP",
                            16.52,
                            16.08,
                            16.14,
                            2.9,
                            -4.3,
                            -8.4,
                            5.1,
                            49.6,
                            39.5,
                            0.18,
                            0.12,
                            0.07,
                            58.0,
                            0.5,
                            0.4,
                            61.0,
                            52.0,
                        ],
                    }
                ],
            }
        return {"totalCount": 0, "data": []}

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)
    snapshot = tradingview_symbol_snapshot("LSE:BA.", exchange="NASDAQ", market="america")

    assert snapshot["fallback_used"] is True
    assert snapshot["symbol"] == "LSE:BA."
    assert snapshot["market"] == "uk"
    assert snapshot["technicals"]["overall_label"] in {"Buy", "Neutral", "Strong Buy"}
    assert any("america/scan" in url for url, _ in calls)
    assert any("uk/scan" in url for url, _ in calls)


def test_tradingview_preopen_symbol_snapshot_normalizes_extended_hours(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_preopen_symbol_snapshot

    def fake_full(symbol, **kwargs):
        return {
            "symbol": "NASDAQ:SNDK",
            "market": kwargs.get("market"),
            "requested_symbol": symbol,
            "requested_exchange": kwargs.get("exchange"),
            "as_of": "2026-07-02T10:00:00+00:00",
            "analytics": {
                "name": "SNDK",
                "description": "Sandisk Corp",
                "exchange": "NASDAQ",
                "close": 100.0,
                "change": -10.0,
                "change_abs": -11.11,
                "premarket_close": 104.0,
                "premarket_high": 105.0,
                "premarket_low": 101.0,
                "open": 99.0,
                "high": 112.0,
                "low": 97.0,
                "volume": 2_500_000,
                "relative_volume_10d_calc": 1.8,
                "Value.Traded": 250_000_000,
                "market_cap_basic": 15_000_000_000,
                "Recommend.All": 0.42,
                "Recommend.MA": 0.72,
                "Recommend.Other": -0.12,
                "RSI": 54.1,
                "MACD.macd": 1.2,
                "MACD.signal": 0.9,
                "Stoch.K": 68.5,
                "ADX": 37.8,
                "EMA20": 96.0,
                "SMA20": 95.5,
                "VWMA": 95.8,
                "update_mode": "delayed_streaming_900",
                "earnings_release_next_date": "2026-08-13",
            },
            "technicals": {
                "overall_score": 0.42,
                "overall_label": "Buy",
                "moving_average_score": 0.72,
                "moving_average_label": "Strong Buy",
                "oscillator_score": -0.12,
                "oscillator_label": "Sell",
            },
            "unsupported_fields": [],
        }

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_symbol_full_snapshot", fake_full)

    snapshot = tradingview_preopen_symbol_snapshot("SNDK", exchange="NASDAQ", market="america", authenticated=True)

    assert snapshot["symbol"] == "NASDAQ:SNDK"
    assert snapshot["quote"]["regular_close"] == 100.0
    assert snapshot["quote"]["premarket_price"] == 104.0
    assert snapshot["quote"]["premarket_change_abs"] == 4.0
    assert snapshot["quote"]["premarket_change_pct"] == 4.0
    assert "delayed_streaming_900" in snapshot["quote"]["freshness_warning"]
    assert snapshot["technicals"]["moving_average_label"] == "Strong Buy"
    assert snapshot["levels"]["ema20"] == 96.0
    assert snapshot["events"]["next_earnings_date"] == "2026-08-13"


def test_tradingview_preopen_batch_snapshot_preserves_order_and_errors(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_preopen_batch_snapshot

    calls: list[list[str]] = []

    def fake_scan(*, symbols, fields, market, **kwargs):
        calls.append(list(symbols))
        rows = []
        for symbol in symbols:
            if symbol == "NASDAQ:CRWD":
                continue
            token = symbol.split(":", 1)[1]
            rows.append(
                {
                    "name": token,
                    "exchange": "NASDAQ",
                    "close": 10.0,
                    "premarket_close": 11.0,
                    "Recommend.All": 0.1,
                }
            )
        return {"rows": rows, "total_count": len(rows), "market": market}, []

    def fake_single(symbol, **kwargs):
        raise RuntimeError(f"{symbol} unavailable")

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_scan_with_field_fallback", fake_scan)
    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_preopen_symbol_snapshot", fake_single)

    batch = tradingview_preopen_batch_snapshot(
        [{"symbol": "SNDK", "exchange": "NASDAQ"}, {"symbol": "CRWD", "exchange": "NASDAQ"}, "MU"],
        authenticated=False,
        compact=True,
    )

    assert [row["index"] for row in batch["rows"]] == [0, 1, 2]
    assert batch["rows"][0]["symbol"] == "NASDAQ:SNDK"
    assert batch["rows"][1]["ok"] is False
    assert batch["rows"][2]["symbol"] == "NASDAQ:MU"
    assert batch["error_count"] == 1
    assert batch["unsafe_for_execution"] is True
    assert batch["batch_mode"] == "bulk_scanner"
    assert batch["fallback_count"] == 1
    assert calls == [["NASDAQ:SNDK", "NASDAQ:CRWD", "NASDAQ:MU"]]


def test_tradingview_preopen_batch_snapshot_chunks_large_requests(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_preopen_batch_snapshot

    calls: list[list[str]] = []

    def fake_scan(*, symbols, fields, market, **kwargs):
        calls.append(list(symbols))
        return {
            "rows": [
                {
                    "name": symbol.split(":", 1)[1],
                    "exchange": symbol.split(":", 1)[0],
                    "close": 10.0,
                    "premarket_close": 10.5,
                    "Recommend.All": 0.1,
                }
                for symbol in symbols
            ],
            "total_count": len(symbols),
            "market": market,
        }, []

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_scan_with_field_fallback", fake_scan)

    symbols = [{"symbol": f"S{i}", "exchange": "NASDAQ"} for i in range(9)]
    batch = tradingview_preopen_batch_snapshot(symbols, authenticated=False, compact=True)

    assert batch["ok_count"] == 9
    assert batch["error_count"] == 0
    assert [len(call) for call in calls] == [8, 1]
    assert [row["index"] for row in batch["rows"]] == list(range(9))


def test_tradingview_heatmap_filters_otc_and_microcaps(monkeypatch):
    from avanza_mcp.external.tradingview_data import tradingview_heatmap_snapshot

    captured_payloads = []

    def fake_fetch_json(url, **kwargs):
        captured_payloads.append(kwargs.get("payload", {}))
        columns = list(kwargs.get("payload", {}).get("columns", []))

        def row(symbol, values):
            return {"s": symbol, "d": [values.get(column) for column in columns]}

        return {
            "totalCount": 3,
            "data": [
                row(
                    "OTC:PENNY",
                    {
                        "name": "PENNY",
                        "description": "Penny OTC",
                        "exchange": "OTC",
                        "close": 0.4,
                        "change": 250.0,
                        "volume": 50_000_000,
                        "market_cap_basic": 20_000_000,
                    },
                ),
                row(
                    "NASDAQ:SNDK",
                    {
                        "name": "SNDK",
                        "description": "Sandisk",
                        "exchange": "NASDAQ",
                        "close": 20.0,
                        "change": 12.0,
                        "volume": 1_000_000,
                        "market_cap_basic": 2_000_000_000,
                    },
                ),
                row(
                    "NYSE:BIG",
                    {
                        "name": "BIG",
                        "description": "Big Listed",
                        "exchange": "NYSE",
                        "close": 30.0,
                        "change": 5.0,
                        "volume": 2_000_000,
                        "market_cap_basic": 5_000_000_000,
                    },
                ),
            ],
        }

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)

    snapshot = tradingview_heatmap_snapshot(
        market="america",
        limit=10,
        exchanges=["NASDAQ", "NYSE"],
        min_market_cap=1_000_000_000,
        min_price=1,
        min_volume=100_000,
        exclude_otc=True,
    )

    tickers = [row["ticker"] for row in snapshot["rows"]]
    assert tickers == ["NASDAQ:SNDK", "NYSE:BIG"]
    assert "OTC:PENNY" not in tickers
    assert snapshot["rows_before_filter"] == 3
    assert captured_payloads[0]["range"] == [0, 999]


def test_tradingview_watchlist_entry_matches_target_variants():
    from avanza_mcp.external.tradingview_data import tradingview_watchlist_entry_matches_target

    entry = {"id": "id57177174", "name": "My Stocks", "raw_label": "My Stocks 128"}
    assert tradingview_watchlist_entry_matches_target(entry, "57177174", "")
    assert tradingview_watchlist_entry_matches_target(entry, "", "my stocks")
    assert tradingview_watchlist_entry_matches_target(entry, "https://www.tradingview.com/watchlists/57177174/", "") is False


def _configure_sec_test_state(monkeypatch):
    from avanza_mcp.external import feeds

    monkeypatch.setattr(feeds, "SEC_HTTP_USER_AGENT", "Avanza-MCP/test sec-contact@example.com")
    monkeypatch.setattr(feeds, "SEC_REQUEST_MIN_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(feeds, "SEC_TICKER_INDEX_CACHE_SECONDS", 3600.0)
    monkeypatch.setattr(feeds, "_SEC_LAST_REQUEST_AT", 0.0)
    monkeypatch.setattr(feeds, "_SEC_TICKER_INDEX_CACHE", None)
    return feeds


def test_load_sec_http_user_agent_prefers_explicit_identity(monkeypatch):
    from avanza_mcp import config

    monkeypatch.setenv(
        "AVANZA_SEC_HTTP_USER_AGENT",
        "Avanza-MCP/test Example Company sec-contact@example.com",
    )
    assert config.load_sec_http_user_agent() == (
        "Avanza-MCP/test Example Company sec-contact@example.com"
    )


def test_load_sec_http_user_agent_derives_local_git_contact(monkeypatch):
    from avanza_mcp import config

    monkeypatch.delenv("AVANZA_SEC_HTTP_USER_AGENT", raising=False)
    monkeypatch.delenv("AVANZA_SEC_CONTACT_EMAIL", raising=False)
    monkeypatch.setattr(
        config.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="sec-contact@example.com\n"),
    )

    assert config.load_sec_http_user_agent() == (
        f"Avanza-MCP/{config.APP_VERSION} sec-contact@example.com"
    )


def test_sec_recent_filings_snapshot_uses_declared_identity_for_index_and_submissions(monkeypatch):
    feeds = _configure_sec_test_state(monkeypatch)
    calls = []

    def fake_fetch_json(url, **kwargs):
        calls.append((url, kwargs))
        if "company_tickers_exchange.json" in url:
            return {
                "fields": ["cik", "name", "ticker", "exchange"],
                "data": [[320193, "Apple Inc.", "AAPL", "Nasdaq"]],
            }
        if "submissions/CIK0000320193.json" in url:
            return {
                "name": "Apple Inc.",
                "filings": {
                    "recent": {
                        "form": ["10-Q", "8-K"],
                        "filingDate": ["2026-05-01", "2026-04-28"],
                        "reportDate": ["2026-03-31", "2026-04-27"],
                        "accessionNumber": ["0000320193-26-000010", "0000320193-26-000009"],
                        "primaryDocument": ["a10q.htm", "a8k.htm"],
                    }
                },
            }
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)
    snapshot = feeds.sec_recent_filings_snapshot(ticker="AAPL", cik=None, limit=2)

    assert snapshot["cik"] == "0000320193"
    assert snapshot["ticker"] == "AAPL"
    assert len(snapshot["filings"]) == 2
    assert snapshot["filings"][0]["form"] == "10-Q"
    assert snapshot["filings"][0]["url"].endswith("/a10q.htm")
    assert len(calls) == 2
    for _, kwargs in calls:
        assert kwargs["headers"] == {
            "Accept": "application/json",
            "User-Agent": "Avanza-MCP/test sec-contact@example.com",
        }


def test_sec_ticker_index_is_cached_across_symbol_lookups(monkeypatch):
    feeds = _configure_sec_test_state(monkeypatch)
    calls = []

    def fake_fetch_json(url, **kwargs):
        calls.append((url, kwargs))
        return {
            "fields": ["cik", "name", "ticker", "exchange"],
            "data": [
                [320193, "Apple Inc.", "AAPL", "Nasdaq"],
                [789019, "Microsoft Corp.", "MSFT", "Nasdaq"],
            ],
        }

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)

    assert feeds.sec_lookup_cik(ticker="AAPL") == (
        "0000320193",
        {"cik": 320193, "name": "Apple Inc.", "ticker": "AAPL", "exchange": "Nasdaq"},
    )
    assert feeds.sec_lookup_cik(ticker="MSFT")[0] == "0000789019"
    assert len(calls) == 1


def test_sec_ticker_index_requires_declared_contact_identity(monkeypatch):
    feeds = _configure_sec_test_state(monkeypatch)
    monkeypatch.setattr(feeds, "SEC_HTTP_USER_AGENT", "")

    with pytest.raises(RuntimeError, match="AVANZA_SEC_HTTP_USER_AGENT"):
        feeds.sec_ticker_index()


@pytest.mark.parametrize(
    ("status_code", "expected_message"),
    ((403, "declared automated request"), (429, "fair-access rate limit")),
)
def test_sec_http_access_failures_are_actionable(monkeypatch, status_code, expected_message):
    feeds = _configure_sec_test_state(monkeypatch)

    def fake_fetch_json(url, **kwargs):
        headers = {"Retry-After": "2"} if status_code == 429 else None
        raise HTTPError(url, status_code, "blocked", headers, None)

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)

    with pytest.raises(RuntimeError, match=expected_message):
        feeds.sec_ticker_index()


def test_fmp_analyst_recommendations_snapshot_parses_rows(monkeypatch):
    from avanza_mcp.external.feeds import fmp_analyst_recommendations_snapshot

    def fake_fetch_text(url, **kwargs):
        assert "financialmodelingprep.com/api/v3/analyst-stock-recommendations/AAPL" in url
        assert "apikey=test-key" in url
        return json.dumps(
            [
                {
                    "symbol": "AAPL",
                    "date": "2026-05-01",
                    "strongBuy": 12,
                    "buy": 15,
                    "hold": 6,
                    "sell": 1,
                    "strongSell": 0,
                }
            ]
        )

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_text", fake_fetch_text)
    snapshot = fmp_analyst_recommendations_snapshot("AAPL", api_key="test-key", limit=5)
    assert snapshot["symbol"] == "AAPL"
    assert snapshot["latest"]["strong_buy"] == 12
    assert snapshot["rows"][0]["buy"] == 15


def test_zacks_symbol_snapshot_includes_analysis_summary(monkeypatch):
    from avanza_mcp.external.zacks import zacks_symbol_snapshot

    def fake_fetch_text(url, **kwargs):
        if "/stock/quote/AAPL" in url:
            return """
            <html>
              <head><title>AAPL: Apple - Zacks</title></head>
              <body>
                <div>Zacks Rank #2 (Buy)</div>
                <div>Industry Rank: #45</div>
                <div>Earnings ESP: +1.23%</div>
                <h2>Company Summary</h2>
                <p>Apple designs consumer devices and services.</p>
              </body>
            </html>
            """
        if "/zer/report/AAPL" in url:
            return """
            <html>
              <head>
                <title>Zacks Equity Research Report for AAPL</title>
                <meta name="description" content="Apple report summary from Zacks." />
              </head>
              <body>
                <h2>Summary</h2>
                <p>Estimate revisions and services growth support the near-term setup.</p>
                <h2>Valuation</h2>
                <p>Forward valuation remains above the industry average.</p>
                <h2>Industry Analysis</h2>
                <p>The industry rank remains constructive.</p>
              </body>
            </html>
            """
        raise AssertionError(url)

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_text", fake_fetch_text)

    snapshot = zacks_symbol_snapshot("AAPL")

    assert snapshot["rank"] == {"value": 2, "label": "Buy"}
    assert snapshot["industry_rank"] == 45
    assert snapshot["earnings_esp"] == "+1.23%"
    assert snapshot["blocked"] is False
    assert snapshot["analysis_summary"]["available"] is True
    assert snapshot["analysis_summary"]["source_url"].endswith("/zer/report/AAPL?rwid=Y")
    assert "Estimate revisions" in snapshot["analysis_summary"]["summary"]
    assert {section["heading"] for section in snapshot["analysis_summary"]["sections"]} >= {
        "Summary",
        "Valuation",
        "Industry Analysis",
    }


def test_zacks_symbol_snapshot_marks_blocked_without_summary(monkeypatch):
    from avanza_mcp.external.zacks import zacks_symbol_snapshot

    def fake_fetch_text(url, **kwargs):
        assert "/stock/quote/AAPL" in url
        return "<html><title>Pardon Our Interruption</title><body>Access denied</body></html>"

    def fake_fetch_json(url, **kwargs):
        assert "quote-feed.zacks.com/index?t=AAPL" in url
        return {"AAPL": {"ticker": "AAPL", "name": "Apple Inc.", "zacks_rank": "", "zacks_rank_text": ""}}

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_text", fake_fetch_text)
    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)

    snapshot = zacks_symbol_snapshot("AAPL")

    assert snapshot["blocked"] is True
    assert snapshot["blocked_sources"] == ["quote"]
    assert snapshot["analysis_summary"]["available"] is False
    assert snapshot["unsafe_for_execution"] is True


def test_zacks_symbol_snapshot_uses_quote_feed_when_html_is_blocked(monkeypatch):
    from avanza_mcp.external.zacks import zacks_symbol_snapshot

    def fake_fetch_text(url, **kwargs):
        assert "/stock/quote/AMD" in url
        return "<html><title>Pardon Our Interruption</title><body>Access denied</body></html>"

    def fake_fetch_json(url, **kwargs):
        assert "quote-feed.zacks.com/index?t=AMD" in url
        return {
            "AMD": {
                "ticker": "AMD",
                "name": "Advanced Micro Devices, Inc.",
                "zacks_rank": "2",
                "zacks_rank_text": "Buy",
                "updated": "Jul 09, 2026 11:00 AM",
            }
        }

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_text", fake_fetch_text)
    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)

    snapshot = zacks_symbol_snapshot("AMD")

    assert snapshot["blocked"] is False
    assert snapshot["blocked_sources"] == ["quote"]
    assert snapshot["rank"] == {"value": 2, "label": "Buy"}
    assert snapshot["rank_source"] == "quote-feed"
    assert snapshot["quote_feed"]["name"] == "Advanced Micro Devices, Inc."
    assert snapshot["analysis_summary"]["available"] is False
    assert snapshot["unsafe_for_execution"] is False


def test_polygon_analyst_insights_snapshot_parses_rows(monkeypatch):
    from avanza_mcp.external.feeds import polygon_analyst_insights_snapshot

    def fake_fetch_json(url, **kwargs):
        assert "api.polygon.io/benzinga/v1/analyst-insights" in url
        assert "ticker=AAPL" in url
        return {
            "status": "OK",
            "request_id": "req-1",
            "results": [
                {
                    "date": "2026-05-01",
                    "ticker": "AAPL",
                    "firm": "Example Research",
                    "rating": "Buy",
                    "rating_action": "upgrades",
                    "price_target": 320.0,
                    "insight": "Margin expansion and services growth",
                }
            ],
            "next_url": "",
        }

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)
    snapshot = polygon_analyst_insights_snapshot("AAPL", api_key="poly-key", limit=5)
    assert snapshot["symbol"] == "AAPL"
    assert snapshot["status"] == "OK"
    assert snapshot["rows"][0]["rating"] == "Buy"
    assert snapshot["rows"][0]["price_target"] == 320.0


def test_fred_observations_snapshot_parses_values(monkeypatch):
    from avanza_mcp.external.feeds import fred_observations_snapshot

    def fake_fetch_json(url, **kwargs):
        assert "fred/series/observations" in url
        return {
            "title": "Federal Funds Effective Rate",
            "units": "Percent",
            "frequency": "Monthly",
            "observations": [
                {"date": "2026-03-01", "value": "4.33"},
                {"date": "2026-04-01", "value": "."},
            ],
        }

    monkeypatch.setattr("avanza_mcp.external.http.external_fetch_json", fake_fetch_json)
    snapshot = fred_observations_snapshot("FEDFUNDS", api_key="test-key", limit=2, sort_order="desc")

    assert snapshot["series_id"] == "FEDFUNDS"
    assert snapshot["observations"][0]["value"] == 4.33
    assert snapshot["observations"][1]["value"] is None


def test_execute_mcp_signal_context_bundle_aggregates_sources(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    def fake_tv(symbol, **kwargs):
        return {
            "symbol": "NASDAQ:AAPL",
            "technicals": {"overall_label": "Buy"},
            "unsafe_for_execution": False,
        }

    def fake_zacks(symbol, **kwargs):
        return {"symbol": "AAPL", "rank": {"value": 2, "label": "Buy"}, "blocked": False}

    def fake_sec(*args, **kwargs):
        return {"ticker": "AAPL", "filings": [{"form": "10-Q"}], "unsafe_for_execution": False}

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_symbol_snapshot", fake_tv)
    monkeypatch.setattr("avanza_mcp.external.zacks.zacks_symbol_snapshot", fake_zacks)
    monkeypatch.setattr("avanza_mcp.external.feeds.sec_recent_filings_snapshot", fake_sec)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("signal_context_bundle", {"symbol": "AAPL", "include_zacks": True, "include_sec": True})

    assert result["symbol"] == "NASDAQ:AAPL"
    assert "tradingview" in result
    assert result["zacks"]["rank"]["value"] == 2
    assert result["sec"]["filings"][0]["form"] == "10-Q"
    assert result["unsafe_for_execution"] is False


def test_execute_mcp_signal_context_bundle_with_fmp_and_polygon(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    monkeypatch.setattr(
        "avanza_mcp.external.tradingview_data.tradingview_symbol_snapshot",
        lambda *args, **kwargs: {"symbol": "NASDAQ:AAPL", "technicals": {"overall_label": "Buy"}, "unsafe_for_execution": False},
    )
    monkeypatch.setattr(
        "avanza_mcp.external.feeds.fmp_analyst_recommendations_snapshot",
        lambda *args, **kwargs: {"symbol": "AAPL", "rows": [{"buy": 10}], "unsafe_for_execution": False},
    )
    monkeypatch.setattr(
        "avanza_mcp.external.feeds.polygon_analyst_insights_snapshot",
        lambda *args, **kwargs: {"symbol": "AAPL", "rows": [{"rating": "Buy"}], "unsafe_for_execution": False},
    )

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool(
        "signal_context_bundle",
        {
            "symbol": "AAPL",
            "include_fmp": True,
            "include_polygon": True,
            "include_zacks": False,
            "include_sec": False,
            "fmp_api_key": "x",
            "polygon_api_key": "y",
        },
    )

    assert "fmp" in result
    assert "polygon" in result
    assert "fmp" in result["sources"]
    assert "polygon" in result["sources"]


def test_execute_mcp_signal_context_bundle_uses_raw_symbol_for_tradingview_fallback(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    captured: dict[str, Any] = {}

    def fake_tv(symbol, **kwargs):
        captured["symbol"] = symbol
        captured["market"] = kwargs.get("market")
        captured["exchange"] = kwargs.get("exchange")
        return {
            "symbol": "CRYPTO:ETHUSD",
            "technicals": {"overall_label": "Buy"},
            "unsafe_for_execution": False,
        }

    def fake_zacks(symbol, **kwargs):
        captured["zacks_symbol"] = symbol
        return {"symbol": symbol, "blocked": False, "rank": {"value": 3, "label": "Hold"}}

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_symbol_snapshot", fake_tv)
    monkeypatch.setattr("avanza_mcp.external.zacks.zacks_symbol_snapshot", fake_zacks)
    monkeypatch.setattr(
        "avanza_mcp.external.feeds.sec_recent_filings_snapshot",
        lambda *args, **kwargs: {"ticker": "ETHUSD", "filings": [], "unsafe_for_execution": False},
    )

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("signal_context_bundle", {"symbol": "ETHUSD", "include_zacks": True, "include_sec": True})

    assert captured["symbol"] == "ETHUSD"
    assert captured["market"] == "america"
    assert captured["exchange"] == "NASDAQ"
    assert captured["zacks_symbol"] == "ETHUSD"
    assert result["symbol"] == "CRYPTO:ETHUSD"
    assert result["unsafe_for_execution"] is False


def test_execute_mcp_signal_context_bundle_degrades_when_tradingview_fails(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    def fake_tv(*args, **kwargs):
        raise RuntimeError("TradingView down")

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_symbol_snapshot", fake_tv)
    monkeypatch.setattr(
        "avanza_mcp.external.zacks.zacks_symbol_snapshot",
        lambda symbol, **kwargs: {"symbol": symbol, "rank": {"value": 2, "label": "Buy"}, "unsafe_for_execution": False},
    )

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool(
        "signal_context_bundle",
        {"symbol": "SNDK", "include_zacks": True, "include_sec": False},
    )

    assert result["symbol"] == "NASDAQ:SNDK"
    assert result["tradingview"]["unsafe_for_execution"] is True
    assert result["zacks"]["rank"]["label"] == "Buy"
    assert result["errors"][0]["source"] == "tradingview"
    assert result["unsafe_for_execution"] is True


def test_execute_mcp_signal_context_bundle_accepts_symbols_list(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    def fake_tv(symbol, **kwargs):
        if symbol == "CRWD":
            raise RuntimeError("no row")
        return {"symbol": f"NASDAQ:{symbol}", "technicals": {"overall_label": "Buy"}, "unsafe_for_execution": False}

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_symbol_snapshot", fake_tv)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool(
        "signal_context_bundle",
        {
            "symbols": [{"symbol": "SNDK", "exchange": "NASDAQ"}, {"symbol": "CRWD", "exchange": "NASDAQ"}],
            "include_zacks": False,
            "include_sec": False,
            "compact": True,
        },
    )

    assert len(result["rows"]) == 2
    assert result["rows"][0]["symbol"] == "NASDAQ:SNDK"
    assert result["rows"][1]["tradingview"]["error"] == "no row"
    assert result["rows"][1]["errors"][0]["source"] == "tradingview"


def test_avanza_tv_preopen_portfolio_bundle_merges_read_only_state(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": "pos-1",
                        "account": {"id": "acc-1", "name": "Test"},
                        "instrument": {"name": "NVIDIA", "orderbook": {"id": "4478"}},
                        "volume": {"value": 5, "unit": "st"},
                        "value": {"value": 10_000, "unit": "SEK"},
                        "averageAcquiredPrice": {"value": 100, "unit": "SEK"},
                        "acquiredValue": {"value": 9_000, "unit": "SEK"},
                        "lastTradingDayPerformance": {
                            "relative": {"value": 1.0, "unit": "%"},
                            "absolute": {"value": 100, "unit": "SEK"},
                        },
                        "profit": {
                            "absolute": {"value": 1_000, "unit": "SEK"},
                            "relative": {"value": 11.1, "unit": "%"},
                        },
                        "realtime": True,
                    }
                ],
                "withoutOrderbook": [],
            }

        def get_all_stop_losses(self):
            return [
                {
                    "id": "sl-1",
                    "account": {"id": "acc-1", "name": "Test"},
                    "orderbook": {"id": "4478", "name": "NVIDIA"},
                    "status": "ACTIVE",
                    "order": {"type": "SELL", "volume": {"value": 4}},
                }
            ]

        def get_orders(self):
            return []

    def fake_preopen(symbol, **kwargs):
        assert symbol == "NVDA"
        return {
            "symbol": "NASDAQ:NVDA",
            "quote": {"regular_close": 200.0, "premarket_price": 204.0, "premarket_change_pct": 2.0},
            "technicals": {"overall_label": "Buy"},
            "liquidity": {"volatility_week": 2.0},
            "events": {},
        }

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_preopen_symbol_snapshot", fake_preopen)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.accounts = [{"id": "acc-1", "name": {"defaultName": "Test"}, "type": "ISK", "status": "ACTIVE"}]
    app.selected_account_id = "acc-1"

    result = app.execute_mcp_tool(
        "avanza_tv_preopen_portfolio_bundle",
        {"account_id": "acc-1", "authenticated": False, "compact": True},
    )

    assert result["account_id"] == "acc-1"
    assert result["rows"][0]["tradingview_symbol"] == "NASDAQ:NVDA"
    assert result["rows"][0]["tradingview"]["premarket_change_pct"] == 2.0
    assert result["rows"][0]["protection"]["sell_protection_gap"] == 1.0
    assert result["rows"][0]["flags"]["sell_protection_gap"] is False
    assert result["rows"][0]["flags"]["mechanical_full_holding_sell_gap"] is True
    assert result["coverage_policy"] == "CURRENT_ACTIVE_SELL_BASELINE"

    explicit = app.execute_mcp_tool(
        "avanza_tv_preopen_portfolio_bundle",
        {
            "account_id": "acc-1",
            "authenticated": False,
            "compact": True,
            "coverage_targets": [
                {
                    "orderbook_id": "4478",
                    "target_sell_volume": 5,
                    "strategy_intent": "PROFIT_PROTECTION",
                    "strategy_reason": "Five-share approved tactical sleeve.",
                }
            ],
        },
    )
    assert explicit["rows"][0]["flags"]["sell_protection_gap"] is True
    assert explicit["rows"][0]["protection"]["adjusted_protection_gap"] == 1


def test_avanza_tv_portfolio_resolves_exact_orderbook_metadata_and_refreshes_exchange(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_accounts_positions(self):
            return {
                "withOrderbook": [
                    {
                        "id": "apple-position",
                        "account": {"id": "acc-1", "name": "Test"},
                        "instrument": {"name": "Apple", "orderbook": {"id": "3323"}},
                        "volume": {"value": 5, "unit": "st"},
                        "value": {"value": 10_000, "unit": "SEK"},
                    },
                    {
                        "id": "palantir-position",
                        "account": {"id": "acc-1", "name": "Test"},
                        "instrument": {"name": "Palantir Technologies", "orderbook": {"id": "1138439"}},
                        "volume": {"value": 5, "unit": "st"},
                        "value": {"value": 10_000, "unit": "SEK"},
                    },
                ],
                "withoutOrderbook": [],
            }

        def get_all_stop_losses(self):
            return []

        def get_orders(self):
            return []

        def get_market_data(self, _orderbook_id):
            return {"quote": {"buy": 100.0, "sell": 100.1, "last": 100.05}}

        def search_for_stock(self, query, _limit):
            rows = {
                "Apple": {
                    "name": "Apple (AAPL)",
                    "id": "3323",
                    "marketPlaceName": "NASDAQ",
                    "countryCode": "US",
                },
                "Palantir Technologies": {
                    "name": "Palantir Technologies (PLTR)",
                    "id": "1138439",
                    "marketPlaceName": "NASDAQ",
                    "countryCode": "US",
                },
            }
            row = rows.get(str(query))
            return {"stocks": [row] if row else []}

    calls: list[tuple[str, str]] = []

    def fake_preopen(symbol, **kwargs):
        calls.append((symbol, kwargs["exchange"]))
        return {
            "symbol": f'{kwargs["exchange"]}:{symbol}',
            "quote": {},
            "technicals": {},
            "liquidity": {},
            "events": {},
        }

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_preopen_symbol_snapshot", fake_preopen)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.accounts = [{"id": "acc-1", "name": {"defaultName": "Test"}, "type": "ISK", "status": "ACTIVE"}]
    app.selected_account_id = "acc-1"

    result = app.execute_mcp_tool(
        "avanza_tv_preopen_portfolio_bundle",
        {"account_id": "acc-1", "authenticated": False, "compact": True},
    )

    assert calls == [("AAPL", "NASDAQ"), ("PLTR", "NASDAQ")]
    assert [row["tradingview_symbol"] for row in result["rows"]] == [
        "NASDAQ:AAPL",
        "NASDAQ:PLTR",
    ]
    assert result["unsafe_for_execution"] is False


def test_avanza_tv_portfolio_does_not_fabricate_symbol_from_fund_name(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_accounts_positions(self):
            return {
                "withOrderbook": [],
                "withoutOrderbook": [
                    {
                        "id": "fund-position",
                        "account": {"id": "acc-1", "name": "Test"},
                        "instrument": {"name": "Avanza Zero", "orderbook": {"id": "41567"}},
                        "volume": {"value": 5, "unit": "st"},
                        "value": {"value": 10_000, "unit": "SEK"},
                    }
                ],
            }

        def get_all_stop_losses(self):
            return []

        def get_orders(self):
            return []

        def get_market_data(self, _orderbook_id):
            return {}

        def search_for_stock(self, _query, _limit):
            return {"stocks": []}

    def unexpected_preopen(*_args, **_kwargs):
        raise AssertionError("TradingView must not be called with a fabricated company-name symbol")

    monkeypatch.setattr(
        "avanza_mcp.external.tradingview_data.tradingview_preopen_symbol_snapshot",
        unexpected_preopen,
    )
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.accounts = [{"id": "acc-1", "name": {"defaultName": "Test"}, "type": "ISK", "status": "ACTIVE"}]
    app.selected_account_id = "acc-1"

    result = app.execute_mcp_tool(
        "avanza_tv_preopen_portfolio_bundle",
        {"account_id": "acc-1", "authenticated": False, "compact": True},
    )

    row = result["rows"][0]
    assert row["tradingview_symbol"] is None
    assert row["flags"]["technical_mapping_unavailable"] is True
    assert "metadata unresolved" in row["tradingview_error"]
    assert result["unsafe_for_execution"] is True


def test_tradingview_exchange_from_market_prioritizes_exact_venue():
    from avanza_mcp.core.snapshots import tradingview_exchange_from_market

    assert tradingview_exchange_from_market("NASDAQ Stockholm") == "OMXSTO"
    assert tradingview_exchange_from_market("NYSE Arca") == "NYSEARCA"
    assert tradingview_exchange_from_market("NYSE American") == "NYSEAMERICAN"
    assert tradingview_exchange_from_market("New York Stock Exchange") == "NYSE"


def test_tradingview_session_lifecycle_helpers(tmp_path, monkeypatch):
    from avanza_mcp.external.tradingview_session import (
    clear_tradingview_session,
    load_tradingview_session,
    save_tradingview_session,
    tradingview_session_status,
)

    session_path = tmp_path / ".avanza_tradingview_session.json"
    monkeypatch.setattr("avanza_mcp.config.TRADINGVIEW_SESSION_FILE", session_path)
    monkeypatch.setenv("AVANZA_TV_SESSION_BACKEND", "file")

    empty_status = tradingview_session_status()
    assert empty_status["configured"] is False

    saved = save_tradingview_session("sessionid=abc123; sessionid_sign=sig987", source="test")
    assert saved["saved"] is True
    loaded = load_tradingview_session()
    assert loaded["cookie"].startswith("sessionid=abc123")

    status = tradingview_session_status()
    assert status["configured"] is True
    assert status["has_sessionid"] is True
    assert status["has_sessionid_sign"] is True
    assert status["storage"] == "file"

    assert clear_tradingview_session() is True
    assert tradingview_session_status()["configured"] is False


def test_tradingview_session_keychain_storage_mode(monkeypatch, tmp_path):
    from avanza_mcp.external.tradingview_session import (
    clear_tradingview_session,
    load_tradingview_session,
    save_tradingview_session,
    tradingview_session_status,
)

    session_path = tmp_path / ".avanza_tradingview_session.json"
    monkeypatch.setattr("avanza_mcp.config.TRADINGVIEW_SESSION_FILE", session_path)
    monkeypatch.setenv("AVANZA_TV_SESSION_BACKEND", "keychain")
    monkeypatch.setattr("avanza_mcp.external.tradingview_session.tradingview_keychain_supported", lambda: True)

    store: dict[str, str] = {}

    def fake_set(path, cookie):
        store[str(path)] = cookie
        return True, ""

    def fake_get(path):
        return store.get(str(path), "")

    def fake_delete(path):
        return (store.pop(str(path), None) is not None), ""

    monkeypatch.setattr("avanza_mcp.external.tradingview_session.tradingview_keychain_set_cookie", fake_set)
    monkeypatch.setattr("avanza_mcp.external.tradingview_session.tradingview_keychain_get_cookie", fake_get)
    monkeypatch.setattr("avanza_mcp.external.tradingview_session.tradingview_keychain_delete_cookie", fake_delete)

    saved = save_tradingview_session("sessionid=abc123; sessionid_sign=sig987", source="unit-test")
    assert saved["saved"] is True
    assert saved["storage"] == "keychain"

    metadata = json.loads(session_path.read_text(encoding="utf-8"))
    assert metadata.get("storage") == "keychain"
    assert "cookie" not in metadata

    loaded = load_tradingview_session()
    assert loaded["cookie"].startswith("sessionid=abc123")
    assert loaded["storage"] == "keychain"

    status = tradingview_session_status()
    assert status["configured"] is True
    assert status["storage"] == "keychain"

    assert clear_tradingview_session() is True
    assert tradingview_session_status()["configured"] is False


def test_mcp_tv_auth_session_start_set_status_clear(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    monkeypatch.setattr("avanza_mcp.config.TRADINGVIEW_SESSION_FILE", tmp_path / ".avanza_tradingview_session.json")
    monkeypatch.setattr("webbrowser.open", lambda *args, **kwargs: True)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()

    start = app.execute_mcp_tool("tv_auth_session_start", {"open_browser": True})
    assert start["browser_opened"] is True

    set_result = app.execute_mcp_tool(
        "tv_auth_session_set",
        {"sessionid": "abc", "sessionid_sign": "sig", "source": "unit-test"},
    )
    assert set_result["saved"] is True
    assert set_result["status"]["configured"] is True

    status = app.execute_mcp_tool("tv_auth_session_status", {})
    assert status["configured"] is True
    assert status["has_sessionid"] is True

    cleared = app.execute_mcp_tool("tv_auth_session_clear", {})
    assert cleared["cleared"] is True
    assert cleared["status"]["configured"] is False


def test_mcp_tv_auth_session_login_auto_delegates_and_saves(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    called = {"thread_wrapper": False}

    def fake_worker(func, *args, **kwargs):
        called["thread_wrapper"] = True
        return {"captured": True, "status": {"configured": True}}

    monkeypatch.setattr("avanza_mcp.config.TRADINGVIEW_SESSION_FILE", tmp_path / ".avanza_tradingview_session.json")
    monkeypatch.setattr("avanza_mcp.utils.run_blocking_in_thread", fake_worker)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("tv_auth_session_login_auto", {"timeout_seconds": 123})

    assert called["thread_wrapper"] is True
    assert result["captured"] is True
    assert result["status"]["configured"] is True


def test_tv_auth_symbol_analytics_uses_saved_session_cookie(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    captured = {}

    def fake_snapshot(symbol, **kwargs):
        captured["cookie"] = kwargs.get("cookie", "")
        return {"symbol": "NASDAQ:AAPL", "technicals": {"overall_label": "Buy"}, "unsafe_for_execution": False}

    monkeypatch.setattr("avanza_mcp.config.TRADINGVIEW_SESSION_FILE", tmp_path / ".avanza_tradingview_session.json")
    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_symbol_snapshot", fake_snapshot)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.execute_mcp_tool("tv_auth_session_set", {"sessionid": "abc", "sessionid_sign": "sig"})
    result = app.execute_mcp_tool("tv_auth_symbol_analytics", {"symbol": "AAPL"})

    assert result["mode"] == "authenticated_scrape"
    assert "sessionid=abc" in captured["cookie"]


def test_tv_scrape_symbol_full_delegates(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    def fake_snapshot(symbol, **kwargs):
        assert symbol == "AAPL"
        return {"symbol": "NASDAQ:AAPL", "field_count": 42, "unsafe_for_execution": False}

    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_symbol_full_snapshot", fake_snapshot)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("tv_scrape_symbol_full", {"symbol": "AAPL"})
    assert result["mode"] == "free_scrape"
    assert result["experimental_scrape_mode"] is True
    assert result["field_count"] == 42


def test_tv_auth_symbol_full_uses_saved_session_cookie(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    captured = {}

    def fake_snapshot(symbol, **kwargs):
        captured["cookie"] = kwargs.get("cookie", "")
        return {"symbol": "NASDAQ:AAPL", "field_count": 12, "unsafe_for_execution": False}

    monkeypatch.setattr("avanza_mcp.config.TRADINGVIEW_SESSION_FILE", tmp_path / ".avanza_tradingview_session.json")
    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_symbol_full_snapshot", fake_snapshot)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.execute_mcp_tool("tv_auth_session_set", {"sessionid": "abc", "sessionid_sign": "sig"})
    result = app.execute_mcp_tool("tv_auth_symbol_full", {"symbol": "AAPL"})

    assert result["mode"] == "authenticated_scrape"
    assert "sessionid=abc" in captured["cookie"]


def test_tv_auth_custom_lists_uses_profile_scrape(monkeypatch):
    from avanza_mcp.config import TRADINGVIEW_WATCHLIST_ROW_LIMIT
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    captured: dict[str, Any] = {}

    def fake_thread_wrapper(func, *args, **kwargs):
        captured["function"] = getattr(func, "__name__", "")
        captured["kwargs"] = kwargs
        return {
            "lists": [{"id": "list-1", "name": "My Stocks", "count": 2}],
            "items": [{"symbol": "AAPL"}],
            "source": "tradingview-auth-watchlists",
        }

    monkeypatch.setattr("avanza_mcp.utils.run_blocking_in_thread", fake_thread_wrapper)

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool(
        "tv_auth_custom_lists",
        {"list_id": "https://www.tradingview.com/watchlists/57177174/", "limit": TRADINGVIEW_WATCHLIST_ROW_LIMIT + 25},
    )

    assert captured["function"] == "tradingview_custom_watchlists_from_profile"
    assert captured["kwargs"]["list_id"] == "57177174"
    assert captured["kwargs"]["limit"] == TRADINGVIEW_WATCHLIST_ROW_LIMIT
    assert result["mode"] == "authenticated_scrape"
    assert result["experimental_scrape_mode"] is True


def test_fmp_analyst_recommendations_tool_dispatch(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    def fake_snapshot(symbol, **kwargs):
        assert symbol == "AAPL"
        return {"symbol": "AAPL", "rows": [{"buy": 11}], "unsafe_for_execution": False}

    monkeypatch.setattr("avanza_mcp.external.feeds.fmp_analyst_recommendations_snapshot", fake_snapshot)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("fmp_analyst_recommendations", {"symbol": "AAPL", "api_key": "x"})
    assert result["mode"] == "api"
    assert result["rows"][0]["buy"] == 11


def test_polygon_analyst_insights_tool_dispatch(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    def fake_snapshot(symbol, **kwargs):
        assert symbol == "AAPL"
        return {"symbol": "AAPL", "rows": [{"rating": "Buy"}], "unsafe_for_execution": False}

    monkeypatch.setattr("avanza_mcp.external.feeds.polygon_analyst_insights_snapshot", fake_snapshot)
    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    result = app.execute_mcp_tool("polygon_analyst_insights", {"symbol": "AAPL", "api_key": "x"})
    assert result["mode"] == "api"
    assert result["rows"][0]["rating"] == "Buy"


def test_tradingview_cookie_from_browser_cookies_extracts_session_tokens():
    from avanza_mcp.external.tradingview_session import tradingview_cookie_from_browser_cookies

    cookies = [
        {"name": "other", "value": "x", "domain": ".tradingview.com"},
        {"name": "sessionid", "value": "abc", "domain": ".tradingview.com"},
        {"name": "sessionid_sign", "value": "sig", "domain": ".tradingview.com"},
    ]
    header = tradingview_cookie_from_browser_cookies(cookies)
    assert "sessionid=abc" in header
    assert "sessionid_sign=sig" in header


def test_tui_portfolio_trade_action_opens_prefilled_order_ticket():
    from avanza_mcp.tui.app import AvanzaTradingTui

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            class RowKey:
                value = "row-1"

            class CellKey:
                row_key = RowKey()

            class FakeCellSelected:
                data_table = app.query_one("#portfolio-table", DataTable)
                cell_key = CellKey()
                value = trade_action_badge("sell")
                stopped = False

                def stop(self):
                    self.stopped = True

            app.portfolio_trade_targets_by_row_key["row-1"] = {
                "stock": "Example AB",
                "order_book_id": "ob-1",
                "volume": "10",
            }
            event = FakeCellSelected()
            app.on_data_table_cell_selected(event)
            await pilot.pause()

            assert event.stopped is True
            assert app.query_one("#order-modal").display is True
            assert app.query_one("#order-instrument-select", Select).value == "ob-1"
            assert app.query_one("#regular-order-type", Select).value == "sell"
            assert app.query_one("#regular-order-volume", Input).value == "10"

            app.open_order_modal_for_portfolio_action(
                "sell",
                {"stock": "Example AB", "order_book_id": "ob-1", "volume": "10"},
            )
            await pilot.pause()

            assert app.query_one("#order-modal").display is True
            assert app.query_one("#order-instrument-select", Select).value == "ob-1"
            assert app.query_one("#regular-order-type", Select).value == "sell"
            assert app.query_one("#regular-order-volume", Input).value == "10"
            app.query_one("#regular-order-price").value = "100"
            await pilot.pause()
            assert "1,000.00 SEK" in str(app.query_one("#regular-order-value").render())

            app.open_order_modal_for_portfolio_action(
                "buy",
                {"stock": "Example AB", "order_book_id": "ob-1", "volume": "10"},
            )
            await pilot.pause()

            assert app.query_one("#regular-order-type", Select).value == "buy"
            assert app.query_one("#regular-order-volume", Input).value == ""
            assert str(app.query_one("#regular-order-value").render()) == "Order value: -"

    asyncio.run(run_app())


def test_tui_order_ticket_validates_required_numeric_fields():
    from avanza_mcp.tui.app import AvanzaTradingTui

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test():
            app.selected_account_id = "acc-1"
            app.query_one("#order-instrument-select", Select).set_options([("Example AB", "ob-1")])
            app.query_one("#order-instrument-select", Select).value = "ob-1"
            app.query_one("#regular-order-valid-until").value = TEST_VALID_UNTIL
            app.query_one("#regular-order-volume").value = "3"

            with pytest.raises(ValueError, match="Limit price is required"):
                app.build_regular_order_request()

            app.query_one("#regular-order-price").value = "abc"
            with pytest.raises(ValueError, match="Limit price must be a number"):
                app.build_regular_order_request()

            app.query_one("#regular-order-price").value = "100"
            app.query_one("#regular-order-volume").value = ""
            with pytest.raises(ValueError, match="Volume is required"):
                app.build_regular_order_request()

            app.query_one("#regular-order-volume").value = "3"
            app.query_one("#regular-order-valid-until").value = ""
            with pytest.raises(ValueError, match="Valid until is required"):
                app.build_regular_order_request()

    asyncio.run(run_app())


def test_tui_order_search_includes_owned_holdings_when_remote_search_fails():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def search_for_stock(self, query, limit):
            raise RuntimeError("remote unavailable")

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            app.avanza = FakeAvanza()
            app.selected_account_id = "acc-1"
            app.latest_portfolio_data = {
                "withOrderbook": [
                    {
                        "account": {"id": "acc-1"},
                        "instrument": {"name": "Broadcom", "orderbook": {"id": "369636"}},
                        "volume": {"value": 17, "unit": "st"},
                    }
                ],
                "withoutOrderbook": [],
            }
            app.query_one("#order-search").value = "broad"
            await pilot.pause()

            app.handle_order_search()
            await pilot.pause()

            assert app.query_one("#order-instrument-select", Select).value == "369636"
            assert app.order_search_labels_by_order_book["369636"] == "Broadcom"
            assert "portfolio result" in str(app.query_one("#order-search-status").render())

    asyncio.run(run_app())


def test_table_selection_can_be_restored_after_rebuild():
    from avanza_mcp.tui.app import AvanzaTradingTui

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            table = app.query_one("#portfolio-table", DataTable)
            table.add_row("Alpha", key="row-a")
            table.add_row("Beta", key="row-b")
            table.move_cursor(row=1, animate=False, scroll=False)
            row_key = selected_table_row_key(table)
            assert table.get_row_at(table.cursor_row)[0] == "Beta"

            table.clear()
            table.add_row("Beta", key="row-b")
            table.add_row("Alpha", key="row-a")
            restore_table_row_selection(table, row_key)
            await pilot.pause()

            assert table.get_row_at(table.cursor_row)[0] == "Beta"

    asyncio.run(run_app())


def test_live_refresh_runs_in_background_thread():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_accounts_positions(self):
            time.sleep(0.2)
            return {"withOrderbook": [], "withoutOrderbook": []}

        def get_all_stop_losses(self):
            time.sleep(0.1)
            return []

        def get_orders(self):
            time.sleep(0.1)
            return []

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            app.avanza = FakeAvanza()
            app.selected_account_id = "acc-1"
            started = time.perf_counter()
            app.refresh_selected_account_live()
            elapsed = time.perf_counter() - started
            assert elapsed < 0.05
            await pilot.pause(0.6)
            assert app.live_refresh_inflight is False

    asyncio.run(run_app())


def test_live_refresh_worker_tolerates_call_from_thread_runtime_error(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        def get_accounts_positions(self):
            return {"withOrderbook": [], "withoutOrderbook": []}

        def get_all_stop_losses(self):
            return []

        def get_orders(self):
            return []

    app = AvanzaTradingTui()
    app.avanza = FakeAvanza()
    app.selected_account_id = "acc-1"
    app.live_refresh_inflight = True
    monkeypatch.setattr(app, "require_connection", lambda: app.avanza)
    monkeypatch.setattr(app, "prefetch_quote_and_status_by_order_book", lambda *_args, **_kwargs: ({}, {}))
    monkeypatch.setattr(
        app,
        "call_from_thread",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("app is shutting down")),
    )

    app._refresh_selected_account_live_worker()

    assert app.live_refresh_inflight is False


def test_update_check_worker_tolerates_call_from_thread_runtime_error(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.update_check_inflight = True
    monkeypatch.setattr("avanza_mcp.update_check.github_latest_version_info", lambda _repo: {"version": "v9.9.9"})
    monkeypatch.setattr(
        app,
        "call_from_thread",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("app is shutting down")),
    )

    app._update_check_worker()

    assert app.update_check_inflight is False


def test_tv_lists_worker_tolerates_call_from_thread_runtime_error(monkeypatch):
    from avanza_mcp.tui.app import AvanzaTradingTui

    app = AvanzaTradingTui()
    app.tv_lists_refresh_inflight = True
    monkeypatch.setattr("avanza_mcp.external.tradingview_data.tradingview_custom_watchlists_from_profile", lambda **_kwargs: {"lists": [], "items": []})
    monkeypatch.setattr(
        app,
        "call_from_thread",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("app is shutting down")),
    )

    app._refresh_tv_lists_worker(None, None)

    assert app.tv_lists_refresh_inflight is False
    assert app.tv_lists_refresh_pending_value is None


def test_logout_selected_session_switches_to_remaining_tenant():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    overview_one = {
        "accounts": [
            {
                "id": "acc-1",
                "name": {"defaultName": "Acc 1", "userDefinedName": "Acc 1"},
                "type": "ISK",
                "totalValue": {"value": 1000, "unit": "SEK"},
                "buyingPower": {"value": 500, "unit": "SEK"},
                "status": "ACTIVE",
            }
        ]
    }
    overview_two = {
        "accounts": [
            {
                "id": "acc-2",
                "name": {"defaultName": "Acc 2", "userDefinedName": "Acc 2"},
                "type": "ISK",
                "totalValue": {"value": 1500, "unit": "SEK"},
                "buyingPower": {"value": 700, "unit": "SEK"},
                "status": "ACTIVE",
            }
        ]
    }
    portfolio = {"withOrderbook": [], "withoutOrderbook": []}

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            first = app.register_tenant_session(FakeAvanza(), overview_one, portfolio, [], [], label="Session One")
            second = app.register_tenant_session(FakeAvanza(), overview_two, portfolio, [], [], label="Session Two")
            app.load_active_state_from_tenant(first)
            app.query_one("#login-screen").display = False
            app.query_one("#workspace").display = True
            app.apply_accounts_overview(overview_one, announce=False)
            app.refresh_session_select_options()
            app.query_one("#session-select", Select).value = first.session_id
            app.logout_selected_session()
            await pilot.pause()

            assert first.session_id not in app.tenant_sessions
            assert app.active_session_id == second.session_id
            assert app.avanza is second.avanza

    asyncio.run(run_app())


def test_logout_selected_session_logs_out_to_login_screen_when_last_session_removed():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    overview = {
        "accounts": [
            {
                "id": "acc-1",
                "name": {"defaultName": "Acc 1", "userDefinedName": "Acc 1"},
                "type": "ISK",
                "totalValue": {"value": 1000, "unit": "SEK"},
                "buyingPower": {"value": 500, "unit": "SEK"},
                "status": "ACTIVE",
            }
        ]
    }
    portfolio = {"withOrderbook": [], "withoutOrderbook": []}

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            first = app.register_tenant_session(FakeAvanza(), overview, portfolio, [], [], label="Session One")
            app.load_active_state_from_tenant(first)
            app.query_one("#login-screen").display = False
            app.query_one("#workspace").display = True
            app.apply_accounts_overview(overview, announce=False)
            app.refresh_session_select_options()
            app.query_one("#session-select", Select).value = first.session_id
            app.logout_selected_session()
            await pilot.pause()

            assert not app.tenant_sessions
            assert app.avanza is None
            assert app.query_one("#login-screen").display is True
            assert app.query_one("#workspace").display is False

    asyncio.run(run_app())


def test_tui_refresh_selected_session_opens_reauth_modal():
    from avanza_mcp.tui.app import AvanzaTradingTui

    class FakeAvanza:
        pass

    overview = {
        "accounts": [
            {
                "id": "acc-1",
                "name": {"defaultName": "Acc 1", "userDefinedName": "Acc 1"},
                "type": "ISK",
                "totalValue": {"value": 1000, "unit": "SEK"},
                "buyingPower": {"value": 500, "unit": "SEK"},
                "status": "ACTIVE",
            }
        ]
    }
    portfolio = {"withOrderbook": [], "withoutOrderbook": []}

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            session = app.register_tenant_session(FakeAvanza(), overview, portfolio, [], [], label="Session One")
            app.load_active_state_from_tenant(session)
            app.query_one("#login-screen").display = False
            app.query_one("#workspace").display = True
            app.apply_accounts_overview(overview, announce=False)
            app.refresh_session_select_options()
            app.query_one("#session-select", Select).value = session.session_id
            app.handle_refresh_selected_session()
            await pilot.pause()

            assert app.query_one("#extra-login-modal").display is True
            assert app.login_target_session_id == session.session_id
            assert "Refresh selected session login" in str(app.query_one("#extra-login-title", Static).render())
            assert app.query_one("#extra-session-label", Input).value == "Session One"

    asyncio.run(run_app())


def test_tui_1password_login_uses_op_credentials(monkeypatch, tmp_path):
    from avanza_mcp.tui.app import AvanzaTradingTui

    monkeypatch.setattr("avanza_mcp.config.MCP_SESSION_FILE", tmp_path / "mcp-session.json")
    monkeypatch.setattr(
        "avanza_mcp.auth.onepassword_credentials",
        lambda item, vault=None: {
            "username": "alice",
            "password": "secret-password",
            "totpToken": "123456",
        },
    )

    class FakeAvanza:
        def __init__(self, credentials):
            self.credentials = credentials

        def get_overview(self):
            return {
                "accounts": [
                    {
                        "id": "acc-1",
                        "name": "ISK",
                        "type": "ISK",
                        "totalValue": {"value": 1000, "unit": "SEK"},
                        "buyingPower": {"value": 500, "unit": "SEK"},
                        "status": "ACTIVE",
                    }
                ]
            }

        def get_accounts_positions(self):
            return {"withOrderbook": [], "withoutOrderbook": []}

        def get_all_stop_losses(self):
            return []

        def get_orders(self):
            return []

    monkeypatch.setattr("avanza_mcp.core.login.Avanza", FakeAvanza)

    async def run_app() -> None:
        app = AvanzaTradingTui()
        async with app.run_test() as pilot:
            app.query_one("#onepassword-item").value = "Avanza"
            app.query_one("#onepassword-vault").value = "Private"

            app.handle_1password_login()
            await pilot.pause()

            assert app.query_one("#login-screen").display is False
            assert app.query_one("#workspace").display is True
            assert app.query_one("#password").value == ""
            assert app.query_one("#totp").value == ""
            assert app.selected_account_id == "acc-1"

    asyncio.run(run_app())


def test_prompt_credentials_uses_totp_token(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _prompt: "alice")
    prompts = iter(["secret-password", "123456"])
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(prompts))

    credentials = prompt_credentials(None)

    assert credentials == {
        "username": "alice",
        "password": "secret-password",
        "totpToken": "123456",
    }


def test_onepassword_credentials_reads_item_and_otp(monkeypatch):
    calls = []

    class Result:
        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(command, check, capture_output, text, timeout):
        calls.append(command)
        if command[:3] == ["op", "item", "get"] and "--format" in command:
            return Result(json.dumps({
                "fields": [
                    {"label": "username", "value": "alice"},
                    {"label": "password", "value": "secret-password"},
                ]
            }))
        if command[:3] == ["op", "item", "get"] and "--otp" in command:
            return Result("123456\n")
        raise AssertionError(command)

    monkeypatch.setattr("subprocess.run", fake_run)

    credentials = onepassword_credentials("Avanza", "Private")

    assert credentials == {
        "username": "alice",
        "password": "secret-password",
        "totpToken": "123456",
    }
    assert calls == [
        ["op", "item", "get", "Avanza", "--format", "json", "--vault", "Private"],
        ["op", "item", "get", "Avanza", "--otp", "--vault", "Private"],
    ]


def test_render_accounts_overview_outputs_human_table(capsys):
    from avanza_mcp.rendering import render_accounts_overview

    render_accounts_overview(
        {
            "accounts": [
                {
                    "id": "acc-1",
                    "name": {"defaultName": "ISK", "userDefinedName": "Trading"},
                    "type": "ISK",
                    "totalValue": {"value": 1000, "unit": "SEK"},
                    "buyingPower": {"value": 250, "unit": "SEK"},
                    "status": "ACTIVE",
                }
            ]
        }
    )
    output = capsys.readouterr().out

    assert "Accounts" in output
    assert "Trading" in output
    assert "1000 SEK" in output
    assert '"accounts"' not in output


def test_stoploss_set_dry_run_does_not_require_login(capsys):
    parser = build_parser()
    args = parser.parse_args(
        [
            "stoploss",
            "set",
            "--account-id",
            "acc-1",
            "--order-book-id",
            "ob-1",
            "--trigger-type",
            "follow-upwards",
            "--trigger-value",
            "5",
            "--trigger-value-type",
            "%",
            "--valid-until",
            TEST_VALID_UNTIL,
            "--order-type",
            "sell",
            "--order-price",
            "1",
            "--order-price-type",
            "%",
            "--volume",
            "10",
        ]
    )

    args.func(args)
    output = capsys.readouterr().out

    assert "Dry Run" in output
    assert "Account: acc-1" in output
    assert "Order book: ob-1" in output
    assert "Trigger: FOLLOW_UPWARDS 5.0%" in output
    assert "Order valid days after trigger: 1" in output
    assert "Derived order expiry (if triggered today):" in output
    assert '"account_id"' not in output


def test_stoploss_set_dry_run_allows_explicit_order_valid_days(capsys):
    parser = build_parser()
    args = parser.parse_args(
        [
            "stoploss",
            "set",
            "--account-id",
            "acc-1",
            "--order-book-id",
            "ob-1",
            "--trigger-type",
            "follow-upwards",
            "--trigger-value",
            "5",
            "--order-price",
            "1",
            "--volume",
            "10",
            "--order-valid-days",
            "3",
        ]
    )

    args.func(args)
    output = capsys.readouterr().out

    assert "Order valid days after trigger: 3" in output


def _confirmed_monetary_stoploss_args(
    command: str,
    *,
    order_book_id: str = "ob-currency",
) -> argparse.Namespace:
    values = [
        "stoploss",
        command,
        "--account-id",
        "acc-1",
        "--order-book-id",
        order_book_id,
        "--trigger-type",
        "less-or-equal",
        "--trigger-value",
        "95",
        "--order-type",
        "sell",
        "--order-price",
        "94",
        "--volume",
        "2",
        "--confirm",
    ]
    if command == "edit":
        values[2:2] = ["--stop-loss-id", "sl-old"]
    return build_parser().parse_args(values)


@pytest.mark.parametrize("command", ["set", "edit"])
def test_console_live_monetary_stop_rejects_unresolved_or_heuristic_currency(monkeypatch, command):
    class FakeAvanza:
        def __init__(self):
            self.placed = 0
            self.deleted = 0

        def get_market_data(self, _order_book_id):
            return {
                "marketPlaceName": "NASDAQ",
                "countryCode": "US",
                "quote": {"last": 100.0, "buy": 99.0, "sell": 101.0},
            }

        def search_for_stock(self, _query, _limit):
            return {
                "stocks": [
                    {
                        "id": "ob-currency",
                        "name": "Currency Test",
                        "marketPlaceName": "NASDAQ",
                        "countryCode": "US",
                    }
                ]
            }

        def place_stop_loss_order(self, **_kwargs):
            self.placed += 1

        def delete_stop_loss_order(self, *_args):
            self.deleted += 1

    fake = FakeAvanza()
    monkeypatch.setattr("avanza_mcp.cli.connect", lambda _args: fake)
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})

    args = _confirmed_monetary_stoploss_args(command)
    with pytest.raises(ValueError, match="USD is unverified.*MARKET_COUNTRY_INFERENCE"):
        args.func(args)
    assert fake.placed == 0
    assert fake.deleted == 0


@pytest.mark.parametrize("command", ["set", "edit"])
def test_console_live_monetary_stop_rejects_static_known_currency_without_remote_readback(monkeypatch, command):
    class FakeAvanza:
        def __init__(self):
            self.placed = 0
            self.deleted = 0

        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 100.0, "buy": 99.0, "sell": 101.0}}

        def search_for_stock(self, _query, _limit):
            return {"stocks": []}

        def place_stop_loss_order(self, **_kwargs):
            self.placed += 1

        def delete_stop_loss_order(self, *_args):
            self.deleted += 1

    fake = FakeAvanza()
    monkeypatch.setattr("avanza_mcp.cli.connect", lambda _args: fake)
    monkeypatch.setattr("avanza_mcp.avanza_ext.avanza_private_get", lambda *_args, **_kwargs: {})

    args = _confirmed_monetary_stoploss_args(command, order_book_id="5269")
    with pytest.raises(ValueError, match="SEK is unverified.*KNOWN_ORDERBOOK_METADATA"):
        args.func(args)
    assert fake.placed == 0
    assert fake.deleted == 0


@pytest.mark.parametrize("command", ["set", "edit"])
def test_console_live_monetary_stop_accepts_verified_eur(monkeypatch, command):
    class FakeAvanza:
        def __init__(self):
            self.placed = 0
            self.deleted = 0

        def get_market_data(self, _order_book_id):
            return {
                "orderbookId": "ob-currency",
                "quote": {
                    "currency": "EUR",
                    "last": 100.0,
                    "buy": 99.0,
                    "sell": 101.0,
                }
            }

        def place_stop_loss_order(self, **_kwargs):
            self.placed += 1
            return {"stoplossOrderId": "sl-new"}

        def delete_stop_loss_order(self, *_args):
            self.deleted += 1
            return {"status": "DELETED"}

    fake = FakeAvanza()
    monkeypatch.setattr("avanza_mcp.cli.connect", lambda _args: fake)

    args = _confirmed_monetary_stoploss_args(command)
    args.func(args)

    assert fake.placed == 1
    assert fake.deleted == (1 if command == "edit" else 0)


def test_console_currency_enrichment_is_guide_first_and_skips_conflicting_search(monkeypatch):
    class FakeAvanza:
        def __init__(self):
            self.placed = 0
            self.search_calls = 0

        def get_market_data(self, _order_book_id):
            return {"quote": {"last": 100.0, "buy": 99.0, "sell": 101.0}}

        def search_for_stock(self, _query, _limit):
            self.search_calls += 1
            return {
                "stocks": [
                    {
                        "id": "ob-currency",
                        "name": "Conflicting Search Listing",
                        "tickerSymbol": "CONFLICT",
                        "marketPlaceName": "NASDAQ",
                        "countryCode": "US",
                        "currency": "USD",
                        "instrumentType": "STOCK",
                    }
                ]
            }

        def place_stop_loss_order(self, **_kwargs):
            self.placed += 1
            return {"stoplossOrderId": "sl-guide-first"}

    fake = FakeAvanza()
    monkeypatch.setattr("avanza_mcp.cli.connect", lambda _args: fake)
    monkeypatch.setattr(
        "avanza_mcp.avanza_ext.avanza_private_get",
        lambda *_args, **_kwargs: {
            "orderbookId": "ob-currency",
            "name": "Guide Listing",
            "tickerSymbol": "GUIDE",
            "marketPlaceName": "XETRA",
            "countryCode": "DE",
            "instrumentType": "STOCK",
            "listing": {
                "currency": "EUR",
                "marketPlaceName": "XETRA",
                "countryCode": "DE",
                "tickerSymbol": "GUIDE",
            },
        },
    )

    args = _confirmed_monetary_stoploss_args("set")
    args.func(args)

    assert fake.placed == 1
    assert fake.search_calls == 0


def test_console_live_monetary_stop_rejects_nested_guide_orderbook_mismatch(monkeypatch):
    class FakeAvanza:
        def __init__(self):
            self.placed = 0

        def get_market_data(self, _order_book_id):
            return {
                "orderbookId": "ob-currency",
                "quote": {"currency": "USD", "last": 100.0, "buy": 99.0, "sell": 101.0},
            }

        def search_for_stock(self, _query, _limit):
            return {
                "stocks": [
                    {
                        "id": "ob-currency",
                        "name": "Exact Search Listing",
                        "tickerSymbol": "EXACT",
                        "marketPlaceName": "NASDAQ",
                        "countryCode": "US",
                        "currency": "USD",
                        "instrumentType": "STOCK",
                    }
                ]
            }

        def place_stop_loss_order(self, **_kwargs):
            self.placed += 1

    fake = FakeAvanza()
    monkeypatch.setattr("avanza_mcp.cli.connect", lambda _args: fake)
    monkeypatch.setattr(
        "avanza_mcp.avanza_ext.avanza_private_get",
        lambda *_args, **_kwargs: {
            "orderbookId": "ob-currency",
            "name": "Conflicted Guide",
            "listing": {
                "orderbookId": "ob-foreign",
                "currency": "EUR",
                "tickerSymbol": "WRONG",
                "marketPlaceName": "XETRA",
                "countryCode": "DE",
            },
        },
    )

    with pytest.raises(ValueError, match="currency .* is unverified"):
        _confirmed_monetary_stoploss_args("set").func(_confirmed_monetary_stoploss_args("set"))
    assert fake.placed == 0
