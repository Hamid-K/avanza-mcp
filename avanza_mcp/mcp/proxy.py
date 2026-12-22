"""MCP stdio proxy bridging MCP clients to the TUI's HTTP bridge."""

import json
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from avanza_mcp import config
from avanza_mcp.config import (
    APP_VERSION,
    MCP_LEGACY_PROTOCOL_VERSIONS,
    MCP_PROTOCOL_VERSION,
    MCP_STATELESS_PROTOCOL_VERSION,
    MCP_SUPPORTED_PROTOCOL_VERSIONS,
)
from avanza_mcp.mcp import server as mcp_server
from avanza_mcp.review_feedback import ReviewIssue, blocked_review, require_packet_inputs
from avanza_mcp.review_io import build_action_handoff, check_action_handoff, expand_handoff, pin_capture


MCP_PROTOCOL_META_KEY = "io.modelcontextprotocol/protocolVersion"
MCP_SERVER_INSTRUCTIONS = (
    "Avanza-MCP exposes the same account, market-data, paper-trading, and guarded "
    "broker tools to every MCP client. Begin with avanza_status(review_startup=true). "
    "Use avanza_portfolio_review(pin_capture=true) for private report input. "
    "For an order request, pin operational evidence, obtain slow's proposal and call avanza_validate_review_packet "
    "with action_review. Dispatch its advisor_task yourself; do not ask for governance files or turn on passive review. "
    "Use explicit tenant_session_id and account_id when "
    "account identity matters. Read-only and paper modes are the defaults; live "
    "broker mutation requires the server-side read/write gate, explicit live "
    "authorization for the active session, confirm=true, and post-mutation "
    "readback. Client trust or auto-approval never grants trading authority."
)


def load_mcp_session(path: Path | None = None) -> dict[str, Any]:
    path = path or config.MCP_SESSION_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"MCP session file not found: {path}. Enable MCP mode in the TUI first.") from exc
    if not isinstance(data, dict) or not data.get("url"):
        raise RuntimeError(f"Invalid MCP session file: {path}")
    token = str(data.get("token", "") or "").strip()
    if not token:
        storage = str(data.get("storage", "") or "").strip().lower()
        if storage == "keychain":
            token = mcp_server.mcp_keychain_get_token(path)
    if not token:
        raise RuntimeError(f"Invalid MCP session file: {path}")
    data = dict(data)
    data["token"] = token
    return data


def call_mcp_bridge(session: dict[str, Any], tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    url = str(session["url"]).rstrip("/") + "/call"
    body = json.dumps({"tool": tool, "arguments": arguments}).encode("utf-8")
    request = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {session['token']}",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(body or "{}")
        except json.JSONDecodeError:
            payload = {"error": body or f"HTTP {exc.code}"}
        payload.setdefault("ok", False)
        payload.setdefault("error", f"HTTP {exc.code}")
    except URLError as exc:
        raise RuntimeError(f"Could not reach TUI MCP bridge at {url}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("MCP bridge returned a non-object response.")
    return payload


def mcp_tool_response(
    payload: dict[str, Any],
    *,
    protocol_version: str | None = None,
) -> dict[str, Any]:
    # Mounted OMP commands shorten long individual lines before the model sees
    # them. Keep pins and the next task intact; do not expand full inventories.
    data = payload.get("result")
    bindings = isinstance(data, dict) and ("capture_ref" in data or data.get("review_purpose") == "action")
    result: dict[str, Any] = {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, separators=(",\n" if bindings else ",", ":"), ensure_ascii=False, default=str),
            }
        ],
        "isError": not bool(payload.get("ok", True)),
    }
    if protocol_version in MCP_SUPPORTED_PROTOCOL_VERSIONS[:-1]:
        result["structuredContent"] = payload
    if protocol_version == MCP_STATELESS_PROTOCOL_VERSION:
        result["resultType"] = "complete"
    return result


MCP_STDIO_NEWLINE = "newline"
MCP_STDIO_CONTENT_LENGTH = "content-length"


