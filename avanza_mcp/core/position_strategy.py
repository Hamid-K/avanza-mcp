"""Kernel integration for durable per-position strategy plans."""

import hashlib
import json
from itertools import chain
from math import isfinite
from typing import Any, Iterable

from avanza_mcp import config
from avanza_mcp.position_strategy_registry import PositionStrategyRegistry
from avanza_mcp.records import stop_loss_mcp_dict
from avanza_mcp.stoploss_strategy_registry import StopLossStrategyRegistry, stoploss_strategy_fingerprint
from avanza_mcp.utils import nested_value


def native_id(label: str, *values: Any, required: bool = True) -> str:
    """Absence or contradictory native aliases cannot prove scope."""
    identifiers = set()
    for value in values:
        if value is None or value == "":
            continue
        if type(value) not in (str, int) or not str(value).strip() or str(value).strip() != str(value):
            raise ValueError(f"Invalid native {label}.")
        identifiers.add(str(value))
    if len(identifiers) > 1 or required and not identifiers:
        raise ValueError(f"Missing or ambiguous native {label}.")
    return next(iter(identifiers), "")


def native_account_id(row: dict, group: str = "") -> str:
    return native_id("account ID", group, row.get("accountId"), row.get("account_id"),
                     nested_value(row, "account", "id"), nested_value(row, "account", "accountId"),
                     nested_value(row, "account", "account_id"))


def native_book_id(row: dict, *, required: bool = True) -> str:
    # A generic instrument or fund ID is not a native orderbook ID.
    return native_id(
        "orderbook ID", row.get("orderBookId"), row.get("orderbookId"), row.get("order_book_id"), row.get("orderbook_id"),
        nested_value(row, "orderbook", "id"), nested_value(row, "orderBook", "id"),
        nested_value(row, "instrument", "orderbook", "id"), nested_value(row, "instrument", "orderBook", "id"),
        nested_value(row, "instrument", "orderBookId"), nested_value(row, "instrument", "orderbook_id"),
        required=required,
    )


def native_quantity(value: Any) -> int | float:
    if isinstance(value, dict):
        value = value.get("value")
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("Missing or invalid finite native quantity.")
    return value


def evidence_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


_REGULAR_BUCKETS = ("orders", "items", "openOrders", "buyOrders", "sellOrders")
_FUND_BUCKETS = ("fundOrders", "fund_orders")


def _native_orders(payload: Any, account_id: str, *, require_funds: bool):
    """Enumerate raw rows before display deduplication; retain grouped scope."""
    if isinstance(payload, list):
        if require_funds:
            raise ValueError("Retirement needs explicit regular and fund order collections.")
        for item in payload:
            yield "orders", item, ""
        return
    regular_buckets = set()
    funds = False
    for index, container in enumerate(chain((payload,), payload.get("accounts", []))):
        group = native_id("order account group", container.get("id")) if index else ""
        # A partial page, unknown collection or nested error cannot prove zero.
        allowed = {*_REGULAR_BUCKETS, *_FUND_BUCKETS, "cancelledOrders", "error", "errors"}
        allowed.update(("id", "name") if index else ("accounts",))
        if set(container) - allowed:
            raise ValueError("Unsupported or incomplete native open-order envelope.")
        if "cancelledOrders" in container:
            cancelled = container["cancelledOrders"]
            if not isinstance(cancelled, list):
                raise ValueError("Malformed native cancelled order collection.")
            for item in cancelled:
                if not isinstance(item, dict):
                    raise ValueError("Malformed native cancelled order.")
                if native_account_id(item, group) == account_id and (
                    not native_book_id(item) or item.get("status") not in {"CANCELLED", "CANCELED"}
                    or item.get("error") or item.get("errors")
                ):
                    raise ValueError("Unresolved order in the native cancelled collection.")
        for key in (*_REGULAR_BUCKETS, *_FUND_BUCKETS):
            if key not in container:
                continue
            if group in ("", account_id):
                if key in _REGULAR_BUCKETS:
                    regular_buckets.add(key)
                else:
                    funds = True
            for item in container[key]:
                yield key, item, group
    regular = bool(regular_buckets & {"orders", "items", "openOrders"}
                   or {"buyOrders", "sellOrders"} <= regular_buckets)
    if not regular or require_funds and not funds:
        raise ValueError("Missing exact regular or fund order collection.")


