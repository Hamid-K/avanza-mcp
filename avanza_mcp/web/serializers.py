"""JSON serializers for the Web UI.

WS-push payloads are built strictly from kernel caches (no network calls, so
they are safe to build from any thread); REST endpoints may pass refresh
flags through to the kernel snapshot methods which own the caching rules.
"""

from typing import Any

from avanza_mcp.config import PROFIT_METRIC_MODES
from avanza_mcp.paper import paper_orders
from avanza_mcp.records import position_mcp_dict, stop_loss_account_id
from avanza_mcp.rendering import (
    account_display_name,
    account_id_for_item,
    account_performance_window_summary,
    account_profit_summary_from_avanza,
    amount,
    compact_account_type,
    market_clock_text,
    open_order_mcp_dict,
    portfolio_day_summary,
    profit_metric_label,
    realtime_status,
)


def account_summary(account: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(account, dict):
        return {}
    return {
        "id": str(account.get("id", "")),
        "name": account_display_name(account),
        "type": compact_account_type(account.get("type", "") or account.get("accountType", "")),
        "total_value": amount(account, "totalValue"),
        "buying_power": amount(account, "buyingPower"),
        "status": str(account.get("status", "")) or "-",
    }


def profit_metrics(
    account: dict[str, Any] | None,
    portfolio_data: dict[str, Any] | None,
    account_id: str | None,
) -> dict[str, dict[str, Any]]:
    metrics: dict[str, dict[str, Any]] = {}
    for mode in PROFIT_METRIC_MODES:
        profit_amount: float | None = None
        profit_percent: float | None = None
        unit = "SEK"
        if account and portfolio_data is not None:
            if mode == "total":
                profit_amount, profit_percent, unit = account_profit_summary_from_avanza(account)
            elif mode == "day":
                profit_amount, profit_percent, unit = account_performance_window_summary(account, mode)
                if profit_amount is None and profit_percent is None:
                    profit_amount, profit_percent, unit = portfolio_day_summary(portfolio_data, account_id, account)
            elif mode == "since_start":
                profit_amount, profit_percent, unit = account_performance_window_summary(account, mode)
                if profit_amount is None and profit_percent is None:
                    profit_amount, profit_percent, unit = account_profit_summary_from_avanza(account)
            else:
                profit_amount, profit_percent, unit = account_performance_window_summary(account, mode)
        metrics[mode] = {
            "label": profit_metric_label(mode),
            "amount": profit_amount,
            "percent": profit_percent,
            "unit": unit,
        }
    return metrics


def sessions_payload(kernel: Any) -> dict[str, Any]:
    sessions = []
    for session_id, context in kernel.tenant_sessions.items():
        sessions.append(
            {
                "session_id": session_id,
                "label": context.label,
                "color": context.color,
                "auth_valid": bool(context.auth_valid),
                "auth_error": str(context.auth_error or ""),
                "selected_account_id": context.selected_account_id,
                "accounts": [account_summary(a) for a in context.accounts],
            }
        )
    return {"sessions": sessions, "active_session_id": kernel.active_session_id}


def portfolio_payload(kernel: Any) -> dict[str, Any]:
    """Cache-only portfolio payload: rows, metrics, realtime status."""
    data = kernel.latest_portfolio_data
    account_id = kernel.selected_account_id
    rows: list[dict[str, Any]] = []
    if isinstance(data, dict):
        for section in ("withOrderbook", "withoutOrderbook"):
            for item in data.get(section, []):
                if not isinstance(item, dict):
                    continue
                if not account_id or account_id_for_item(item) != account_id:
                    continue
                orderbook_id = str(((item.get("instrument") or {}).get("orderbook") or {}).get("id", ""))
                status = kernel.realtime_status_by_order_book.get(orderbook_id, "") or realtime_status(item) or "unknown"
                rows.append(position_mcp_dict(item, status))
    account = kernel.account_by_id(account_id) if account_id else None
    return {
        "account_id": account_id,
        "tenant_session_id": kernel.active_session_id,
        "account": account_summary(account),
        "rows": rows,
        "metrics": profit_metrics(account, data if isinstance(data, dict) else None, account_id),
        "clock": market_clock_text(),
    }


def orders_payload(kernel: Any) -> dict[str, Any]:
    view = kernel.selected_order_view()
    if view["available"]:
        view["items"] = [open_order_mcp_dict(item) for item in view["items"]]
    return {**view, "paper_items": _paper_order_rows(kernel, "Order")}


def _paper_order_rows(kernel: Any, kind: str) -> list[dict[str, Any]]:
    account = kernel.selected_account_id
    if not kernel.active_session_id or not account:
        return []
    rows = []
    for item in paper_orders(kernel.paper_session, account, active_only=True):
        if item.get("kind") != kind:
            continue
        request = item["request"]
        event = request.get("stop_loss_order_event") or {}
        trigger = request.get("stop_loss_trigger") or {}
        rows.append({
            "mode": "Paper", "account_id": account, "id": item.get("id"), "kind": kind,
            "stock": item.get("instrument") or request.get("order_book_id"),
            "side": str(event.get("type") or request.get("order_type") or "").upper(),
            "volume": event.get("volume", request.get("volume")),
            "trigger_or_price": trigger.get("value", request.get("price")),
            "valid_or_created": trigger.get("valid_until") or request.get("valid_until") or item.get("created_at"),
            "status": item.get("status"),
        })
    return rows


def stoplosses_payload(kernel: Any) -> dict[str, Any]:
    account = kernel.selected_account_id
    context = kernel.active_tenant_session()
    snapshot = context.account_snapshots.get(account) if context and account else None
    live = [kernel.stoploss_mcp_row(item) for item in snapshot.stoploss_items
            if stop_loss_account_id(item) == account] if snapshot else []
    return {"account_id": account, "tenant_session_id": kernel.active_session_id,
            "items": live, "paper_items": _paper_order_rows(kernel, "Stop-loss")}


def mcp_status_web_payload(kernel: Any) -> dict[str, Any]:
    with kernel.state_lock:
        running = kernel.mcp_server is not None
        port = 0
        if running:
            try:
                port = int(kernel.mcp_server.server_address[1])
            except Exception:
                port = 0
        return {
            "running": running,
            "url": f"http://127.0.0.1:{port}" if running and port else "",
            "token": kernel.mcp_token or "",
            "read_write": bool(kernel.mcp_write_enabled),
            "paper_mode": bool(kernel.paper_mode_enabled),
            "paper_supported": True,
            "proxy_command": "python avanza_cli.py mcp",
            **kernel.live_authorization_status(),
        }
