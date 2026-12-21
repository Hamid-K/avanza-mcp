"""Validate registry-only proposals, never confirmations or broker actions."""

from datetime import datetime, timezone
from functools import cache
import re
from sys import float_info

from avanza_mcp.review_contract import REGISTRY_TOOLS, digest, exact_scope, instant, require
from avanza_mcp.review_feedback import ReviewIssue

_REGISTER, _RECONCILE, _BASELINE = REGISTRY_TOOLS
_DISALLOWED = {"confirm", "prune_stale", "session_id", "expected_fingerprint"}
_SCOPE = {"tenant_session_id", "account_id"}
_NO_AUTHORITY = {"broker_mutation": False, "registry_mutation": False, "trade_authority": False,
                 "governance_review_eligible": False, "snapshot_atomic": False}
_HEX = re.compile(r"[0-9a-f]{64}")


class _Problem(ReviewIssue):
    def __init__(self, field, step, code="REGISTRY_INVALID_PROPOSAL"):
        super().__init__(code, field, step)
        self.action_id = None


@cache
def _schema(tool):
    from avanza_mcp.mcp.catalog import MCP_TOOLS, REVIEW_BOOK_LIMIT

    native = next(row["inputSchema"] for row in MCP_TOOLS if row["name"] == tool)
    # The native top-level conditionals only gate confirmation, pruning and
    # explicit scope. Proposals categorically forbid the former and require scope.
    fields = {k: v for k, v in native["properties"].items() if k not in _DISALLOWED}
    if "items" in fields:
        fields["items"] = {**fields["items"], "minItems": 1, "maxItems": REVIEW_BOOK_LIMIT}
    if tool == _REGISTER:
        from avanza_mcp.position_strategy_registry import _LIVE_STATE_FIELDS

        # Native transition fingerprints are closed by the registry at runtime,
        # whereas the catalog describes them only as objects.
        item = fields["items"]["items"]
        props = item["properties"]
        fingerprint = {"type": "object", "required": _LIVE_STATE_FIELDS, "additionalProperties": False,
                       "properties": {k: props.get(k, {"type": "string"}) for k in _LIVE_STATE_FIELDS}}
        transition = props["campaign_transition"]
        transition = {**transition, "properties": {**transition["properties"], "pre_fingerprint": fingerprint,
                                                  "post_fingerprint": fingerprint}}
        fields["items"]["items"] = {**item, "properties": {**props, "campaign_transition": transition}}
    return {"type": "object", "properties": fields, "required": sorted(_SCOPE.union(native["required"])),
            "additionalProperties": False}


def _matches(value, spec):
    try:
        _check(value, spec, "")
    except _Problem:
        return False
    return True


def _check(value, spec, path):
    """Interpret the closed subset of catalog constraints used by these tools."""
    kinds = spec.get("type")
    if kinds:
        kind = {str: "string", int: "integer", float: "number", bool: "boolean",
                list: "array", dict: "object", type(None): "null"}.get(type(value))
        choices = [kinds] if isinstance(kinds, str) else kinds
        if kind not in choices and not (kind == "integer" and "number" in choices):
            raise _Problem(path, "Supply " + " or ".join(choices) + ".")
    if "const" in spec and (type(value) is not type(spec["const"]) or value != spec["const"]):
        raise _Problem(path, f"This combination requires {spec['const']!r}.")
    if "enum" in spec and value not in spec["enum"]:
        raise _Problem(path, f"Use one of {spec['enum']}.")
    if isinstance(value, dict):
        props = spec.get("properties", {})
        for name in spec.get("required", ()):
            if name not in value:
                raise _Problem(f"{path}.{name}", "Supply this required field.")
        for key, child in value.items():
            if key in props:
                _check(child, props[key], f"{path}.{key}")
            elif spec.get("additionalProperties") is False:
                name = key if isinstance(key, str) and re.fullmatch(r"\w{1,64}", key) else "<unknown>"
                raise _Problem(f"{path}.{name}", "Remove the unsupported field; use describe for permitted fields.")
    elif isinstance(value, list):
        if len(value) < spec.get("minItems", 0) or ("maxItems" in spec and len(value) > spec["maxItems"]):
            raise _Problem(path, "Supply an array within the described size limits.")
        seen = set()
        for index, child in enumerate(value):
            _check(child, spec["items"], f"{path}[{index}]")
            if spec.get("uniqueItems"):
                key = child.strip() if isinstance(child, str) else digest(child)
                if key in seen:
                    raise _Problem(path, "Remove duplicate entries.")
                seen.add(key)
    elif isinstance(value, str):
        if len(value.strip()) < spec.get("minLength", 0) or (kinds == "string" and not value.strip()):
            raise _Problem(path, "Supply nonblank text.")
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            raise _Problem(path, "Supply the exact lowercase SHA-256 fingerprint.")
        if spec.get("format") == "date-time":
            try:
                instant(value, path)
            except ValueError as exc:
                raise _Problem(path, "Supply a timezone-aware ISO timestamp.") from exc
    elif type(value) in (float, int):
        if not spec.get("minimum", -float_info.max) <= value <= spec.get("maximum", float_info.max):
            raise _Problem(path, "Supply a finite number within the described bounds.")
        if "exclusiveMinimum" in spec and value <= spec["exclusiveMinimum"]:
            raise _Problem(path, f"Supply a number greater than {spec['exclusiveMinimum']}.")
    for rule in spec.get("allOf", ()):
        if _matches(value, rule["if"]):
            _check(value, rule["then"], path)
    if "anyOf" in spec and not any(_matches(value, option) for option in spec["anyOf"]):
        raise _Problem(path + ".protection_classification", "Active SELLs require a calibrated ladder or REPAIR_REQUIRED with pending_protection.")
    if "not" in spec and _matches(value, spec["not"]):
        raise _Problem(path, "Remove incompatible fields; pending_protection excludes calibrated targets, core and audit_exception.")
    if "oneOf" in spec and sum(_matches(value, option) for option in spec["oneOf"]) != 1:
        raise _Problem(path, "Supply either source_transaction_id and source_transaction_at or source_transactions, never both.")