class CorePositionStrategyMixin:
    """Expose reviewed position-plan operations to MCP and snapshots."""

    def init_position_strategy_state(self) -> None:
        self.position_strategy_registry_path = config.POSITION_STRATEGY_REGISTRY_FILE
        self.position_strategy_registry = PositionStrategyRegistry(
            self.position_strategy_registry_path
        )

    def require_exact_position_scope(self, arguments: dict[str, Any]) -> dict[str, str]:
        tenant = native_id("tenant_session_id", arguments.get("tenant_session_id"))
        account = native_id("account_id", arguments.get("account_id"))
        if tenant != self.active_session_id or arguments.get("session_id", tenant) != tenant:
            raise ValueError("Explicit tenant_session_id does not match the authenticated session.")
        context = self.tenant_session_by_id(tenant)
        if not context.auth_valid or sum(str(item.get("id")) == account for item in context.accounts) != 1:
            raise ValueError("Account is not exactly identified in the authenticated tenant.")
        return {"tenant_session_id": tenant, "account_id": account}

    def exact_position_exposure(
        self, avanza, account_id: str, books: set[str], *, require_funds: bool = False,
        stop_inventory: dict[str, dict] | None = None, instrument_names: dict[str, str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Read full fresh native collections, never infer zero from an omitted/filtered row."""
        states = {
            book: {
                "account_id": account_id, "orderbook_id": book, "holding": 0,
                "active_buy_volume": 0, "active_sell_volume": 0, "active_buy_count": 0, "active_sell_count": 0,
                "open_buy_volume": 0, "open_sell_volume": 0, "open_buy_count": 0, "open_sell_count": 0,
                "fund_order_count": 0, "failed_order_count": 0, "unresolved_order_count": 0,
            } for book in books
        }
        portfolio = self.cached_portfolio_data(avanza, account_id, refresh=True)
        if ("withOrderbook" not in portfolio or
                set(portfolio) - {"withOrderbook", "withoutOrderbook", "cashPositions", "error", "errors"}):
            raise ValueError("Unsupported or incomplete native portfolio envelope.")
        holdings = set()
        for section in ("withOrderbook", "withoutOrderbook"):
            for row in portfolio.get(section, []):
                if native_account_id(row) != account_id:
                    continue
                book = native_book_id(row)
                if book not in books:
                    continue
                volume = native_quantity(row.get("volume"))
                if book in holdings or volume < 0:
                    raise ValueError("Ambiguous native holding for the reviewed book.")
                holdings.add(book)
                states[book]["holding"] = volume
                if instrument_names is not None:
                    instrument_names[book] = nested_value(row, "instrument", "name")

        # Read the full stop list, not its account-filtered projection: a row
        # with conflicting account aliases must not disappear before validation.
        stops = avanza.get_all_stop_losses()
        if not isinstance(stops, list) or not all(isinstance(row, dict) for row in stops):
            raise ValueError("Stop-loss response is not a complete native list.")
        orders, _items = self.cached_open_order_items(avanza, account_id, refresh=True, require_raw=True)
        seen = set()

        def exposure(row, bucket, group=""):
            if bucket == "stops" and stop_inventory is not None:
                ident = native_id("stop ID", row.get("stopLossId"), row.get("id"))
                if ident in stop_inventory:
                    raise ValueError("Ambiguous native stop identity in tenant-wide readback.")
                stop_inventory[ident] = row
            if native_account_id(row, group) != account_id:
                return
            book = native_book_id(row)
            stop = bucket == "stops"
            status = str(row.get("status") or "").upper()
            known_statuses = {"ACTIVE"} if stop else {"ACTIVE", "OPEN", "WAITING", "PENDING", "QUEUED"}
            if status not in known_statuses or row.get("error") or row.get("errors"):
                raise ValueError("Failed or unresolved native stop/order status.")
            if bucket in _FUND_BUCKETS:
                if book in books:
                    raise ValueError("A fund order remains for the reviewed book.")
                return
            ident = native_id("stop/order ID", row.get("stopLossId") if stop else row.get("orderId"), row.get("id"))
            if (stop, ident) in seen:
                raise ValueError("Duplicate or ambiguous native stop/order ID.")
            seen.add((stop, ident))
            sides = {str(value).upper() for value in (
                nested_value(row, "order", "type") if stop else row.get("type"),
                row.get("side"), row.get("orderType"), row.get("order_type"),
                {"buyOrders": "BUY", "sellOrders": "SELL"}.get(bucket),
            ) if value not in (None, "")}
            if len(sides) != 1 or not sides <= {"BUY", "SELL"}:
                raise ValueError("Missing or contradictory native stop/order side.")
            if book not in books:
                return
            volume = native_quantity(nested_value(row, "order", "volume") if stop else row.get("volume"))
            if volume <= 0 or stop and row.get("volume") is not None and native_quantity(row["volume"]) != volume:
                raise ValueError("Unresolved or contradictory native stop/order Antal.")
            key = f"{'active' if stop else 'open'}_{sides.pop().lower()}"
            states[book][f"{key}_count"] += 1
            states[book][f"{key}_volume"] += volume

        for row in stops:
            exposure(row, "stops")
        for bucket, row, group in _native_orders(orders, account_id, require_funds=require_funds):
            exposure(row, bucket, group)
        return states

    def mixed_stop_evidence(self, scope: dict, inventory: dict, absent_ids: list) -> tuple[list, list]:
        """Bind active rows and any optional absent-row observation to fresh on-disk attestations."""
        registry = StopLossStrategyRegistry(self.stoploss_strategy_registry_path)
        registry.ensure_writable()
        if (not isinstance(absent_ids, list) or not all(isinstance(s, str) and s and s == s.strip() for s in absent_ids)
                or len(set(absent_ids)) != len(absent_ids)):
            raise ValueError("absent_stop_ids must contain distinct nonblank stop IDs.")
        if set(absent_ids) & inventory.keys():
            raise ValueError("A named absent stop remains in the native tenant stop list.")
        current_ids = [sid for sid, row in inventory.items()
                       if native_account_id(row) == scope["account_id"] and native_book_id(row) == scope["orderbook_id"]]
        current, absent = [], []
        for sid in sorted(current_ids + absent_ids):
            entry = registry.lookup(scope["account_id"], sid)
            if (not entry or any(entry.get(k) != v for k, v in scope.items())
                    or entry.get("side") != "SELL" or entry.get("stop_loss_id") != sid
                    or entry.get("source") not in {"MCP_REVIEWED_BACKFILL", "MCP_EDIT", "MCP_SET", "TUI_EDIT", "TUI_SET"}
                    or not entry.get("strategy_intent") or not entry.get("strategy_reason")
                    or not all(isinstance(entry.get(k), str) and entry[k].strip()
                               for k in ("trigger_type", "trigger_value_type", "order_price_type", "valid_until"))
                    or not all(type(entry.get(k)) in (int, float) and isfinite(entry[k])
                               for k in ("trigger_value", "order_price"))):
                raise ValueError("Missing or untrusted exact-book SELL stop evidence.")
            proof = {
                **scope, "stop_loss_id": sid, "side": entry["side"], "antal": entry["volume"],
                "recorded_at": entry["recorded_at"], "valid_until": entry["valid_until"],
                "reviewed_stop_record": entry,
            }
            if sid in inventory:
                raw = inventory[sid]
                fingerprint = stoploss_strategy_fingerprint(stop_loss_mcp_dict(raw))
                if (any(entry.get(k) != value for k, value in fingerprint.items())
                        or native_quantity(nested_value(raw, "trigger", "value")) != entry["trigger_value"]
                        or native_quantity(nested_value(raw, "order", "price")) != entry["order_price"]
                        or native_quantity(nested_value(raw, "order", "volume")) != entry["volume"]):
                    raise ValueError("Native surviving stop does not match its durable reviewed fingerprint.")
                current.append({**proof, "native_source": "AVANZA_ACTIVE_STOP_AND_REGISTRY",
                                "native_row_sha256": evidence_digest(raw)})
            else:
                absent.append({**proof, "native_source": "BROKER_REVIEWED_STOP_REGISTRY",
                               "native_row_sha256": evidence_digest(entry), "terminal_cause": "UNKNOWN",
                               "observation": "ABSENT_AFTER_RECORDED_VALIDITY"})
        return current, absent

    def position_strategy_summary(
        self,
        account_id: str,
        positions: Iterable[dict[str, Any]],
        stoplosses: Iterable[dict[str, Any]],
        open_orders: Iterable[dict[str, Any]],
        *,
        prune_stale: bool = False,
        orderbook_ids: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        return self.position_strategy_registry.reconcile_account(
            account_id,
            positions,
            stoplosses,
            open_orders,
            prune_stale=prune_stale,
            orderbook_ids=orderbook_ids,
        )

    def ensure_position_strategy_registry_writable(self) -> None:
        self.position_strategy_registry.ensure_writable()

    def preview_existing_position_strategies(
        self,
        candidates: Iterable[dict[str, Any]],
        *,
        source: str,
    ) -> list[dict[str, Any]]:
        return self.position_strategy_registry.preview_many_existing(
            candidates,
            tenant_session_id=self.active_session_id,
            source=source,
        )

    def persist_existing_position_strategies(
        self,
        candidates: Iterable[dict[str, Any]],
        *,
        source: str,
    ) -> list[dict[str, Any]]:
        return self.position_strategy_registry.register_many_existing(
            candidates,
            tenant_session_id=self.active_session_id,
            source=source,
        )
