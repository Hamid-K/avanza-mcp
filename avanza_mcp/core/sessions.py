"""Tenant-session model: registry, activation state, scoping, and auth state.

UI-agnostic: hosts render session state via their own views; this mixin only
mutates kernel state and reports through the kernel seams.
"""

import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from avanza import Avanza

from avanza_mcp.config import AUTH_ERROR_LOG_THROTTLE_SECONDS, SESSION_ACCENT_COLORS
from avanza_mcp.models import AccountDataSnapshot, AvanzaTenantSession
from avanza_mcp.records import stop_loss_account_id, stop_loss_matches_filters
from avanza_mcp.rendering import (
    account_display_name,
    account_id_for_item,
    account_rows_from_overview,
    default_account,
    fund_order_items,
    open_order_account_id,
    validated_open_order_items,
)
from avanza_mcp.utils import http_status_code_from_exception, is_unauthorized_http_error


class CoreSessionsMixin:
    """Tenant-session registry, activation, snapshots, and auth state."""

    def next_session_color(self) -> str:
        return SESSION_ACCENT_COLORS[len(self.tenant_sessions) % len(SESSION_ACCENT_COLORS)]

    def build_session_id(self, label: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", str(label or "").strip().lower()).strip("-")
        if not slug:
            slug = f"session-{self.session_label_counter}"
            self.session_label_counter += 1
        candidate = slug
        counter = 2
        while candidate in self.tenant_sessions:
            candidate = f"{slug}-{counter}"
            counter += 1
        return candidate

    def auto_session_label(self, accounts: list[dict[str, Any]], fallback: str = "Session") -> str:
        lead = default_account(accounts)
        if isinstance(lead, dict):
            name = account_display_name(lead).strip()
            if name:
                return name
        label = f"{fallback} {self.session_label_counter}"
        self.session_label_counter += 1
        return label

    def active_tenant_session(self) -> AvanzaTenantSession | None:
        if not self.active_session_id:
            return None
        return self.tenant_sessions.get(self.active_session_id)

    def tenant_session_by_id(self, session_id: str) -> AvanzaTenantSession:
        context = self.tenant_sessions.get(str(session_id or "").strip())
        if context is None:
            raise ValueError(f"Unknown session_id: {session_id}")
        return context

    def tenant_session_for_account(self, account_id: str) -> AvanzaTenantSession | None:
        token = str(account_id or "").strip()
        if not token:
            return None
        for context in self.tenant_sessions.values():
            for account in context.accounts:
                if str(account.get("id", "")) == token:
                    return context
        return None

    def account_ids_for_payload(
        self,
        context: AvanzaTenantSession,
        portfolio_data: dict[str, Any] | None,
        stoploss_items: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
    ) -> list[str]:
        account_ids = {str(account.get("id", "")) for account in context.accounts if account.get("id")}
        if context.selected_account_id:
            account_ids.add(str(context.selected_account_id))
        if isinstance(portfolio_data, dict):
            for section in ("withOrderbook", "withoutOrderbook"):
                for item in portfolio_data.get(section, []):
                    if isinstance(item, dict):
                        item_account_id = account_id_for_item(item)
                        if item_account_id:
                            account_ids.add(item_account_id)
        for item in stoploss_items:
            item_account_id = stop_loss_account_id(item)
            if item_account_id:
                account_ids.add(item_account_id)
        for item in open_orders:
            item_account_id = open_order_account_id(item)
            if item_account_id:
                account_ids.add(item_account_id)
        return sorted(account_ids)

    def update_tenant_account_snapshot(
        self,
        context: AvanzaTenantSession,
        account_id: str,
        *,
        portfolio_data: dict[str, Any] | None = None,
        stoploss_items: list[dict[str, Any]] | None = None,
        refreshed_at: datetime | None = None,
    ) -> AccountDataSnapshot:
        token = str(account_id or "").strip()
        snapshot = context.account_snapshots.get(token)
        if snapshot is None:
            snapshot = AccountDataSnapshot(account_id=token)
            context.account_snapshots[token] = snapshot
        now = refreshed_at or datetime.now(timezone.utc)
        if portfolio_data is not None:
            snapshot.portfolio_data = portfolio_data
            snapshot.portfolio_refreshed_at = now
        if stoploss_items is not None:
            snapshot.stoploss_items = [
                item for item in stoploss_items if stop_loss_matches_filters(item, account_id=token)
            ]
            snapshot.stoploss_refreshed_at = now
            snapshot.orders_refreshed_at = now
        snapshot.refreshed_at = now
        snapshot.auth_valid = True
        snapshot.auth_error = ""
        return snapshot

    def update_tenant_session_data_cache(
        self,
        session_id: str,
        overview: dict[str, Any] | None,
        portfolio_data: dict[str, Any] | None,
        stoplosses: Any,
        orders: Any,
        source: Any = None,
    ) -> None:
        context = self.tenant_sessions.get(str(session_id or "").strip())
        if context is None or (source is not None and context.avanza is not source):
            return
        if isinstance(overview, dict):
            accounts = account_rows_from_overview(overview)
            if accounts or isinstance(overview.get("accounts"), list):
                context.accounts = accounts
                self.prune_session_live_authorizations(context.session_id)
                selected = str(context.selected_account_id or "").strip()
                if not selected or not any(str(item.get("id", "")) == selected for item in accounts):
                    default = default_account(accounts)
                    context.selected_account_id = str(default.get("id", "")) if default else None
                if context.session_id == self.active_session_id:
                    self.accounts = list(context.accounts)
                    self.selected_account_id = context.selected_account_id
        stoploss_items = [item for item in stoplosses if isinstance(item, dict)] if isinstance(stoplosses, list) else []
        try:
            open_orders = validated_open_order_items(orders)
        except RuntimeError as exc:
            self.debug_log(f"Open-order read unavailable: {exc}")
            open_orders = None
        refreshed_at = datetime.now(timezone.utc)
        account_ids = self.account_ids_for_payload(context, portfolio_data, stoploss_items, open_orders or [])
        if open_orders is None:
            context.invalidate_open_orders()
        for account_id in account_ids:
            snapshot = self.update_tenant_account_snapshot(
                context,
                account_id,
                portfolio_data=portfolio_data if isinstance(portfolio_data, dict) else None,
                stoploss_items=stoploss_items,
                refreshed_at=refreshed_at,
            )
            if open_orders is not None:
                snapshot.record_open_orders(orders, [
                    row for row in open_orders if open_order_account_id(row) == account_id
                ], refreshed_at)
        selected = str(context.selected_account_id or "").strip()
        if selected:
            snapshot = context.account_snapshots.get(selected)
            if snapshot is not None:
                if isinstance(snapshot.portfolio_data, dict):
                    context.latest_portfolio_data = snapshot.portfolio_data
                context.latest_stoploss_items = list(snapshot.stoploss_items)
                context.latest_open_order_items = list(snapshot.open_order_items)
        if isinstance(orders, Exception) and is_unauthorized_http_error(orders):
            if self.mark_tenant_session_auth_expired_if_confirmed(context.session_id, orders):
                return
        context.auth_valid = True
        context.auth_error = ""
        self.live_refresh_auth_blocked_sessions.discard(context.session_id)
        self.live_refresh_auth_last_notice_at.pop(context.session_id, None)
        self.refresh_session_select_options()
        self.update_session_auth_badge()

    def selected_order_view(self) -> dict[str, Any]:
        """Cache-only view. A failed/never-read source has no actionable display rows."""
        context = self.active_tenant_session()
        account_id = self.selected_account_id
        snapshot = context.account_snapshots.get(account_id) if context and account_id else None
        available = bool(context and context.auth_valid and snapshot and snapshot.open_orders_refreshed_at
                         and snapshot.open_orders_payload is not None)
        last_success = snapshot.open_orders_last_success_at if snapshot else None
        funds = fund_order_items(snapshot.open_orders_payload, account_id=account_id) if available else None
        return {
            "account_id": account_id, "tenant_session_id": self.active_session_id,
            "available": available, "last_success_at": last_success.isoformat() if last_success else None,
            "items": ([row for row in snapshot.open_order_items if open_order_account_id(row) == account_id]
                      if available else None),
            "fund_orders_available": funds is not None, "fund_orders": funds,
            "fund_order_count": len(funds) if funds is not None else None,
        }

    def update_active_selected_account_snapshot(self, context: AvanzaTenantSession) -> None:
        selected = str(context.selected_account_id or "").strip()
        if not selected:
            return
        snapshot = self.update_tenant_account_snapshot(
            context,
            selected,
            portfolio_data=context.latest_portfolio_data if isinstance(context.latest_portfolio_data, dict) else None,
        )
        if not isinstance(snapshot.portfolio_data, dict) and isinstance(context.latest_portfolio_data, dict):
            snapshot.portfolio_data = context.latest_portfolio_data

    def sync_active_state_to_tenant(self) -> None:
        context = self.active_tenant_session()
        if context is None:
            return
        context.accounts = list(self.accounts)
        context.selected_account_id = self.selected_account_id
        context.latest_portfolio_data = self.latest_portfolio_data
        context.latest_stoploss_items = list(self.latest_stoploss_items)
        # A context switch is not a broker read. Never copy a different
        # account's display rows into this account or renew their freshness.
        snapshot = context.account_snapshots.get(str(self.selected_account_id or ""))
        context.latest_open_order_items = list(snapshot.open_order_items) if snapshot else []
        context.holding_volumes_by_order_book = dict(self.holding_volumes_by_order_book)
        context.holding_labels_by_order_book = dict(self.holding_labels_by_order_book)
        context.order_search_labels_by_order_book = dict(self.order_search_labels_by_order_book)
        self.update_active_selected_account_snapshot(context)

    def load_active_state_from_tenant(self, context: AvanzaTenantSession) -> None:
        self.active_session_id = context.session_id
        self.avanza = context.avanza
        self.accounts = list(context.accounts)
        self.selected_account_id = context.selected_account_id
        snapshot = context.account_snapshots.get(str(context.selected_account_id or "").strip())
        self.latest_portfolio_data = (
            snapshot.portfolio_data
            if snapshot is not None and isinstance(snapshot.portfolio_data, dict)
            else context.latest_portfolio_data
        )
        self.latest_stoploss_items = list(snapshot.stoploss_items if snapshot is not None else context.latest_stoploss_items)
        self.latest_open_order_items = list(
            snapshot.open_order_items if snapshot is not None else []
        )
        self.holding_volumes_by_order_book = dict(context.holding_volumes_by_order_book)
        self.holding_labels_by_order_book = dict(context.holding_labels_by_order_book)
        self.order_search_labels_by_order_book = dict(context.order_search_labels_by_order_book)

    def capture_active_runtime_state(self) -> dict[str, Any]:
        return {
            "active_session_id": self.active_session_id,
            "avanza": self.avanza,
            "accounts": list(self.accounts),
            "selected_account_id": self.selected_account_id,
            "latest_portfolio_data": self.latest_portfolio_data,
            "latest_stoploss_items": list(self.latest_stoploss_items),
            "latest_open_order_items": list(self.latest_open_order_items),
            "holding_volumes_by_order_book": dict(self.holding_volumes_by_order_book),
            "holding_labels_by_order_book": dict(self.holding_labels_by_order_book),
            "order_search_labels_by_order_book": dict(self.order_search_labels_by_order_book),
        }

    def restore_active_runtime_state(self, state: dict[str, Any]) -> None:
        self.active_session_id = state.get("active_session_id")
        self.avanza = state.get("avanza")
        self.accounts = list(state.get("accounts") or [])
        self.selected_account_id = state.get("selected_account_id")
        portfolio_data = state.get("latest_portfolio_data")
        self.latest_portfolio_data = portfolio_data if isinstance(portfolio_data, dict) else None
        self.latest_stoploss_items = list(state.get("latest_stoploss_items") or [])
        self.latest_open_order_items = list(state.get("latest_open_order_items") or [])
        self.holding_volumes_by_order_book = dict(state.get("holding_volumes_by_order_book") or {})
        self.holding_labels_by_order_book = dict(state.get("holding_labels_by_order_book") or {})
        self.order_search_labels_by_order_book = dict(state.get("order_search_labels_by_order_book") or {})


    def register_tenant_session(
        self,
        avanza: Avanza,
        overview: dict[str, Any],
        portfolio: dict[str, Any],
        stoplosses: Any,
        orders: Any,
        *,
        label: str | None = None,
    ) -> AvanzaTenantSession:
        accounts = account_rows_from_overview(overview)
        session_label = str(label or "").strip() or self.auto_session_label(accounts)
        session_id = self.build_session_id(session_label)
        context = AvanzaTenantSession(
            session_id=session_id,
            label=session_label,
            color=self.next_session_color(),
            avanza=avanza,
            accounts=accounts,
            selected_account_id=str(default_account(accounts).get("id", "")) if default_account(accounts) else None,
            latest_portfolio_data=portfolio if isinstance(portfolio, dict) else None,
            latest_stoploss_items=[item for item in stoplosses if isinstance(item, dict)] if isinstance(stoplosses, list) else [],
        )
        self.tenant_sessions[session_id] = context
        self.revoke_session_live_authorizations(session_id)
        self.update_tenant_session_data_cache(
            session_id,
            overview,
            portfolio if isinstance(portfolio, dict) else None,
            stoplosses,
            orders,
        )
        return context

    @contextmanager
    def temporary_tenant_scope(self, session_id: str | None) -> Iterator[None]:
        target = str(session_id or "").strip()
        if not target or target == self.active_session_id:
            self.mcp_scope_original_session_id = self.active_session_id
            try:
                yield
            finally:
                self.mcp_scope_original_session_id = None
            return
        context = self.tenant_session_by_id(target)
        current = self.active_session_id
        previous_original = self.mcp_scope_original_session_id
        previous_state = self.capture_active_runtime_state()
        self.sync_active_state_to_tenant()
        self.mcp_scope_original_session_id = current
        self.mcp_scope_depth += 1
        self.load_active_state_from_tenant(context)
        try:
            yield
        finally:
            self.sync_active_state_to_tenant()
            self.restore_active_runtime_state(previous_state)
            self.mcp_scope_original_session_id = previous_original
            self.mcp_scope_depth = max(0, self.mcp_scope_depth - 1)
            if self.mcp_scope_depth == 0 and self.live_refresh_deferred_by_mcp_scope:
                self.live_refresh_deferred_by_mcp_scope = False
                self.safe_call_from_thread(self.refresh_selected_account_live)

    def tenant_session_label(self, session_id: str | None) -> str:
        token = str(session_id or "").strip()
        if not token:
            return "active session"
        context = self.tenant_sessions.get(token)
        return context.label if context else token

    def mark_tenant_session_auth_expired(self, session_id: str | None, exc: Exception) -> None:
        token = str(session_id or "").strip()
        if not token:
            self.write_log(f"[red]Live refresh failed:[/red] {exc}")
            return
        if token not in self.tenant_sessions:
            return
        self.live_refresh_auth_blocked_sessions.add(token)
        context = self.tenant_sessions.get(token)
        if context is not None:
            context.auth_valid = False
            context.auth_error = str(exc)
            self.revoke_session_live_authorizations(token)
            self.on_state_changed("mcp_status")
        now = time.monotonic()
        last_notice = self.live_refresh_auth_last_notice_at.get(token, 0.0)
        if now - last_notice >= AUTH_ERROR_LOG_THROTTLE_SECONDS:
            self.live_refresh_auth_last_notice_at[token] = now
            label = self.tenant_session_label(token)
            self.write_log(
                f"[yellow]Session auth expired:[/yellow] {label}. "
                "Live refresh paused for this session. Re-login it via [bold]Extra Account Login[/bold]."
            )
        self.record_event(
            "app",
            "session_auth_expired",
            {
                "session_id": token,
                "session_label": self.tenant_session_label(token),
                "error": str(exc),
            },
        )
        self.refresh_session_select_options()
        self.update_session_auth_badge()

    def tenant_session_auth_expiry_confirmed(self, session_id: str | None, exc: Exception) -> bool:
        """Return true when an Avanza auth error proves the whole tenant session is dead.

        Avanza sometimes returns 403 for individual endpoints even while the
        login is still valid. Treat 401/Unauthorized as definitive, but verify
        generic 403/Forbidden with the baseline overview endpoint before
        poisoning the session.
        """
        token = str(session_id or "").strip()
        if not token or token not in self.tenant_sessions:
            return False
        status_code = http_status_code_from_exception(exc)
        message = str(exc).lower()
        if status_code == 401 or "unauthorized" in message:
            return True
        if status_code == 403 or "forbidden" in message:
            context = self.tenant_sessions.get(token)
            if context is None:
                return False
            try:
                overview = context.avanza.get_overview()
            except Exception as probe_exc:
                if is_unauthorized_http_error(probe_exc):
                    return True
                self.debug_log(
                    f"auth probe for {token} was inconclusive after endpoint 403: {probe_exc}"
                )
                return False
            if isinstance(overview, dict):
                accounts = account_rows_from_overview(overview)
                if accounts:
                    self.update_tenant_session_accounts(token, accounts)
            self.mark_tenant_session_auth_ok(token)
            self.record_event(
                "app",
                "session_auth_probe_ok",
                {
                    "session_id": token,
                    "session_label": self.tenant_session_label(token),
                    "original_error": str(exc),
                },
            )
            return False
        return False

    def mark_tenant_session_auth_expired_if_confirmed(self, session_id: str | None, exc: Exception) -> bool:
        if not self.tenant_session_auth_expiry_confirmed(session_id, exc):
            return False
        self.mark_tenant_session_auth_expired(session_id, exc)
        return True

    def mark_tenant_session_auth_ok(self, session_id: str | None) -> None:
        token = str(session_id or "").strip()
        if not token:
            return
        if token not in self.tenant_sessions:
            return
        self.live_refresh_auth_blocked_sessions.discard(token)
        context = self.tenant_sessions.get(token)
        if context is not None:
            context.auth_valid = True
            context.auth_error = ""
        self.refresh_session_select_options()
        self.update_session_auth_badge()

    def update_tenant_session_accounts(self, session_id: str, accounts: list[dict[str, Any]]) -> None:
        token = str(session_id or "").strip()
        context = self.tenant_sessions.get(token)
        if context is None:
            return
        context.accounts = list(accounts)
        self.prune_session_live_authorizations(token)
        selected = str(context.selected_account_id or "").strip()
        selection_unchanged = bool(selected and any(str(item.get("id", "")) == selected for item in context.accounts))
        if not selection_unchanged:
            default = default_account(context.accounts)
            context.selected_account_id = str(default.get("id", "")) if default else None
        if token == self.active_session_id:
            self.accounts = list(context.accounts)
            self.selected_account_id = context.selected_account_id
        self.on_state_changed("sessions")
        if selection_unchanged:
            return
        self.refresh_session_select_options()
        self.update_session_auth_badge()

    def extra_session_label(self) -> str:
        return str(self.input_value("extra-session-label") or "").strip() or self.auto_session_label([])

    def logout_all_sessions_state(self) -> None:
        """Pure teardown of every tenant session; hosts add their own UI reset."""
        self.stop_mcp_bridge(announce=False)
        self.tenant_sessions.clear()
        self.active_session_id = None
        self.avanza = None
        self.accounts = []
        self.selected_account_id = None
        self.latest_portfolio_data = None
        self.latest_stoploss_items = []
        self.latest_open_order_items = []
        self.account_snapshot_cache.clear()
        self.position_row_cache = {}
        self.holding_volumes_by_order_book = {}
        self.holding_labels_by_order_book = {}
        self.order_search_labels_by_order_book = {}
        self.live_refresh_auth_blocked_sessions.clear()
        self.live_refresh_auth_last_notice_at.clear()
        self.revoke_all_live_authorizations()
        self.record_event("app", "tenant_sessions_cleared", {})

    def logout_session_state(self, session_id: str) -> None:
        """Remove one tenant session; activates the next one or tears down fully."""
        context = self.tenant_sessions.get(session_id)
        if context is None:
            raise ValueError(f"Unknown session_id: {session_id}")
        was_active = session_id == self.active_session_id
        self.tenant_sessions.pop(session_id, None)
        self.live_refresh_auth_blocked_sessions.discard(session_id)
        self.live_refresh_auth_last_notice_at.pop(session_id, None)
        self.revoke_session_live_authorizations(session_id)
        if self.mcp_scope_original_session_id == session_id:
            self.mcp_scope_original_session_id = None
        self.record_event(
            "app",
            "tenant_session_logged_out",
            {"session_id": session_id, "label": context.label, "was_active": was_active},
        )
        if not self.tenant_sessions:
            self.logout_all_sessions_state()
            return
        if was_active:
            next_context = next(iter(self.tenant_sessions.values()))
            self.active_session_id = None
            self.load_active_state_from_tenant(next_context)