def read_mcp_message_frame(
    stream: Any,
) -> tuple[dict[str, Any] | None, str]:
    """Read standard newline-delimited MCP, with legacy framing fallback."""

    first_line = stream.readline()
    while first_line in (b"\r\n", b"\n"):
        first_line = stream.readline()
    if first_line == b"":
        return None, MCP_STDIO_NEWLINE

    stripped = first_line.strip()
    if stripped.startswith((b"{", b"[")):
        payload = json.loads(stripped.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected an MCP JSON-RPC object.")
        return payload, MCP_STDIO_NEWLINE

    headers: dict[str, str] = {}
    line = first_line
    while True:
        if line in (b"\r\n", b"\n"):
            break
        key, separator, value = line.decode("utf-8").partition(":")
        if not separator:
            raise ValueError("Invalid MCP stdio frame.")
        headers[key.lower()] = value.strip()
        line = stream.readline()
        if line == b"":
            return None, MCP_STDIO_CONTENT_LENGTH

    length = int(headers.get("content-length", "0"))
    if length <= 0:
        raise ValueError("Invalid MCP Content-Length frame.")
    payload = json.loads(stream.read(length).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Expected an MCP JSON-RPC object.")
    return payload, MCP_STDIO_CONTENT_LENGTH


def read_mcp_message(stream: Any) -> dict[str, Any] | None:
    payload, _framing = read_mcp_message_frame(stream)
    return payload


def write_mcp_message(
    stream: Any,
    payload: dict[str, Any],
    *,
    framing: str = MCP_STDIO_NEWLINE,
) -> None:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == MCP_STDIO_CONTENT_LENGTH:
        stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    elif framing == MCP_STDIO_NEWLINE:
        stream.write(body + b"\n")
    else:
        raise ValueError(f"Unsupported MCP stdio framing: {framing}")
    stream.flush()


def mcp_success(message_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def mcp_error(
    message_id: Any,
    code: int,
    message: str,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": message_id, "error": error}


def mcp_server_capabilities() -> dict[str, Any]:
    return {"tools": {}}


def negotiate_initialize_protocol(params: dict[str, Any]) -> str:
    requested = str(params.get("protocolVersion", "") or "").strip()
    if requested in MCP_LEGACY_PROTOCOL_VERSIONS:
        return requested
    return MCP_PROTOCOL_VERSION


def mcp_request_protocol_version(
    params: dict[str, Any],
    active_protocol_version: str | None,
) -> str | None:
    meta = params.get("_meta")
    if isinstance(meta, dict):
        requested = str(meta.get(MCP_PROTOCOL_META_KEY, "") or "").strip()
        if requested:
            return requested
    return active_protocol_version


def mcp_discovery_result(*, review_only: bool = False) -> dict[str, Any]:
    return {
        "resultType": "complete",
        "supportedVersions": list(MCP_SUPPORTED_PROTOCOL_VERSIONS),
        "capabilities": mcp_server_capabilities(),
        "serverInfo": {"name": "avanza_review" if review_only else "avanza_cli", "version": APP_VERSION},
        "instructions": (
            "avanza_review is read-only. Begin with avanza_status(review_startup=true) and inspect sessions. "
            "Verify tenant_session_id and account_id. Use avanza_portfolio_review(view=summary), "
            "avanza_review_evidence for exceptions, avanza_review_registry for metadata schemas/checks and "
            "avanza_validate_review_packet with a pinned handoff. No source browsing or trade authority."
            if review_only else MCP_SERVER_INSTRUCTIONS
        ),
    }


def mcp_tools_list_result(protocol_version: str | None, tools: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {"tools": tools}
    if protocol_version == MCP_STATELESS_PROTOCOL_VERSION:
        result.update(
            {
                "resultType": "complete",
                "ttlMs": 300_000,
                "cacheScope": "public",
            }
        )
    return result


def _check_review_call(schemas: dict[str, dict[str, Any]], name: str, arguments: dict[str, Any]) -> None:
    schema = schemas.get(name)
    if schema is None:
        raise PermissionError("Tool not available in the read-only review profile.")
    if arguments.keys() - schema["properties"].keys():
        raise ValueError("Unsupported argument for the read-only review profile.")
    required = set(schema.get("required", ()))
    if "account_id" in arguments or arguments.get("include_private_markers"):
        required.update(("tenant_session_id", "account_id"))
    missing = required - arguments.keys()
    if missing:
        raise ValueError("Missing review scope or arguments: " + ", ".join(sorted(missing)))
    for field in ("tenant_session_id", "account_id"):
        if field in arguments:
            value = arguments[field]
            if not isinstance(value, str) or not value or value != value.strip() or "*" in value:
                raise ValueError(f"Review requires an exact {field}.")


def _scope_review_status(status: dict[str, Any], schemas: dict[str, dict[str, Any]]) -> None:
    # Preserve the actual bridge mode and live grants, not its broader tool permissions.
    status["review_only"] = True
    status["available_tools"] = [name for name in status.get("available_tools", []) if name in schemas]
    for key in ("can_place_live_orders", "can_cancel_live_orders", "can_place_paper_orders"):
        status[key] = False


def _action_result(payload: dict, local: dict, validation: dict, request: dict, *, coordinator: bool) -> None:
    """Expose the next task only after the local and native checks agree on this exact packet."""
    result = payload.get("result")
    if not isinstance(result, dict) or result.get("status") == "BLOCKED":
        return
    if not result.get("native_rechecked_at") or any(result.get(key) != local[key] for key in (
        "review_purpose", "packet_digest", "status", "review_accepted", "ready_for_review", "blockers",
        "consultation_only", "trade_authority", "broker_mutation",
    )):
        raise ReviewIssue("ACTION_CHECK_MISMATCH", "handoff", "Refresh native evidence and repeat the scoped review.")
    result["local_rechecked"] = True
    if not coordinator or "verdict" in request or not result["ready_for_review"] or payload.get("verification_ok") is False:
        return
    ref = validation["handoff"]
    capture_sha = request["packet"]["action_review"]["capture_sha256"]
    result["validation_arguments"] = validation
    result["advisor_task"] = {
        "agent": "advisor",
        "task": (f"Review the requested broker actions in {ref['file']} (SHA-256 {ref['sha256']}). "
                 f"Full account evidence: output/review-captures/{capture_sha}.json. "
                 "Use the handoff's scope, booking start and operational mode. Independently refresh, "
                 "validate the assigned handoff through avanza_review and check every term and blocker. "
                 "Return a bound verdict, never execution or authority."),
        "solutionSpace": "Independent check of the exact proposal; no recalculation by the coordinator.",
    }
    result["next_step"] = "Dispatch advisor_task now via task. Recheck validation_arguments with the actual verdict. Never enable passive review."


def _forward_tool(session_file: Path | None, tool: str, arguments: dict, schemas: dict | None) -> dict:
    if schemas is not None:
        _check_review_call(schemas, tool, arguments)
        if tool == "avanza_instrument_open_orders":
            # Older bridges default to the full login envelope.
            arguments["include_raw"] = False
    save = False
    local = None
    if tool == "avanza_portfolio_review" and "pin_capture" in arguments:
        save = arguments.pop("pin_capture")
        if type(save) is not bool or (save and arguments.get("view", "full") != "full"):
            raise ReviewIssue("FULL_CAPTURE_REQUIRED", "pin_capture", "Pin a full capture only, never a summary or change list.")
    if tool == "avanza_validate_review_packet":
        if "action_review" in arguments:
            # Standard stdio only. Never send the local envelope or file paths to the bridge.
            arguments = build_action_handoff(arguments, Path("output/action-reviews"))
        if "handoff" in arguments:
            validation = arguments
            arguments = expand_handoff(validation)
            if "action_review" in arguments["packet"]:
                local = check_action_handoff(arguments)
        else:
            require_packet_inputs(arguments)
            if "action_review" in arguments["packet"]:
                raise ReviewIssue("ACTION_HANDOFF_REQUIRED", "handoff", "Use the generated action handoff, not inline fields.")
    payload = call_mcp_bridge(load_mcp_session(session_file), tool, arguments)
    if payload.get("ok"):
        result = payload.get("result")
        if save and payload.get("verification_ok") is not False:
            payload["result"] = pin_capture(result, arguments)
        if local is not None:
            _action_result(payload, local, validation, arguments, coordinator=schemas is None)
        if schemas is not None:
            if tool in {"avanza_status", "avanza_capabilities"}:
                _scope_review_status(result, schemas)
            elif tool == "avanza_live_snapshot" and "capabilities" in result:
                _scope_review_status(result["capabilities"], schemas)
    return payload


def run_mcp_stdio_proxy(session_file: Path | None = None, *, review_only: bool = False) -> None:
    discovery = mcp_discovery_result(review_only=review_only)
    tools = mcp_server.mcp_tools_catalog(review_only=review_only)
    schemas = {tool["name"]: tool["inputSchema"] for tool in tools} if review_only else None
    input_stream = sys.stdin.buffer
    output_stream = sys.stdout.buffer
    active_protocol_version: str | None = None

    while True:
        message, framing = read_mcp_message_frame(input_stream)
        if message is None:
            return
        method = message.get("method")
        message_id = message.get("id")
        tool_name = ""
        params = message.get("params") or {}
        if message_id is None and str(method).startswith("notifications/"):
            continue

        try:
            if method == "initialize":
                active_protocol_version = negotiate_initialize_protocol(params)
                write_mcp_message(
                    output_stream,
                    mcp_success(
                        message_id,
                        {
                            "protocolVersion": active_protocol_version,
                            "capabilities": discovery["capabilities"],
                            "serverInfo": discovery["serverInfo"],
                            "instructions": discovery["instructions"],
                        },
                    ),
                    framing=framing,
                )
            elif method == "server/discover":
                write_mcp_message(
                    output_stream,
                    mcp_success(message_id, discovery),
                    framing=framing,
                )
            elif method == "notifications/initialized":
                continue
            elif method == "ping":
                write_mcp_message(
                    output_stream,
                    mcp_success(message_id, {}),
                    framing=framing,
                )
            elif method == "tools/list":
                protocol_version = mcp_request_protocol_version(params, active_protocol_version)
                if protocol_version not in {None, *MCP_SUPPORTED_PROTOCOL_VERSIONS}:
                    write_mcp_message(
                        output_stream,
                        mcp_error(
                            message_id,
                            -32022,
                            f"Unsupported MCP protocol version: {protocol_version}",
                            data={"supportedVersions": list(MCP_SUPPORTED_PROTOCOL_VERSIONS)},
                        ),
                        framing=framing,
                    )
                    continue
                write_mcp_message(
                    output_stream,
                    mcp_success(
                        message_id,
                        mcp_tools_list_result(protocol_version, tools),
                    ),
                    framing=framing,
                )
            elif method == "tools/call":
                protocol_version = mcp_request_protocol_version(params, active_protocol_version)
                if protocol_version not in {None, *MCP_SUPPORTED_PROTOCOL_VERSIONS}:
                    write_mcp_message(
                        output_stream,
                        mcp_error(
                            message_id,
                            -32022,
                            f"Unsupported MCP protocol version: {protocol_version}",
                            data={"supportedVersions": list(MCP_SUPPORTED_PROTOCOL_VERSIONS)},
                        ),
                        framing=framing,
                    )
                    continue
                tool_name = str(params.get("name", ""))
                arguments = params.get("arguments", {})
                if not isinstance(arguments, dict):
                    raise ValueError("arguments must be an object.")
                payload = _forward_tool(session_file, tool_name, arguments, schemas)
                write_mcp_message(
                    output_stream,
                    mcp_success(
                        message_id,
                        mcp_tool_response(payload, protocol_version=protocol_version),
                    ),
                    framing=framing,
                )
            else:
                write_mcp_message(
                    output_stream,
                    mcp_error(message_id, -32601, f"Unknown method: {method}"),
                    framing=framing,
                )
        except Exception as exc:
            error = mcp_error(message_id, -32000, str(exc))
            if tool_name in {"avanza_validate_review_packet", "avanza_review_registry", "avanza_portfolio_review"}:
                failure = blocked_review(exc)
                issue = failure["issues"][0]
                error["error"].update(
                    message=f"Review blocked: {issue['code']} ({issue['field']}). {issue['next_step']}", data=failure,
                )
            write_mcp_message(output_stream, error, framing=framing)
