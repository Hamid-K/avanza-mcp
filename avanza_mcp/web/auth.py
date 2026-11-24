"""Local web pairing, expiring browser trust, cookie sessions, CSRF and origin checks.

Browser trust restores web access only. Broker sessions and live authorization
are independent; neither is restored by these cookies. Only hashes of opaque
browser tokens are persisted in a private, permission-restricted local file.
"""

from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Request, WebSocket
from fastapi.responses import JSONResponse

from avanza_mcp import config

COOKIE_NAME = "avanza_web_auth"
REMEMBER_COOKIE_NAME = "avanza_web_remember"
CSRF_HEADER = "x-avanza-web-token"
REMEMBER_SECONDS = 30 * 24 * 60 * 60
_MAX_DEVICES = 32
_FAILURE_DELAY_SECONDS = 0.4


class TrustedBrowsers:
    def __init__(self, path: Path, port: int) -> None:
        self.path = path
        self.port = port
        self.lock = threading.RLock()

    @contextmanager
    def _locked(self):
        # Atomic replacement protects file contents; flock protects read/modify/write.
        with self.lock:
            fd = os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError("Remembered-browser lock must be a private, owner-only file.")
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    @staticmethod
    def digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _read(self) -> list[dict[str, Any]]:
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return []
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("Remembered-browser storage must be a private, owner-only file.")
            if info.st_size > 64 * 1024:
                raise ValueError("Remembered-browser storage exceeds its size limit.")
            payload = json.load(stream)
        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise ValueError("Invalid remembered-browser storage.")
        rows = payload.get("devices")
        if not isinstance(rows, list) or len(rows) > _MAX_DEVICES:
            raise ValueError("Invalid remembered-browser storage.")
        now = time.time()
        valid = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Invalid remembered-browser record.")
            digest = row.get("digest")
            expiry = row.get("expires_at")
            if (
                not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or not isinstance(expiry, (int, float)) or isinstance(expiry, bool)
                or not isinstance(row.get("port"), int) or isinstance(row.get("port"), bool)
            ):
                raise ValueError("Invalid remembered-browser record.")
            if now < expiry <= now + REMEMBER_SECONDS + 60:
                valid.append({"digest": digest, "expires_at": expiry, "port": row["port"]})
        return valid

    def _write(self, rows: list[dict[str, Any]]) -> None:
        fd, temporary = tempfile.mkstemp(prefix=".avanza-web-trust-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump({"version": 1, "devices": rows}, stream)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def lookup(self, token: str | None) -> str | None:
        if not token or len(token) > 256:
            return None
        digest = self.digest(token)
        try:
            with self._locked():
                rows = self._read()
        except (OSError, ValueError):
            return None
        return next((row["digest"] for row in rows if row["port"] == self.port
                     and hmac.compare_digest(row["digest"], digest)), None)

    def issue(self, previous: str | None = None) -> str:
        token = secrets.token_urlsafe(32)
        with self._locked():
            rows = self._read()
            previous_digest = self.digest(previous) if previous else None
            rows = [row for row in rows if row["digest"] != previous_digest]
            if len(rows) >= _MAX_DEVICES:
                raise ValueError("Too many remembered browsers. Forget an existing browser first.")
            rows.append({"digest": self.digest(token), "port": self.port,
                         "expires_at": time.time() + REMEMBER_SECONDS})
            self._write(rows)
        return token

    def revoke(self, token: str | None) -> None:
        if not token or len(token) > 256:
            return
        with self._locked():
            rows = self._read()
            digest = self.digest(token)
            self._write([row for row in rows if row["digest"] != digest])


class WebAuth:
    def __init__(self, port: int) -> None:
        self.port = int(port)
        self.login_token = secrets.token_urlsafe(24)
        self.session_value: str | None = None
        self.failed_attempts = 0
        self.trusted = TrustedBrowsers(config.WEB_SESSION_FILE.with_name(".avanza_web_devices.json"), self.port)
        self._sessions: dict[str, str | None] = {}
        self._revoked_devices: set[str] = set()
        self._lock = threading.RLock()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def write_session_file(self) -> None:
        payload = {
            "url": self.url,
            "token": self.login_token,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        config.WEB_SESSION_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(config.WEB_SESSION_FILE, 0o600)
        except OSError:
            pass

    def remove_session_file(self) -> None:
        try:
            config.WEB_SESSION_FILE.unlink()
        except (FileNotFoundError, OSError):
            pass

    def attempt_login(self, token: str) -> str | None:
        """Return the session value on success; None (after a delay) on failure."""
        supplied = str(token or "")
        if not supplied.isascii() or not hmac.compare_digest(supplied, self.login_token):
            self.failed_attempts += 1
            time.sleep(min(_FAILURE_DELAY_SECONDS * self.failed_attempts, 3.0))
            return None
        self.failed_attempts = 0
        return self.new_session()

    def new_session(self, device_digest: str | None = None) -> str:
        with self._lock:
            if len(self._sessions) >= 64:
                self._sessions.pop(next(iter(self._sessions)))
            self.session_value = secrets.token_urlsafe(24)
            self._sessions[self.session_value] = device_digest
            return self.session_value

    def remember(self, session: str, previous: str | None) -> str:
        with self._lock:
            if session not in self._sessions:
                raise ValueError("Web session is no longer authenticated.")
            token = self.trusted.issue(previous)
            self._sessions[session] = self.trusted.digest(token)
        return token

    def restore(self, remembered: str | None) -> str | None:
        with self._lock:
            digest = self.trusted.lookup(remembered)
            return self.new_session(digest) if digest and digest not in self._revoked_devices else None

    def forget(self, remembered: str | None) -> None:
        with self._lock:
            if remembered and len(remembered) <= 256:
                self._revoked_devices.add(self.trusted.digest(remembered))
            self.trusted.revoke(remembered)

    def logout(self, session: str | None = None, remembered: str | None = None) -> None:
        with self._lock:
            digest = self.trusted.digest(remembered) if remembered else None
            try:
                self.forget(remembered)
            finally:
                if session is None:
                    self._sessions.clear()
                else:
                    self._sessions.pop(session, None)
                    if digest:
                        self._sessions = {key: device for key, device in self._sessions.items() if device != digest}
                if self.session_value not in self._sessions:
                    self.session_value = next(reversed(self._sessions), None)

    # ------------------------------------------------------------------

    def _origin_ok(self, origin: str | None, host: str | None) -> bool:
        allowed = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if host is not None and host not in allowed:
            return False
        if origin:
            origin = origin.rstrip("/")
            if origin not in {f"http://{a}" for a in allowed}:
                return False
        return True

    def cookie_ok(self, cookie_value: str | None) -> bool:
        with self._lock:
            return bool(cookie_value and cookie_value in self._sessions)

    def check_request(self, request: Request, *, mutating: bool) -> JSONResponse | None:
        """Return an error response if the request is not authorized, else None."""
        if not self._origin_ok(request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"error": "origin_rejected"}, status_code=403)
        if not self.cookie_ok(request.cookies.get(COOKIE_NAME)):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if mutating:
            header = request.headers.get(CSRF_HEADER)
            if not (header and header.isascii() and hmac.compare_digest(str(header), request.cookies.get(COOKIE_NAME) or "")):
                return JSONResponse({"error": "csrf_required"}, status_code=403)
        return None

    def check_websocket(self, websocket: WebSocket) -> bool:
        if not self._origin_ok(websocket.headers.get("origin"), websocket.headers.get("host")):
            return False
        return self.cookie_ok(websocket.cookies.get(COOKIE_NAME))


def auth_state(request: Request, auth: "WebAuth") -> dict[str, Any]:
    return {"authenticated": auth.cookie_ok(request.cookies.get(COOKIE_NAME))}
