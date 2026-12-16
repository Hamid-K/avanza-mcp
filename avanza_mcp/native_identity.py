"""Resolve native Avanza identities before display normalization."""

from typing import Any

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
