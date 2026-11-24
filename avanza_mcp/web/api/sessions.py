"""Tenant-session endpoints: Avanza login (primary/extra/re-auth), activate, logout."""

import asyncio
import threading
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from avanza_mcp import auth as avanza_auth
from avanza_mcp.core.login import LoginResult, perform_login_headless
from avanza_mcp.rendering import account_rows_from_overview, default_account, open_order_items
from avanza_mcp.web.serializers import sessions_payload

router = APIRouter()
MAX_SAVED_LOGIN_PROFILES = 32
LOGIN_TIMEOUT_SECONDS = 300
_LOGIN_LOCK = threading.Lock()


class SavedProfileConflict(ValueError):
    pass


class SavedLoginFailure(Exception):
    def __init__(self, error: str, detail: str):
        super().__init__(detail)
        self.error = error
        self.detail = detail


def _onepassword_failure(exc: Exception) -> SavedLoginFailure:
    # Classify the adapter's diagnostics, but never echo its stdout/stderr.
    message = str(exc).lower()
    categories = [
        (("not installed", "not on path"), "onepassword_unavailable", "1Password CLI 'op' is not installed or is not on PATH."),
        (("timed out", "timeout"), "onepassword_timeout", "1Password approval timed out. Unlock 1Password and retry."),
        (("username field",), "onepassword_missing_username", "The 1Password item has no username field."),
        (("password field",), "onepassword_missing_password", "The 1Password item has no password field."),
        (("totp code", "otp field"), "onepassword_missing_totp", "The 1Password item has no usable TOTP field."),
        (("multiple items", "more than one", "ambiguous"), "onepassword_ambiguous_item", "Multiple 1Password items match. Use an exact item ID and vault."),
        (("not found", "isn't an item", "not an item", "could not find", "not a valid item"), "onepassword_item_not_found", "1Password item/vault was not found. Check the saved item reference and vault."),
        (("unauthorized", "authorization", "not signed in", "locked", "denied", "cancelled", "canceled"), "onepassword_authorization", "1Password access was not approved. Unlock it and approve the sign-in request."),
        (("invalid json", "unexpected item shape"), "onepassword_invalid_item", "1Password returned invalid item data. Check the saved item reference."),
    ]
    for terms, error, detail in categories:
        if any(term in message for term in terms):
            return SavedLoginFailure(error, detail)
    return SavedLoginFailure("onepassword_read_failed", "1Password could not read the item/vault. Check the saved reference, vault access, and approval.")


def _saved_bindings(kernel: Any) -> dict[tuple[str, str], str]:
    # References only, scoped to this kernel lifetime; never credentials or labels.
    if not hasattr(kernel, "_web_saved_login_sessions"):
        kernel._web_saved_login_sessions = {}
    bindings = kernel._web_saved_login_sessions
    for key, session_id in list(bindings.items()):
        if session_id not in kernel.tenant_sessions:
            del bindings[key]
    return bindings


def _profile_key(body: dict[str, Any]) -> tuple[str, str]:
    return str(body.get("op_item", "")).strip(), str(body.get("op_vault", "")).strip()


def _validate_profiles(body: Any) -> list[dict[str, str]]:
    if not isinstance(body, dict) or set(body) != {"profiles"}:
        raise ValueError("Supply only a profiles list; re-authentication is single-session only.")
    profiles = body["profiles"]
    if not isinstance(profiles, list) or not 1 <= len(profiles) <= MAX_SAVED_LOGIN_PROFILES:
        raise ValueError(f"Supply between 1 and {MAX_SAVED_LOGIN_PROFILES} saved profiles.")
    ids: set[str] = set()
    references: set[tuple[str, str]] = set()
    cleaned = []
    for profile in profiles:
        if not isinstance(profile, dict) or set(profile) - {"id", "label", "op_item", "op_vault"}:
            raise ValueError("Saved profiles may contain only id, label, op_item, and op_vault.")
        if any(not isinstance(value, str) or len(value) > 512 for value in profile.values()):
            raise ValueError("Saved profile metadata must be strings of at most 512 characters.")
        row = {key: profile.get(key, "").strip() for key in ("id", "label", "op_item", "op_vault")}
        key = _profile_key(row)
        if not row["id"] or not key[0]:
            raise ValueError("Each saved profile needs an id and 1Password item.")
        if row["id"] in ids or key in references:
            raise ValueError("Duplicate saved profile IDs or item/vault references are not allowed.")
        ids.add(row["id"])
        references.add(key)
        cleaned.append(row)
    return cleaned