def _check_transition(row, path, account, book):
    from avanza_mcp.position_strategy_registry import _exact_fingerprint, position_strategy_live_fingerprint

    transition = row["campaign_transition"]
    for field in ("pre_fingerprint", "post_fingerprint"):
        fp = transition[field]
        if (fp["account_id"], fp["orderbook_id"]) != (account, book):
            raise _Problem(f"{path}.{field}", "Use the exact action account and orderbook.", "REGISTRY_SCOPE_MISMATCH")
        try:
            _exact_fingerprint(fp)
        except ValueError as exc:
            raise _Problem(f"{path}.{field}", "Supply an exact, consistent live exposure fingerprint.") from exc
    if transition["post_fingerprint"] != position_strategy_live_fingerprint({**row, "account_id": account, "orderbook_id": book}):
        raise _Problem(path + ".post_fingerprint", "Match the proposed position's exact live fields.")


def validate_registry_actions(actions, *, scope: tuple[str, str], books: set[str] | None = None) -> list[str]:
    """Offline structural validation only. Native state is checked by review_registry."""
    from avanza_mcp.mcp.catalog import REVIEW_BOOK_LIMIT
    from avanza_mcp.native_identity import native_id

    if not isinstance(actions, list) or not 1 <= len(actions) <= REVIEW_BOOK_LIMIT:
        raise _Problem("registry_actions", f"Supply 1–{REVIEW_BOOK_LIMIT} registry actions.")
    ids, targets = set(), set()
    for index, action in enumerate(actions):
        path = f"registry_actions[{index}]"
        if not isinstance(action, dict) or action.keys() != {"id", "tool", "arguments"}:
            raise _Problem(path, "Supply exactly id, tool and arguments.")
        ident, tool, args = action["id"], action["tool"], action["arguments"]
        if not isinstance(ident, str) or not re.fullmatch(r"[^\s*]{1,128}", ident):
            raise _Problem(path + ".id", "Supply an exact ID of at most 128 characters without whitespace or wildcards.")
        try:
            if ident in ids:
                raise _Problem(path + ".id", "Use a unique action ID.", "REGISTRY_DUPLICATE_ID")
            ids.add(ident)
            if not isinstance(tool, str) or tool not in REGISTRY_TOOLS:
                raise _Problem(path + ".tool", "Select one supported registry tool, not a broker action.", "REGISTRY_UNSUPPORTED_TOOL")
            path += ".arguments"
            _check(args, _schema(tool), path)
            if (args["tenant_session_id"], args["account_id"]) != scope or any(
                v != v.strip() or "*" in v for v in (args["tenant_session_id"], args["account_id"])
            ):
                raise _Problem(path, "Match the exact tenant_session_id and account_id.", "REGISTRY_SCOPE_MISMATCH")
            key = "order_book_id" if tool == _REGISTER else "orderbook_id"
            for i, row in enumerate(args["items"] if "items" in args else [args]):
                target = f"{path}.items[{i}]" if "items" in args else path
                try:
                    book = native_id(key, row[key])
                except ValueError as exc:
                    raise _Problem(target + "." + key, "Supply an exact orderbook ID.") from exc
                if re.search(r"[\s*]", book) or (books is not None and book not in books):
                    raise _Problem(target + "." + key, "Use only exact reviewed orderbooks.", "REGISTRY_SCOPE_MISMATCH")
                if book in targets:
                    raise _Problem(target + "." + key, "Propose only one change per orderbook.", "REGISTRY_DUPLICATE_BOOK")
                targets.add(book)
                if len(targets) > REVIEW_BOOK_LIMIT:
                    raise _Problem(path, f"Limit the entire request to {REVIEW_BOOK_LIMIT} orderbooks.")
                if "campaign_transition" in row:
                    _check_transition(row, target + ".campaign_transition", scope[1], book)
        except _Problem as exc:
            exc.action_id = ident
            raise
    return sorted(targets)


