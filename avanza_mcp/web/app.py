"""FastAPI application factory for the Avanza-MCP Web UI."""

import asyncio
import base64
import hashlib
import re
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from avanza_mcp.config import APP_VERSION
from avanza_mcp.web.api.data import router as data_router
from avanza_mcp.web.api.sessions import router as sessions_router
from avanza_mcp.web.api.mcp import router as mcp_router
from avanza_mcp.web.api.paper import router as paper_router
from avanza_mcp.web.api.research import router as research_router
from avanza_mcp.web.api.trading import router as trading_router
from avanza_mcp.web.auth import COOKIE_NAME, REMEMBER_COOKIE_NAME, REMEMBER_SECONDS, WebAuth
from avanza_mcp.web.runtime import WebRuntime
from avanza_mcp.web.serializers import mcp_status_web_payload

STATIC_DIR = Path(__file__).parent / "static"

_PUBLIC_PATHS = {"/", "/favicon.ico", "/api/auth/login", "/api/auth/me"}
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _import_map_hashes() -> str:
    """CSP sha256 sources for the inline import map(s) in index.html.

    The strict CSP blocks inline scripts; the import map is the one inline
    script we need, so it is allow-listed by content hash. Computed from the
    file at startup so edits to the map can never silently break the page.
    """
    html = (STATIC_DIR / "index.html").read_text()
    sources = []
    for match in re.finditer(r'<script type="importmap">(.*?)</script>', html, re.S):
        digest = hashlib.sha256(match.group(1).encode()).digest()
        sources.append("'sha256-" + base64.b64encode(digest).decode() + "'")
    return " ".join(sources)


def _csp_value(port: int) -> str:
    # 'unsafe-eval' is required by Vue's no-build runtime template compiler.
    # TradingView stays in a separate public iframe, not in app script-src.
    return (
        "default-src 'none'; "
        f"script-src 'self' https://cdn.jsdelivr.net 'unsafe-eval' {_import_map_hashes()}; "
        "frame-src https://www.tradingview-widget.com https://s.tradingview.com; "
        # Pinned Lightweight Charts 4.2.0 injects this static attribution style.
        "style-src 'self' 'sha256-3pRED1tOXas1FXFoPb9TGCjmYe9XQsmO9OV23khV2nY='; "
        "img-src 'self' data:; "
        f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port} https://cdn.jsdelivr.net; "
        "font-src 'self'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    )


