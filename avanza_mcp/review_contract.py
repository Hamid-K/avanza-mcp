"""Shared, strict inputs for review evidence. No implicit account or clock."""

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any


REVIEW_MODES = ("governance", "operational")
REGISTRY_TOOLS = (
    "avanza_position_strategy_register_batch",
    "avanza_position_strategy_reconcile_campaign",
    "avanza_position_campaign_baseline_register",
)


def review_mode(request: dict) -> str:
    mode = request.get("review_mode", "governance")
    require(mode in REVIEW_MODES, "Unsupported review_mode.")
    return mode


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def text(value: Any, field: str) -> str:
    require(isinstance(value, str) and value and value == value.strip(), f"Invalid {field}.")
    return value


def instant(value: Any, field: str) -> datetime:
    try:
        value = text(value, field)
        require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.][0-9]{1,6})?)?"
                             r"(?:Z|[+-][0-9]{2}:[0-5][0-9])", value) and not value.endswith("-00:00"), field)
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be a timezone-aware ISO timestamp.") from exc


def digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def exact_scope(row: dict[str, Any]) -> tuple[str, str]:
    require(isinstance(row, dict), "Review scope must be an object.")
    tenant = text(row.get("tenant_session_id"), "tenant_session_id")
    account = text(row.get("account_id"), "account_id")
    require("*" not in tenant and "*" not in account, "Review requires exact tenant and account IDs.")
    return tenant, account
