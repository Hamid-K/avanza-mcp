import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from avanza_mcp.config import (
    MCP_LEGACY_PROTOCOL_VERSIONS,
    MCP_PROTOCOL_VERSION,
    MCP_STATELESS_PROTOCOL_VERSION,
    MCP_SUPPORTED_PROTOCOL_VERSIONS,
)
from avanza_mcp.mcp import proxy
from avanza_mcp.mcp.server import mcp_tools_catalog
from avanza_mcp.mcp.proxy import (
    MCP_PROTOCOL_META_KEY,
    MCP_STDIO_CONTENT_LENGTH,
    MCP_STDIO_NEWLINE,
    MCP_SERVER_INSTRUCTIONS,
    read_mcp_message_frame,
    write_mcp_message,
)


ROOT = Path(__file__).resolve().parents[1]


def run_proxy(messages: list[dict], tmp_path: Path, framing: str, *options: str) -> list[dict]:
    request_stream = io.BytesIO()
    for message in messages:
        write_mcp_message(request_stream, message, framing=framing)

    process = subprocess.Popen(
        [
            sys.executable,
            "avanza_cli.py",
            "mcp",
            *options,
            "--session-file",
            str(tmp_path / "missing-session.json"),
        ],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    output, error = process.communicate(request_stream.getvalue(), timeout=10)
    assert process.returncode == 0, error.decode()

    responses: list[dict] = []
    response_stream = io.BytesIO(output)
    while True:
        payload, response_framing = read_mcp_message_frame(response_stream)
        if payload is None:
            break
        assert response_framing == framing
        responses.append(payload)
    return responses


@pytest.mark.parametrize("framing", [MCP_STDIO_NEWLINE, MCP_STDIO_CONTENT_LENGTH])
@pytest.mark.parametrize("protocol_version", MCP_LEGACY_PROTOCOL_VERSIONS)
def test_stdio_proxy_negotiates_handshake_protocol_versions(
    tmp_path: Path,
    framing: str,
    protocol_version: str,
) -> None:
    responses = run_proxy(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": protocol_version,
                    "capabilities": {},
                    "clientInfo": {"name": "compatibility-test", "version": "1"},
                },
            },
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        ],
        tmp_path,
        framing,
    )

    assert responses[0]["result"]["protocolVersion"] == protocol_version
    assert responses[0]["result"]["instructions"] == MCP_SERVER_INSTRUCTIONS
    assert any(tool["name"] == "avanza_status" for tool in responses[1]["result"]["tools"])


def test_stdio_proxy_falls_back_to_latest_handshake_protocol(tmp_path: Path) -> None:
    responses = run_proxy(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2099-01-01",
                    "capabilities": {},
                    "clientInfo": {"name": "future-client", "version": "1"},
                },
            }
        ],
        tmp_path,
        MCP_STDIO_NEWLINE,
    )

    assert responses[0]["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION


def test_stdio_proxy_supports_stateless_discovery_and_tools_list(tmp_path: Path) -> None:
    meta = {
        MCP_PROTOCOL_META_KEY: MCP_STATELESS_PROTOCOL_VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "stateless-test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    responses = run_proxy(
        [
            {
                "jsonrpc": "2.0",
                "id": "discover",
                "method": "server/discover",
                "params": {"_meta": meta},
            },
            {
                "jsonrpc": "2.0",
                "id": "tools",
                "method": "tools/list",
                "params": {"_meta": meta},
            },
        ],
        tmp_path,
        MCP_STDIO_NEWLINE,
    )

    discovery = responses[0]["result"]
    assert discovery["resultType"] == "complete"
    assert discovery["supportedVersions"] == list(MCP_SUPPORTED_PROTOCOL_VERSIONS)
    assert discovery["instructions"] == MCP_SERVER_INSTRUCTIONS

    tools = responses[1]["result"]
    assert tools["resultType"] == "complete"
    assert tools["ttlMs"] > 0
    assert any(tool["name"] == "avanza_status" for tool in tools["tools"])


def test_stdio_proxy_rejects_unknown_per_request_protocol(tmp_path: Path) -> None:
    responses = run_proxy(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": {MCP_PROTOCOL_META_KEY: "2099-01-01"}},
            }
        ],
        tmp_path,
        MCP_STDIO_NEWLINE,
    )

    assert responses[0]["error"]["code"] == -32022
    assert responses[0]["error"]["data"]["supportedVersions"] == list(
        MCP_SUPPORTED_PROTOCOL_VERSIONS
    )