def _apply_login_result(
    kernel: Any, result: LoginResult, *, refresh_session_id: str | None,
    label: str | None, activate: bool = True,
    cancelled: threading.Event | None = None,
) -> str:
    """Register a new tenant session (or refresh one in place) from a login result.

    Mirrors the state core of the TUI's complete_login. Returns the session id.
    """
    with kernel.state_lock:
        if cancelled is not None and cancelled.is_set():
            raise TimeoutError("Login timed out.")
        refresh_token = str(refresh_session_id or "").strip()
        if refresh_token:
            if refresh_token not in kernel.tenant_sessions:
                raise SavedProfileConflict("The session to re-authenticate no longer exists.")
            kernel.revoke_session_live_authorizations(refresh_token)
            kernel.on_state_changed("mcp_status")
            context = kernel.tenant_sessions[refresh_token]
            accounts = account_rows_from_overview(result.overview)
            old_ids = {str(item.get("id", "")) for item in context.accounts}
            new_ids = {str(item.get("id", "")) for item in accounts}
            if old_ids and not old_ids.intersection(new_ids):
                raise SavedProfileConflict("Login account identity does not match the session to refresh.")
            context.avanza = result.avanza
            if label:
                context.label = str(label)
            context.accounts = accounts
            selected = str(context.selected_account_id or "").strip()
            if not selected or not any(str(item.get("id", "")) == selected for item in accounts):
                default = default_account(accounts)
                context.selected_account_id = str(default.get("id", "")) if default else None
            context.latest_portfolio_data = result.portfolio if isinstance(result.portfolio, dict) else None
            context.latest_stoploss_items = (
                [item for item in result.stoplosses if isinstance(item, dict)]
                if isinstance(result.stoplosses, list)
                else []
            )
            context.latest_open_order_items = [item for item in open_order_items(result.orders) if isinstance(item, dict)]
            context.auth_valid = True
            context.auth_error = ""
            kernel.live_refresh_auth_blocked_sessions.discard(context.session_id)
            kernel.live_refresh_auth_last_notice_at.pop(context.session_id, None)
        else:
            context = kernel.register_tenant_session(
                result.avanza,
                result.overview,
                result.portfolio,
                result.stoplosses,
                result.orders,
                label=label,
            )
        kernel.revoke_session_live_authorizations(context.session_id)
        kernel.update_tenant_session_data_cache(
            context.session_id,
            result.overview,
            result.portfolio if isinstance(result.portfolio, dict) else None,
            result.stoplosses,
            result.orders,
        )
        if activate or not kernel.active_session_id or kernel.active_session_id == context.session_id:
            kernel.load_active_state_from_tenant(context)
            kernel.position_row_cache = {}
    kernel.on_state_changed("sessions")
    kernel.on_state_changed("portfolio")
    kernel.on_state_changed("orders")
    kernel.on_state_changed("stoplosses")
    kernel.write_log(f"Web login completed for session {context.label} ({context.session_id}).")
    return context.session_id