def create_web_app(runtime: WebRuntime) -> FastAPI:
    auth: WebAuth = runtime.auth
    app = FastAPI(title="Avanza-MCP Web", version=APP_VERSION, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    csp = _csp_value(runtime.port)

    # Selection and authentication changes also refresh the account grant view.
    kernel = runtime.kernel
    state_changed = getattr(kernel, "on_state_changed", None)
    if callable(state_changed) and not getattr(kernel, "_web_authorization_status_hook", False):

        def push_state_changed(channel: str, payload=None) -> None:
            with kernel.state_lock:
                state_changed(channel, payload)
                if channel in {"sessions", "accounts", "portfolio"}:
                    state_changed("mcp_status", mcp_status_web_payload(kernel))

        kernel.on_state_changed = push_state_changed
        kernel._web_authorization_status_hook = True

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        path = request.url.path
        is_api = path.startswith("/api/")
        if is_api and path not in _PUBLIC_PATHS:
            denial = auth.check_request(request, mutating=request.method in _MUTATING_METHODS)
            if denial is not None:
                return denial
        elif is_api and request.method in _MUTATING_METHODS:
            # public API paths still get origin validation
            if not auth._origin_ok(request.headers.get("origin"), request.headers.get("host")):
                return JSONResponse({"error": "origin_rejected"}, status_code=403)

        response: Response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        if not is_api:
            response.headers["Content-Security-Policy"] = csp
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.on_event("startup")
    async def _startup() -> None:
        runtime.event_bus.attach_loop(asyncio.get_running_loop())
        runtime.start_background_loops()

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        runtime.stop()

    # ------------------------------------------------------------------ auth

    def set_session_cookie(response: Response, value: str) -> None:
        response.set_cookie(COOKIE_NAME, value, httponly=True, samesite="strict", path="/")

    def set_remember_cookie(response: Response, value: str) -> None:
        response.set_cookie(REMEMBER_COOKIE_NAME, value, max_age=REMEMBER_SECONDS,
                            httponly=True, samesite="strict", path="/api/auth")

    @app.post("/api/auth/login")
    async def auth_login(request: Request):
        if not auth._origin_ok(request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"error": "origin_rejected"}, status_code=403)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict) or not isinstance(body.get("remember", False), bool):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        token = str((body or {}).get("token", ""))
        session_value = await asyncio.to_thread(auth.attempt_login, token)
        if session_value is None:
            return JSONResponse({"error": "invalid_token"}, status_code=401)
        remembered = request.cookies.get(REMEMBER_COOKIE_NAME)
        try:
            device = await asyncio.to_thread(auth.remember, session_value, remembered) if body.get("remember") else None
            if not device:
                await asyncio.to_thread(auth.forget, remembered)
        except (OSError, ValueError):
            auth.logout(session_value)
            return JSONResponse({"error": "remember_failed", "detail": "Could not update private remembered-browser storage."}, status_code=503)
        response = JSONResponse({"ok": True, "csrf_token": session_value, "remembered": bool(device)})
        set_session_cookie(response, session_value)
        if device:
            set_remember_cookie(response, device)
        else:
            response.delete_cookie(REMEMBER_COOKIE_NAME, path="/api/auth")
        return response

    @app.post("/api/auth/remember")
    async def remember_browser(request: Request):
        try:
            device = await asyncio.to_thread(auth.remember, request.cookies[COOKIE_NAME],
                                            request.cookies.get(REMEMBER_COOKIE_NAME))
        except (OSError, ValueError):
            return JSONResponse({"error": "remember_failed", "detail": "Could not save private remembered-browser storage."}, status_code=503)
        response = JSONResponse({"ok": True, "remembered": True})
        set_remember_cookie(response, device)
        return response

    @app.delete("/api/auth/remember")
    async def forget_browser(request: Request):
        try:
            await asyncio.to_thread(auth.forget, request.cookies.get(REMEMBER_COOKIE_NAME))
        except (OSError, ValueError):
            return JSONResponse({"error": "forget_failed", "detail": "Could not revoke remembered-browser storage."}, status_code=503)
        response = JSONResponse({"ok": True, "remembered": False})
        response.delete_cookie(REMEMBER_COOKIE_NAME, path="/api/auth")
        return response

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request):
        denial = auth.check_request(request, mutating=True)
        if denial is not None:
            return denial
        try:
            await asyncio.to_thread(auth.logout, request.cookies.get(COOKIE_NAME),
                                    request.cookies.get(REMEMBER_COOKIE_NAME))
        except (OSError, ValueError):
            response = JSONResponse({"ok": False, "logged_out": True, "error": "forget_failed",
                                     "detail": "Web session closed, but persistent browser trust could not be revoked. Repair or remove .avanza_web_devices.json before restarting."}, status_code=503)
        else:
            response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE_NAME, path="/")
        response.delete_cookie(REMEMBER_COOKIE_NAME, path="/api/auth")
        return response

    @app.get("/api/auth/me")
    async def auth_me(request: Request):
        if not auth._origin_ok(request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"error": "origin_rejected"}, status_code=403)
        session = request.cookies.get(COOKIE_NAME)
        remembered = request.cookies.get(REMEMBER_COOKIE_NAME)
        restored = None
        if not auth.cookie_ok(session):
            restored = await asyncio.to_thread(auth.restore, remembered)
            session = restored
        authenticated = auth.cookie_ok(session)
        payload = {"authenticated": authenticated, "remembered": bool(await asyncio.to_thread(auth.trusted.lookup, remembered))}
        if authenticated:
            payload["csrf_token"] = session
        response = JSONResponse(payload)
        if restored:
            set_session_cookie(response, restored)
        return response

    # ------------------------------------------------------------------ meta

    @app.get("/api/meta")
    async def meta(request: Request):
        kernel = runtime.kernel
        return {
            "app_version": APP_VERSION,
            "paper_mode": kernel.paper_mode_enabled,
            "debug": kernel.debug_mode,
            "update": {
                "text": kernel.update_status_text,
                "latest": kernel.update_status_latest,
                "outdated": kernel.update_status_outdated,
                "error": kernel.update_status_error,
            },
            "has_session": bool(kernel.tenant_sessions),
        }

    # ------------------------------------------------------------------ ws

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        if not auth.check_websocket(websocket):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        client_id, queue = runtime.event_bus.subscribe()
        try:
            await websocket.send_json({"type": "hello", "seq": 0, "payload": {"app_version": APP_VERSION}})
            while True:
                if not auth.check_websocket(websocket):
                    await websocket.close(code=4401)
                    break
                sender = asyncio.create_task(queue.get())
                receiver = asyncio.create_task(websocket.receive_text())
                done, pending = await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                if receiver in done:
                    try:
                        receiver.result()
                    except (WebSocketDisconnect, RuntimeError):
                        break
                if sender in done:
                    if not auth.check_websocket(websocket):
                        await websocket.close(code=4401)
                        break
                    await websocket.send_json(sender.result())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            runtime.event_bus.unsubscribe(client_id)

    app.include_router(sessions_router)
    app.include_router(data_router)
    app.include_router(trading_router)
    app.include_router(mcp_router)
    app.include_router(paper_router)
    app.include_router(research_router)

    # ------------------------------------------------------------------ static

    @app.get("/")
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    return app
