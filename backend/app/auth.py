from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections import defaultdict
from http.cookies import SimpleCookie

from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings

SESSION_COOKIE_NAME = "cashflow_session"
_LOGIN_WINDOW_SECONDS = 60
_LOGIN_MAX_FAILURES = 10
_failed_logins: dict[str, list[float]] = defaultdict(list)


def is_auth_enabled() -> bool:
    return bool(settings.app_password)


def verify_password(candidate: str) -> bool:
    if not settings.app_password:
        return True
    return hmac.compare_digest(candidate.encode("utf-8"), settings.app_password.encode("utf-8"))


def _signing_key() -> bytes:
    return hashlib.sha256(f"cashflow-session-v1:{settings.app_password}".encode("utf-8")).digest()


def create_session_token(now: int | None = None) -> str:
    issued = int(time.time()) if now is None else now
    exp = issued + max(settings.session_max_age_days, 1) * 86400
    payload = f"{issued}.{exp}"
    sig = hmac.new(_signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: str, now: int | None = None) -> bool:
    if not settings.app_password:
        return True
    parts = token.strip().split(".")
    if len(parts) != 3:
        return False
    issued_s, exp_s, sig = parts
    try:
        exp = int(exp_s)
        int(issued_s)
    except ValueError:
        return False
    current = int(time.time()) if now is None else now
    if current >= exp:
        return False
    payload = f"{issued_s}.{exp_s}"
    expected = hmac.new(_signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def extract_bearer_token(auth_header: str | None) -> str | None:
    if not auth_header:
        return None
    parts = auth_header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip()


def extract_session_cookie(cookie_header: str | None) -> str | None:
    if not cookie_header:
        return None
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return None
    morsel = jar.get(SESSION_COOKIE_NAME)
    return morsel.value if morsel else None


def is_request_authenticated(auth_header: str | None, cookie_header: str | None) -> bool:
    if not is_auth_enabled():
        return True
    bearer = extract_bearer_token(auth_header)
    if bearer is not None and verify_password(bearer):
        return True
    cookie_tok = extract_session_cookie(cookie_header)
    if cookie_tok is not None and verify_session_token(cookie_tok):
        return True
    return False


def check_login_rate_limit(client_ip: str) -> bool:
    """Return True if login attempt is allowed, False if rate-limited."""
    now = time.monotonic()
    cutoff = now - _LOGIN_WINDOW_SECONDS
    recent = [ts for ts in _failed_logins.get(client_ip, []) if ts > cutoff]
    _failed_logins[client_ip] = recent
    return len(recent) < _LOGIN_MAX_FAILURES


def record_login_failure(client_ip: str) -> None:
    _failed_logins[client_ip].append(time.monotonic())


def clear_login_failures(client_ip: str) -> None:
    _failed_logins.pop(client_ip, None)


def _is_protected_path(path: str) -> bool:
    if path == "/api/health" or path.startswith("/api/auth/"):
        return False
    if path == "/api" or path.startswith("/api/"):
        return True
    if path == "/mcp" or path.startswith("/mcp/"):
        return True
    if path in ("/docs", "/redoc", "/openapi.json"):
        return True
    return False


class PasswordAuthMiddleware:
    """Pure ASGI middleware gating /api/*, /mcp, and OpenAPI docs when APP_PASSWORD is set."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or not is_auth_enabled():
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""
        if not _is_protected_path(path):
            await self.app(scope, receive, send)
            return

        auth_header: str | None = None
        cookie_parts: list[str] = []
        for raw_k, raw_v in scope.get("headers", []):
            k = raw_k.lower()
            if k == b"authorization":
                auth_header = raw_v.decode("latin1")
            elif k == b"cookie":
                cookie_parts.append(raw_v.decode("latin1"))
        cookie_header = "; ".join(cookie_parts) if cookie_parts else None

        if is_request_authenticated(auth_header, cookie_header):
            await self.app(scope, receive, send)
            return

        body = json.dumps({"detail": "Authentication required"}).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"www-authenticate", b'Bearer realm="cashflow"'),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