def _login_worker(
    kernel: Any, body: dict[str, Any], *, activate: bool = True,
    cancelled: threading.Event | None = None, progress: dict[str, Any] | None = None,
) -> str:
    mode = str(body.get("mode", "credentials")).strip().lower()
    refresh = str(body.get("refresh_session_id", "")).strip()
    key = _profile_key(body) if mode == "1password" else None
    with kernel.state_lock:
        bindings = _saved_bindings(kernel)
        if refresh and refresh not in kernel.tenant_sessions:
            raise SavedProfileConflict("The session to re-authenticate no longer exists.")
        bound_keys = [reference for reference, session_id in bindings.items() if session_id == refresh]
        if refresh and key is not None and bound_keys and key not in bound_keys:
            raise SavedProfileConflict("Choose the exact 1Password item/vault for this session.")
        existing = bindings.get(key) if key is not None else None
        if existing and refresh and existing != refresh:
            raise SavedProfileConflict("This 1Password profile belongs to a different session.")
        if existing and not refresh:
            context = kernel.tenant_sessions[existing]
            if context.auth_valid:
                if activate:
                    kernel.activate_tenant_session(existing)
                    kernel.on_state_changed("portfolio")
                    kernel.on_state_changed("orders")
                    kernel.on_state_changed("stoplosses")
                return existing
            refresh = existing
        if refresh:
            kernel.revoke_session_live_authorizations(refresh)
            kernel.on_state_changed("mcp_status")

    def check_cancelled():
        if cancelled is not None and cancelled.is_set():
            raise TimeoutError("Login timed out.")

    try:
        check_cancelled()
        if mode == "1password":
            item = str(body.get("op_item", "")).strip()
            if not item:
                raise ValueError("1Password item is required.")
            vault = str(body.get("op_vault", "")).strip() or None
            try:
                credentials = avanza_auth.onepassword_credentials(item, vault)
            except Exception as exc:
                raise _onepassword_failure(exc) from None
        elif mode == "credentials":
            username = str(body.get("username", "")).strip()
            password = str(body.get("password", ""))
            totp = str(body.get("totp", "")).strip()
            if not username or not password:
                raise ValueError("Username and password are required.")
            credentials = {"username": username, "password": password}
            if totp:
                credentials["totpCode"] = totp
        else:
            raise ValueError("Unknown login mode.")

        def on_stage(message: str, index: int, fn, *args):
            check_cancelled()
            kernel.event_bus.publish("login_progress", {**(progress or {}), "message": message, "index": index})
            value = fn(*args)
            check_cancelled()
            return value

        check_cancelled()
        result = perform_login_headless(credentials, run_stage=on_stage)
        with kernel.state_lock:
            check_cancelled()
            session_id = _apply_login_result(
                kernel, result, refresh_session_id=refresh,
                label=str(body.get("label", "")).strip() or None,
                activate=activate, cancelled=cancelled,
            )
            bindings = _saved_bindings(kernel)
            if key is not None:
                bindings[key] = session_id
            return session_id
    finally:
        if refresh:
            with kernel.state_lock:
                kernel.revoke_session_live_authorizations(refresh)
                kernel.on_state_changed("mcp_status")


async def _bounded_login(kernel: Any, body: dict[str, Any], **kwargs: Any) -> str:
    if not _LOGIN_LOCK.acquire(blocking=False):
        raise SavedProfileConflict("Another sign-in is still running. Wait for it to finish before retrying.")
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    cancelled = threading.Event()

    def deliver(value: str | None, error: Exception | None):
        if not future.done():
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(value)

    def work():
        value = None
        error = None
        try:
            value = _login_worker(kernel, body, cancelled=cancelled, **kwargs)
        except Exception as exc:
            error = exc
        finally:
            _LOGIN_LOCK.release()
        if not loop.is_closed():
            try:
                loop.call_soon_threadsafe(deliver, value, error)
            except RuntimeError:
                pass

    # A timed-out blocking provider must keep the gate until it actually exits.
    # The cancellation flag prevents its late result from registering a session.
    worker = threading.Thread(target=work, daemon=True, name="avanza-web-saved-login")
    try:
        worker.start()
    except Exception:
        _LOGIN_LOCK.release()
        raise
    try:
        return await asyncio.wait_for(future, timeout=LOGIN_TIMEOUT_SECONDS)
    except BaseException:
        cancelled.set()
        raise


@router.post("/api/sessions")
async def create_session(request: Request):
    kernel = request.app.state.runtime.kernel
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid_request", "detail": "Login must be a JSON object."}, status_code=400)
    try:
        session_id = await _bounded_login(kernel, body)
    except SavedProfileConflict as exc:
        return JSONResponse({"error": "login_conflict", "detail": str(exc)}, status_code=409)
    except TimeoutError:
        kernel.event_bus.publish("login_progress", None)
        return JSONResponse({"error": "login_timeout", "detail": "Sign-in timed out. Check 1Password and retry after it finishes."}, status_code=504)
    except SavedLoginFailure as exc:
        kernel.event_bus.publish("login_progress", None)
        return JSONResponse({"error": exc.error, "detail": exc.detail}, status_code=502)
    except ValueError as exc:
        kernel.event_bus.publish("login_progress", None)
        return JSONResponse({"error": "invalid_request", "detail": str(exc)}, status_code=400)
    except Exception as exc:
        kernel.event_bus.publish("login_progress", None)
        return JSONResponse({"error": "login_failed", "detail": str(exc)}, status_code=502)
    kernel.event_bus.publish("login_progress", None)
    return {"ok": True, "session_id": session_id, **sessions_payload(kernel)}