@pytest.mark.parametrize("framing", [MCP_STDIO_NEWLINE, MCP_STDIO_CONTENT_LENGTH])
def test_review_profile_denies_direct_calls_before_loading_credentials(tmp_path, framing):
    def call(name, **args):
        return {"jsonrpc": "2.0", "id": name, "method": "tools/call",
                "params": {"name": name, "arguments": args}}

    blocked = [
        call("avanza_order_set", confirm=False), call("avanza_live_session_authorize", acknowledge=True),
        call("avanza_paper_order_set"), call("avanza_select_account"),
        call("avanza_position_strategy_reconcile_campaign", confirm=False), call("unknown"),
        call("avanza_open_orders_raw"), call("avanza_instrument_open_orders", tenant_session_id="t",
                                               account_id="a", orderbook_id="1", include_raw=True),
        call("avanza_review_evidence", account_id="a"),
        call("avanza_transactions", account_id="a", session_id="t"),
        call("avanza_live_snapshot", tenant_session_id="t", account_id=" "),
        call("avanza_instrument_chart_bundle", orderbook_id="1", include_private_markers=True),
    ]
    requests = [
        *blocked,
        {"id": 41, "method": "server/discover"},
        {"id": 42, "method": "initialize", "params": {"protocolVersion": MCP_PROTOCOL_VERSION}},
        {"id": 43, "method": "tools/list"},
        call("avanza_stoploss_delete", confirm=True),
    ]
    responses = run_proxy(requests, tmp_path, framing, "--review-only")
    for result in responses[:len(blocked)] + responses[-1:]:
        assert "error" in result
        assert "review" in result["error"]["message"].lower()
        assert "session file" not in result["error"]["message"]
    for result in responses[-4:-2]:
        assert result["result"]["serverInfo"]["name"] == "avanza_review"
        assert "read-only" in result["result"]["instructions"]
    tools = {row["name"]: row for row in responses[-2]["result"]["tools"]}
    assert {"avanza_review_evidence", "avanza_status", "avanza_sessions"} <= tools.keys()
    assert not {"avanza_order_set", "avanza_live_session_authorize", "avanza_open_orders_raw"} & tools.keys()
    assert {"tenant_session_id", "account_id"} <= set(tools["avanza_live_snapshot"]["inputSchema"]["required"])
    assert "include_raw" not in tools["avanza_instrument_open_orders"]["inputSchema"]["properties"]
    assert all(row["annotations"]["readOnlyHint"] for row in tools.values())


def test_review_profile_forwards_only_scoped_reads_and_keeps_real_safety_state(monkeypatch):
    source, output = io.BytesIO(), io.BytesIO()
    scope = {"tenant_session_id": "tenant", "account_id": "account"}
    calls = [
        ("avanza_status", {}),
        ("avanza_review_evidence", {**scope, "orderbook_id": "12"}),
        ("avanza_instrument_open_orders", {**scope, "orderbook_id": "12"}),
        ("avanza_live_snapshot", scope),
    ]
    for name, args in calls:
        write_mcp_message(source, {"id": name, "method": "tools/call",
                                  "params": {"name": name, "arguments": args}})
    source.seek(0)
    forwarded = []
    def bridge(_session, name, args):
        forwarded.append((name, args))
        state = {"read_write": True, "live_trading_allowed_for_account": True,
                 "can_place_live_orders": True, "can_place_paper_orders": True,
                 "available_tools": ["avanza_review_evidence", "avanza_order_set"]}
        result = {
            "avanza_status": state,
            "avanza_live_snapshot": {"capabilities": state},
            "avanza_review_evidence": {"stock": "Öresund", "trade_authority": False},
            "avanza_instrument_open_orders": {"orders": []},
        }[name]
        return {"ok": True, "result": result}

    monkeypatch.setattr(proxy, "sys", SimpleNamespace(
        stdin=SimpleNamespace(buffer=source), stdout=SimpleNamespace(buffer=output)))
    monkeypatch.setattr(proxy, "load_mcp_session", lambda _: {})
    monkeypatch.setattr(proxy, "call_mcp_bridge", bridge)
    proxy.run_mcp_stdio_proxy(review_only=True)
    output.seek(0)
    results = [json.loads(read_mcp_message_frame(output)[0]["result"]["content"][0]["text"])["result"] for _ in calls]
    assert forwarded[:2] == calls[:2]
    assert forwarded[2][1] == {**calls[2][1], "include_raw": False}
    assert results[1] == {"stock": "Öresund", "trade_authority": False}
    for status in (results[0], results[3]["capabilities"]):
        assert status["review_only"] and status["read_write"] and status["live_trading_allowed_for_account"]
        assert not status["can_place_live_orders"] and not status["can_place_paper_orders"]
        assert status["available_tools"] == ["avanza_review_evidence"]
    full = {row["name"]: row for row in mcp_tools_catalog()}
    assert "avanza_order_set" in full
    assert "include_raw" in full["avanza_instrument_open_orders"]["inputSchema"]["properties"]


@pytest.mark.parametrize("version", [None, *MCP_SUPPORTED_PROTOCOL_VERSIONS])
def test_compact_text_preserves_unicode_errors_and_negotiated_structure(version):
    payload = {"ok": False, "error": "fel: å, ä, ö\n", "rows": [{"value": None, "volume": 2}]}
    result = proxy.mcp_tool_response(payload, protocol_version=version)
    text = result["content"][0]["text"]
    assert json.loads(text) == payload and result["isError"]
    assert len(text.encode()) < len(json.dumps(payload, ensure_ascii=False).encode())
    if version in MCP_SUPPORTED_PROTOCOL_VERSIONS[:-1]:
        assert result["structuredContent"] == payload
    else:
        assert "structuredContent" not in result


def test_provider_entrypoints_share_one_canonical_file() -> None:
    canonical = ROOT / "INSTRUCTIONS" / "PROVIDER_ENTRYPOINT.md"
    assert canonical.is_file()

    for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        entrypoint = ROOT / name
        assert entrypoint.is_symlink()
        assert os.readlink(entrypoint) == "INSTRUCTIONS/PROVIDER_ENTRYPOINT.md"
        assert entrypoint.resolve() == canonical.resolve()

    content = canonical.read_text(encoding="utf-8")
    assert "INSTRUCTIONS/SESSION_HANDOFF.md" in content
    assert "INSTRUCTIONS/INSTRUCTIONS.md" in content
    assert "avanza_status" in content
    assert "Client trust or auto-approval does not grant trading" in content
