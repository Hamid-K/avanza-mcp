"""Trusted local account scope and historical governance expectations.

No artifact under validation supplies its own expected account identity. The
public example is documentation only and is never selected implicitly.
"""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCOPE_ENV = "AVANZA_GOVERNANCE_SCOPE_FILE"
DEFAULT_SCOPE_FILE = ROOT / ".avanza_governance_scope.json"
_TOKEN = re.compile(r"__(?:PRIMARY|SECONDARY)_(?:TENANT|ACCOUNT|LABEL)__")
_pinned_scope_path: Path | None = None


class GovernanceScopeError(ValueError):
    """Missing or invalid trusted configuration must stop governance checks."""


@dataclass(frozen=True)
class AccountScope:
    tenant_session_id: str
    account_id: str
    display_name: str


@dataclass(frozen=True)
class GovernanceScope:
    primary: AccountScope
    secondary: AccountScope
    expectations: dict[str, Any]

    @property
    def account_pairs(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (account.tenant_session_id, account.account_id)
            for account in (self.primary, self.secondary)
        )

    def render(self, text: str) -> str:
        values = {
            f"__{role}_{field}__": value
            for role, account in (("PRIMARY", self.primary), ("SECONDARY", self.secondary))
            for field, value in (
                ("TENANT", account.tenant_session_id),
                ("ACCOUNT", account.account_id),
                ("LABEL", account.display_name),
            )
        }
        return _TOKEN.sub(lambda match: values[match.group()], text)


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise GovernanceScopeError("governance config contains a duplicate JSON key")
        result[key] = value
    return result


def _invalid_number(value: str) -> None:
    raise GovernanceScopeError("governance config contains a non-finite number")


def _text(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value == value.strip()
        and not any(ord(char) < 32 for char in value)
        and "__PRIMARY_" not in value
        and "__SECONDARY_" not in value
    )


def _validate_expectations(expectations: dict[str, Any]) -> None:
    """Validate supplied contracts; missing contracts fail when requested."""

    def require(condition: bool) -> None:
        if not condition:
            raise GovernanceScopeError("governance expectations are malformed")

    def count(value: Any) -> bool:
        return type(value) is int and value >= 0

    def counts(value: Any, keys: set[str]) -> bool:
        return isinstance(value, dict) and set(value) == keys and all(
            count(item) for item in value.values()
        )

    known = {
        "manual_exits", "staged_rebuilds", "legacy_buyback", "daily_coverage",
        "portfolio_controls", "source_transition_receipts",
    }
    require(set(expectations).issubset(known))
    for name in ("manual_exits", "staged_rebuilds"):
        if name not in expectations:
            continue
        rows = expectations[name]
        require(isinstance(rows, list) and bool(rows))
        identities = set()
        for row in rows:
            field = "quantity" if name == "manual_exits" else "volumes"
            require(isinstance(row, dict) and set(row) == {"account", "ticker", field})
            require(isinstance(row["account"], str) and row["account"] in {"primary", "secondary"} and _text(row["ticker"]))
            key = (row["account"], row["ticker"])
            require(key not in identities)
            identities.add(key)
            values = [row[field]] if name == "manual_exits" else row[field]
            require(isinstance(values, list) and 1 <= len(values) <= 3)
            require(all(type(value) is int and value > 0 for value in values))
    if "legacy_buyback" in expectations:
        value = expectations["legacy_buyback"]
        require(isinstance(value, dict) and set(value) == {
            "stale_template_count", "active_buy_rows", "recovery_refresh_keys",
            "stop_audits", "manual_classifications", "stage_price_markers",
            "daily_table_markers", "repair_needed_count",
        })
        require(all(count(value[key]) for key in (
            "stale_template_count", "active_buy_rows", "repair_needed_count",
        )))
        for key in ("recovery_refresh_keys", "stage_price_markers"):
            require(isinstance(value[key], list) and bool(value[key]))
            require(all(isinstance(item, str) and item.strip() for item in value[key]))
            require(len(set(value[key])) == len(value[key]))
        for key in ("stop_audits", "manual_classifications"):
            require(isinstance(value[key], dict) and bool(value[key]))
            require(all(isinstance(item, str) and item.strip() for item in value[key].values()))
        require(isinstance(value["daily_table_markers"], list) and bool(value["daily_table_markers"]))
        require(all(isinstance(group, list) and group and all(
            isinstance(item, str) and item.strip() for item in group
        ) for group in value["daily_table_markers"]))
    if "daily_coverage" in expectations:
        value = expectations["daily_coverage"]
        require(counts(value, {
            "candidate_rows", "primary_rows", "secondary_rows", "one_share_rows",
            "low_sek_rows", "without_active_buy_rows", "ladder_dormant", "ledger_only",
            "ladder_gaps", "repair_required", "named_exceptions",
        }))
        require(value["candidate_rows"] > 0 and value["candidate_rows"] == value["primary_rows"] + value["secondary_rows"])
        require(all(value[key] <= value["candidate_rows"] for key in value))
    if "portfolio_controls" in expectations:
        value = expectations["portfolio_controls"]
        require(isinstance(value, dict) and set(value) == {
            "pending_order_counts", "displacement_rows", "buy_governance_counts",
            "relative_child_cap_defects", "live_reconciliation_counts",
            "count_delta_live_minus_pending", "canonical_approval_c_rows",
        })
        for key in ("displacement_rows", "relative_child_cap_defects", "canonical_approval_c_rows"):
            require(count(value[key]))
        for key in ("pending_order_counts", "live_reconciliation_counts", "count_delta_live_minus_pending"):
            require(counts(value[key], {"active_rows", "buy_rows", "sell_rows"}))
        require(counts(value["buy_governance_counts"], {
            "active_buy_rows", "active_sell_rows", "fixed_monetary_buy_rows", "relative_buy_rows",
        }))
    if "source_transition_receipts" in expectations:
        value = expectations["source_transition_receipts"]
        require(isinstance(value, dict) and set(value) == {
            "replacement_artifact", "durable_fill_artifact", "replacement_rows", "durable_fill_rows",
        })
        require(_text(value["replacement_artifact"]) and _text(value["durable_fill_artifact"]))
        require(value["replacement_artifact"] != value["durable_fill_artifact"])
        require(all(count(value[key]) and value[key] > 0 for key in ("replacement_rows", "durable_fill_rows")))