@router.post("/api/sessions/batch")
async def create_saved_sessions(request: Request):
    kernel = request.app.state.runtime.kernel
    try:
        profiles = _validate_profiles(await request.json())
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ValueError) else "Invalid JSON request."
        return JSONResponse({"error": "invalid_request", "detail": detail}, status_code=400)
    results = []
    stopped = False
    for position, profile in enumerate(profiles, 1):
        progress = {"profile_id": profile["id"], "label": profile["label"], "position": position, "total": len(profiles)}
        row: dict[str, Any] = {"profile_id": profile["id"], "label": profile["label"]}
        if stopped:
            row.update(status="not_attempted", detail="A sign-in is still running; retry after it finishes.")
        else:
            with kernel.state_lock:
                existing = _saved_bindings(kernel).get(_profile_key(profile))
                context = kernel.tenant_sessions.get(existing)
                was_valid = context is not None and context.auth_valid
            kernel.event_bus.publish("login_progress", {**progress, "message": "Waiting for 1Password...", "index": 0})
            try:
                session_id = await _bounded_login(kernel, {**profile, "mode": "1password"}, activate=False, progress=progress)
                row.update(session_id=session_id, status="skipped" if was_valid else "refreshed" if existing else "authenticated")
            except SavedProfileConflict as exc:
                row.update(status="failed", error="login_conflict", detail=str(exc))
                stopped = _LOGIN_LOCK.locked()
            except TimeoutError:
                row.update(status="failed", error="login_timeout", detail="Sign-in timed out. Check 1Password before retrying.")
                stopped = True
            except SavedLoginFailure as exc:
                row.update(status="failed", error=exc.error, detail=exc.detail)
            except Exception:
                row.update(status="failed", error="login_failed", detail="Sign-in failed. Check 1Password authorization and login details.")
        results.append(row)
        kernel.event_bus.publish("login_progress", {**progress, "message": row["status"], "result": row})
    kernel.event_bus.publish("login_progress", None)
    failed = sum(row["status"] in {"failed", "not_attempted"} for row in results)
    with kernel.state_lock:
        payload = sessions_payload(kernel)
    return {"ok": failed == 0, "results": results, "completed": len(results) - failed, "failed": failed, **payload}


@router.get("/api/sessions")
async def list_sessions(request: Request):
    return sessions_payload(request.app.state.runtime.kernel)


@router.post("/api/sessions/{session_id}/activate")
async def activate_session(session_id: str, request: Request):
    kernel = request.app.state.runtime.kernel

    def work() -> None:
        with kernel.state_lock:
            kernel.activate_tenant_session(session_id)

    try:
        await asyncio.to_thread(work)
    except ValueError as exc:
        return JSONResponse({"error": "unknown_session", "detail": str(exc)}, status_code=404)
    kernel.on_state_changed("portfolio")
    return {"ok": True, **sessions_payload(kernel)}


@router.delete("/api/sessions/{session_id}")
async def logout_session(session_id: str, request: Request):
    kernel = request.app.state.runtime.kernel
    if session_id not in kernel.tenant_sessions:
        return JSONResponse({"error": "unknown_session"}, status_code=404)

    def work() -> None:
        with kernel.state_lock:
            kernel.logout_session_state(session_id)

    await asyncio.to_thread(work)
    kernel.on_state_changed("sessions")
    kernel.on_state_changed("portfolio")
    return {"ok": True, **sessions_payload(kernel)}


@router.delete("/api/sessions")
async def logout_all(request: Request):
    kernel = request.app.state.runtime.kernel

    def work() -> None:
        with kernel.state_lock:
            kernel.logout_all_sessions_state()

    await asyncio.to_thread(work)
    kernel.on_state_changed("sessions")
    kernel.on_state_changed("portfolio")
    return {"ok": True, **sessions_payload(kernel)}