def _describe(tool):
    from avanza_mcp.mcp.catalog import REVIEW_BOOK_LIMIT

    nested = {}

    def fields(spec, prefix):
        required = sorted(spec["required"])
        result = {"required": required, "optional": sorted(spec["properties"].keys() - set(required))}
        constraints = {}
        for key, child in spec["properties"].items():
            label = prefix + key
            if child.get("type") == "array":
                label += "[]"
            leaf = child.get("items", child)
            if "properties" in leaf:
                nested[label] = fields(leaf, label + ".")
            if "enum" in leaf or "const" in leaf:
                constraints[key] = list(leaf["enum"]) if "enum" in leaf else leaf["const"]
            elif "pattern" in leaf:
                constraints[key] = leaf["pattern"]
            elif leaf.get("format"):
                constraints[key] = "timezone-aware ISO timestamp"
            elif "minimum" in leaf or "exclusiveMinimum" in leaf:
                constraints[key] = leaf["type"] + (" > 0" if "exclusiveMinimum" in leaf else " >= 0")
            elif "properties" not in leaf:
                constraints[key] = leaf["type"][:]
            if child.get("type") == "array":
                constraints[key] = {"items": constraints.get(key, "object"), **{
                    k: child[k] for k in ("minItems", "maxItems", "uniqueItems") if k in child}}
        if constraints:
            result["constraints"] = constraints
        return result

    guidance = {
        _REGISTER: "Use order_book_id and exact live fields. Active SELLs need a calibrated ladder (target and retained core) or REPAIR_REQUIRED with pending_protection (no calibrated fields or audit exception). Material no-stop exceptions and NON_STOP_ELIGIBLE require matching evidence. For campaign_transition use a single transaction ID/date or source_transactions, never both; provide exact pre/post fingerprints.",
        _BASELINE: "Use orderbook_id and an existing exact reviewed plan. A baseline is immutable. For original pending replay use pending_review_fingerprint from the position audit.",
        _RECONCILE: "Use orderbook_id for an existing frozen campaign. Supply all new booked BUY and SELL execution IDs, or [] for exposure-only drift. Reconciliation remains REPAIR_REQUIRED.",
    }
    return {"tool": tool, **fields(_schema(tool), ""), "nested": nested, "disallowed": sorted(_DISALLOWED),
            "max_orderbooks": REVIEW_BOOK_LIMIT, "guidance": guidance[tool]}


_FINGERPRINTS = {
    _REGISTER: {"native_fingerprint": "native_fingerprint"},
    _BASELINE: {"native_fingerprint": "native_fingerprint", "preview_fingerprint": "fingerprint"},
    _RECONCILE: {"preview_fingerprint": "fingerprint"},
}


def _preview(kernel, action):
    tool = action["tool"]
    if tool not in _FINGERPRINTS:
        raise _Problem("tool", "Select a supported registry tool.")
    result = kernel._execute_mcp_tool_inner(tool, {**action["arguments"], "confirm": False}, _registry_review=True)
    if tool == _BASELINE and result.get("rejections"):
        row = result["rejections"][0]
        path = f"arguments.items[{row['index']}]"
        if row.get("reason") == "Campaign already set; baseline is immutable.":
            raise _Problem(path + ".orderbook_id", "An immutable campaign already exists; review its current history instead.", "REGISTRY_BASELINE_EXISTS")
        raise _Problem(path, "Check the reviewed position, exact live exposure, approval and pending anchor against the position audit.", "REGISTRY_BASELINE_REJECTED")
    tokens = {field: result.get(source) for field, source in _FINGERPRINTS[tool].items()}
    if (result.get("dry_run") is not True or result.get("broker_mutation") is not False
            or result.get("registry_write_committed", False) is not False or result.get("trade_authority", False) is not False
            or result.get("ok", True) is not True
            or any(not isinstance(token, str) or not _HEX.fullmatch(token) for token in tokens.values())):
        raise _Problem("arguments", "Refresh the exact native preview before review.", "REGISTRY_INCOMPLETE_PREVIEW")
    return {"id": action["id"], "tool": tool, **tokens}