def _scope_path(path: str | Path | None = None) -> Path:
    selected = path if path is not None else os.environ.get(SCOPE_ENV, DEFAULT_SCOPE_FILE)
    if not isinstance(selected, (str, Path)) or not str(selected).strip():
        raise GovernanceScopeError("governance config path is empty")
    return Path(selected).expanduser().resolve()


def load_governance_scope(path: str | Path | None = None) -> GovernanceScope:
    """Freshly validate only the explicit trusted path or private default."""

    selected = _scope_path(path)
    try:
        payload = json.loads(
            Path(selected).read_text(encoding="utf-8"),
            object_pairs_hook=_object,
            parse_constant=_invalid_number,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        raise GovernanceScopeError("trusted governance config is missing or malformed") from exc
    if not isinstance(payload, dict) or set(payload) - {"schema_version", "accounts", "expectations"}:
        raise GovernanceScopeError("governance config schema is invalid")
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise GovernanceScopeError("governance config requires schema_version 1")
    accounts = payload.get("accounts")
    if not isinstance(accounts, dict) or set(accounts) != {"primary", "secondary"}:
        raise GovernanceScopeError("governance config requires exactly two named accounts")
    parsed = []
    for role in ("primary", "secondary"):
        row = accounts[role]
        if not isinstance(row, dict) or set(row) != {"tenant_session_id", "account_id", "display_name"}:
            raise GovernanceScopeError("governance account fields are invalid")
        if not all(_text(item) for item in row.values()):
            raise GovernanceScopeError("governance account fields must be nonempty strings")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", row["tenant_session_id"]) or not re.fullmatch(r"[0-9]+", row["account_id"]):
            raise GovernanceScopeError("governance account identity format is invalid")
        parsed.append(AccountScope(**row))
    if any(len({getattr(account, field).casefold() for account in parsed}) != 2 for field in (
        "tenant_session_id", "account_id", "display_name",
    )):
        raise GovernanceScopeError("governance accounts must have distinct identities and labels")
    expectations = payload.get("expectations", {})
    if not isinstance(expectations, dict):
        raise GovernanceScopeError("governance expectations must be an object")
    _validate_expectations(expectations)
    scope = GovernanceScope(*parsed, expectations)
    if "legacy_buyback" in expectations:
        audit_keys = expectations["legacy_buyback"]["stop_audits"]
        if {scope.render(key) for key in audit_keys} != {account.tenant_session_id for account in parsed} or len(audit_keys) != 2:
            raise GovernanceScopeError("historical stop audits require both trusted tenants")
    return scope


@lru_cache(maxsize=None)
def _scope_snapshot(path: Path) -> GovernanceScope:
    return load_governance_scope(path)


def _runtime_snapshot(path: str | Path | None = None) -> GovernanceScope:
    selected = _scope_path(path)
    if _pinned_scope_path is not None and selected != _pinned_scope_path:
        raise GovernanceScopeError("governance consumers require a new process to change scope")
    return _scope_snapshot(selected)


def pin_governance_scope() -> None:
    """Keep import-time constants and later lookups on one configuration generation."""

    global _pinned_scope_path
    selected = _scope_path()
    _runtime_snapshot(selected)
    _pinned_scope_path = selected


def get_governance_scope(path: str | Path | None = None) -> GovernanceScope:
    """Return a defensive copy of the process snapshot for this resolved path."""

    return copy.deepcopy(_runtime_snapshot(path))


def clear_governance_scope_cache() -> None:
    """Explicitly discard snapshots before a new operation or test."""

    if _pinned_scope_path is not None:
        raise GovernanceScopeError("governance consumers require a new process to refresh scope")
    _scope_snapshot.cache_clear()


def refresh_governance_scope(path: str | Path | None = None) -> GovernanceScope:
    """Discard prior snapshots, then validate; failures retain no old fallback."""

    clear_governance_scope_cache()
    return get_governance_scope(path)


def render_scope_text(text: str) -> str:
    """Substitute the six explicit scope tokens, including in rendered f-strings."""

    return _runtime_snapshot().render(text)


def governance_expectation(name: str) -> Any:
    """Return an independent configured contract, never a payload-derived default."""

    scope = _runtime_snapshot()
    if name not in scope.expectations:
        raise GovernanceScopeError(f"trusted governance expectation is missing: {name}")

    def render(value: Any) -> Any:
        if isinstance(value, str):
            return scope.render(value)
        if isinstance(value, list):
            return [render(item) for item in value]
        if isinstance(value, dict):
            result = {scope.render(key): render(item) for key, item in value.items()}
            if len(result) != len(value):
                raise GovernanceScopeError("rendered governance expectation keys collide")
            return result
        return copy.deepcopy(value)

    return render(scope.expectations[name])
