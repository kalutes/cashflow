from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app.auth import (
    SESSION_COOKIE_NAME,
    check_login_rate_limit,
    clear_login_failures,
    create_session_token,
    is_auth_enabled,
    is_request_authenticated,
    record_login_failure,
    verify_password,
)
from app.config import settings

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    password: str


class AuthStatusResponse(BaseModel):
    auth_enabled: bool
    authenticated: bool


@router.get("/status", response_model=AuthStatusResponse)
def auth_status(request: Request) -> AuthStatusResponse:
    enabled = is_auth_enabled()
    authed = is_request_authenticated(
        request.headers.get("authorization"),
        request.headers.get("cookie"),
    )
    return AuthStatusResponse(auth_enabled=enabled, authenticated=authed)


@router.post("/login", response_model=AuthStatusResponse)
def login(body: LoginRequest, request: Request, response: Response) -> AuthStatusResponse:
    if not is_auth_enabled():
        return AuthStatusResponse(auth_enabled=False, authenticated=True)

    client_ip = (request.client.host if request.client else "unknown") or "unknown"
    if not check_login_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Too many failed login attempts. Try again in a minute.")

    if not verify_password(body.password):
        record_login_failure(client_ip)
        raise HTTPException(status_code=401, detail="Invalid password")

    clear_login_failures(client_ip)
    token = create_session_token()
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=max(settings.session_max_age_days, 1) * 86400,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return AuthStatusResponse(auth_enabled=True, authenticated=True)


@router.post("/logout", response_model=AuthStatusResponse)
def logout(response: Response) -> AuthStatusResponse:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return AuthStatusResponse(auth_enabled=is_auth_enabled(), authenticated=not is_auth_enabled())
