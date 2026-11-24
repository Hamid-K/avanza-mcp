"""MCP management endpoints: bridge lifecycle, R/W, live-trading authorization.

Semantics mirror the TUI toggles exactly: the bridge is opt-in (never
auto-started), disabling R/W revokes live-trading authorization, and the
session file is rewritten on every mode change. Live authorization is scoped
to explicit accounts, and enabling it atomically leaves paper mode.
"""

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from avanza_mcp.web.serializers import mcp_status_web_payload

router = APIRouter()


def _kernel(request: Request):
    return request.app.state.runtime.kernel


async def _run(kernel, fn, *args, **kwargs):
    def work():
        with kernel.state_lock:
            return fn(*args, **kwargs)

    return await asyncio.to_thread(work)


@router.get("/api/mcp/status")
async def mcp_status(request: Request):
    return mcp_status_web_payload(_kernel(request))


@router.get("/api/mcp/log")
async def mcp_log(request: Request):
    kernel = _kernel(request)
    return {"entries": list(getattr(kernel, "web_mcp_log", []))}


@router.post("/api/mcp/bridge")
async def mcp_bridge(request: Request):
    kernel = _kernel(request)
    body = await request.json()
    enabled = bool(body.get("enabled", False))
    try:
        if enabled and kernel.mcp_server is None:
            await _run(kernel, kernel.start_mcp_bridge)
        elif not enabled and kernel.mcp_server is not None:
            await _run(kernel, kernel.stop_mcp_bridge)
    except RuntimeError as exc:
        return JSONResponse({"error": "bridge_failed", "detail": str(exc)}, status_code=409)
    kernel.update_mode_toggles()
    return mcp_status_web_payload(kernel)


@router.post("/api/mcp/read-write")
async def mcp_read_write(request: Request):
    kernel = _kernel(request)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or type(body.get("enabled")) is not bool:
        return JSONResponse({"error": "invalid_request", "detail": "Supply boolean enabled."}, status_code=400)
    enabled = body["enabled"]

    def work():
        if kernel.mcp_write_enabled != enabled:
            kernel.live_authorization_revision += 1
        kernel.mcp_write_enabled = enabled
        if not kernel.mcp_write_enabled:
            kernel.revoke_all_live_authorizations()
        kernel.update_mcp_session_file()
        mode = "read/write" if kernel.mcp_write_enabled else "read-only"
        kernel.write_mcp_log(f"MCP mode: {mode}.")
        kernel.update_mode_toggles()
        return mcp_status_web_payload(kernel)

    return await _run(kernel, work)


@router.post("/api/mcp/live-trading")
async def mcp_live_trading(request: Request):
    kernel = _kernel(request)
    try:
        body = await request.json()
    except Exception:
        body = None
    if (
        not isinstance(body, dict)
        or type(body.get("enabled")) is not bool
        or type(body.get("acknowledge", False)) is not bool
        or body.get("scope", "account") not in ("account", "all")
    ):
        return JSONResponse(
            {"error": "invalid_request", "detail": "Supply boolean enabled/acknowledge and scope account or all."},
            status_code=400,
        )
    enabled = body["enabled"]
    scope = body.get("scope", "account")
    if scope == "account" and any(
        not isinstance(body.get(key), str) or not body[key].strip()
        for key in ("tenant_session_id", "account_id")
    ):
        return JSONResponse(
            {"error": "account_scope_required", "detail": "Supply explicit tenant_session_id and account_id."},
            status_code=400,
        )

    def work():
        if scope == "account" and (
            body["tenant_session_id"] != kernel.active_session_id
            or body["account_id"] != kernel.selected_account_id
        ):
            return JSONResponse(
                {"error": "account_context_changed", "detail": "The selected session or account changed; refresh before retrying."},
                status_code=409,
            )
        if enabled and not kernel.mcp_write_enabled:
            return JSONResponse(
                {"error": "read_write_required", "detail": "Enable MCP R/W mode before authorizing live trading."},
                status_code=409,
            )
        if enabled and not body.get("acknowledge", False):
            return JSONResponse(
                {"error": "acknowledge_required", "detail": "Confirm live trading authorization."},
                status_code=403,
            )

        previous_paper = kernel.paper_mode_enabled
        previous_grants = set(kernel.live_trading_authorized_accounts)
        try:
            if enabled:
                kernel.paper_mode_enabled = False
                if kernel.paper_mode_enabled:
                    raise PermissionError("Paper mode could not be disabled.")
                if previous_paper:
                    kernel.live_authorization_revision += 1
            if scope == "all":
                if enabled:
                    kernel.authorize_all_live_accounts()
                else:
                    kernel.revoke_all_live_authorizations()
            else:
                kernel.set_account_live_authorization(
                    enabled, account_id=body["account_id"],
                    tenant_session_id=body["tenant_session_id"],
                )
            kernel.update_mcp_session_file()
            state = "AUTHORIZED" if enabled else "revoked"
            kernel.write_mcp_log(f"Live trading authorization ({scope}): {state} (web).")
            payload = mcp_status_web_payload(kernel)
            if enabled and previous_paper:
                kernel.record_event(
                    "trading", "paper_mode_toggled_from_web",
                    {"paper_mode": False, "previous_paper_mode": previous_paper, "acknowledged": True},
                )
            kernel.on_state_changed("mcp_status", payload)
        except Exception as exc:
            if enabled:
                kernel.live_trading_authorized_accounts.clear()
                kernel.live_trading_authorized_accounts.update(previous_grants)
                kernel.paper_mode_enabled = previous_paper
                kernel.live_authorization_revision += 1
            try:
                kernel.update_mcp_session_file()
            except Exception:
                pass
            try:
                kernel.update_mode_toggles()
            except Exception:
                pass
            if isinstance(exc, PermissionError):
                return JSONResponse({"error": "authorization_forbidden", "detail": str(exc)}, status_code=403)
            if isinstance(exc, ValueError):
                return JSONResponse({"error": "authorization_conflict", "detail": str(exc)}, status_code=409)
            return JSONResponse(
                {"error": "authorization_failed", "detail": (
                    "Live authorization failed; prior paper mode and grants were restored."
                    if enabled else "Authorization was revoked, but its status could not be saved."
                )},
                status_code=502,
            )
        return payload

    return await _run(kernel, work)