def _native_problem(tool, error):
    # The native error may contain identities, observed values or a broker payload.
    # Project only known field names and fixed remediation text.
    if tool == _REGISTER:
        match = re.match(r"items\[(\d+)\]", str(error))
        field = match[0] if match else "items"
        props = _schema(tool)["properties"]["items"]["items"]["properties"]
        name = next((token for token in re.findall(r"\w+", str(error)) if token in props), None)
        if name:
            field += "." + name
        step = "Compare the plan with fresh position and stop audits, including exact live fields and required protection evidence."
    elif tool == _RECONCILE:
        field, step = "execution_ids", "Check the frozen campaign, complete booked execution IDs and current BUY/SELL stop evidence."
    else:
        field, step = "items", "Review the exact holdings, orders, approved baseline and pending anchor."
    return _Problem("arguments." + field, step, "REGISTRY_NATIVE_REJECTED")


def review_registry(kernel, request) -> dict:
    """Run only the three known metadata dry runs inside an authenticated tenant scope."""
    from avanza_mcp.utils import is_unauthorized_http_error

    base = {**_NO_AUTHORITY, "blockers": [], "findings": []}
    try:
        if not isinstance(request, dict) or request.keys() not in (_SCOPE | {"describe"}, _SCOPE | {"registry_actions"}):
            raise _Problem("request", "Supply exact tenant_session_id and account_id with either describe or registry_actions.")
        try:
            scope = exact_scope(request)
            kernel.require_exact_position_scope(request)
        except ValueError as exc:
            if is_unauthorized_http_error(exc):
                raise
            raise _Problem("request", "Identify an authenticated exact tenant and account.", "REGISTRY_SCOPE_MISMATCH") from exc
        base.update(tenant_session_id=scope[0], account_id=scope[1])
        if "describe" in request:
            tool = request["describe"]
            if not isinstance(tool, str) or tool not in REGISTRY_TOOLS:
                raise _Problem("describe", "Use an exact supported registry tool name.", "REGISTRY_UNSUPPORTED_TOOL")
            return {**base, "status": "SCHEMA", "schema": _describe(tool)}
        actions = request["registry_actions"]
        validate_registry_actions(actions, scope=scope)
        findings = []
        for action in actions:
            try:
                findings.append(_preview(kernel, action))
            except _Problem as exc:
                exc.action_id = action["id"]
                raise
            except (ValueError, RuntimeError) as exc:
                if is_unauthorized_http_error(exc):
                    raise
                if isinstance(exc, RuntimeError):
                    if not kernel.position_strategy_registry.load_error:
                        raise
                    problem = _Problem("arguments", "Restore the local position registry before reviewing these proposals.",
                                       "REGISTRY_UNAVAILABLE")
                else:
                    problem = _native_problem(action["tool"], exc)
                problem.action_id = action["id"]
                raise problem from exc
        binding = {"actions_digest": digest(actions), "findings": findings}
        return {**base, **binding, "status": "VALIDATED", "checked_at": datetime.now(timezone.utc).isoformat(),
                "registry_fingerprint": digest(binding)}
    except _Problem as exc:
        return {**base, "status": "BLOCKED", "blockers": [exc.code],
                "findings": [{"id": exc.action_id, **exc.finding()}]}


def verify_registry_review(result, actions, *, scope: tuple[str, str]) -> str:
    """Verify report consistency, not authenticity or freshness. No live reads."""
    validate_registry_actions(actions, scope=scope)
    require(isinstance(result, dict) and result.get("status") == "VALIDATED" and result.get("blockers") == []
            and exact_scope(result) == scope and all(result.get(k) is False for k in _NO_AUTHORITY),
            "Expected a validated, read-only registry review for the exact scope.")
    instant(result.get("checked_at"), "registry review checked_at")
    findings = result.get("findings")
    require(isinstance(findings, list) and len(findings) == len(actions), "Registry finding coverage mismatch.")
    for action, row in zip(actions, findings, strict=True):
        keys = _FINGERPRINTS[action["tool"]]
        require(isinstance(row, dict) and row.keys() == {"id", "tool", *keys} and row["id"] == action["id"]
                and row["tool"] == action["tool"] and all(isinstance(row[k], str) and _HEX.fullmatch(row[k]) for k in keys),
                "Invalid registry finding or preview fingerprint.")
    binding = {"actions_digest": digest(actions), "findings": findings}
    fingerprint = digest(binding)
    require(result.get("actions_digest") == binding["actions_digest"] and result.get("registry_fingerprint") == fingerprint,
            "Registry review does not match the proposals and native findings.")
    return fingerprint
