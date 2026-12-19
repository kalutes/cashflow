from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.auth as app_auth
from app.config import settings


def _mcp_initialize_payload() -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1"},
        },
    }


def _mcp_headers(password: str | None = None) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if password is not None:
        headers["Authorization"] = f"Bearer {password}"
    return headers


def test_auth_disabled_allows_api_and_mcp(api_client: TestClient) -> None:
    status = api_client.get("/api/auth/status")
    assert status.status_code == 200
    assert status.json() == {"auth_enabled": False, "authenticated": True}

    assert api_client.get("/api/accounts").status_code == 200
    assert api_client.get("/docs").status_code == 200

    mcp_res = api_client.post("/mcp", json=_mcp_initialize_payload(), headers=_mcp_headers())
    assert mcp_res.status_code == 200
    assert "result" in mcp_res.json()


def test_auth_enabled_gates_api_docs_and_mcp(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_password", "super-secret-pw")

    # Health and auth status stay reachable
    assert api_client.get("/api/health").status_code == 200
    status = api_client.get("/api/auth/status")
    assert status.status_code == 200
    assert status.json() == {"auth_enabled": True, "authenticated": False}

    # API, OpenAPI docs, and MCP all return 401 without credentials
    for method, path in [
        ("GET", "/api/accounts"),
        ("GET", "/api/transactions"),
        ("GET", "/api/cashflow/monthly"),
        ("GET", "/docs"),
        ("GET", "/openapi.json"),
    ]:
        res = api_client.request(method, path)
        assert res.status_code == 401, f"Expected 401 for {method} {path}, got {res.status_code}"
        assert res.headers.get("www-authenticate") == 'Bearer realm="cashflow"'

    mcp_unauth = api_client.post("/mcp", json=_mcp_initialize_payload(), headers=_mcp_headers())
    assert mcp_unauth.status_code == 401
    assert mcp_unauth.headers.get("www-authenticate") == 'Bearer realm="cashflow"'

    mcp_wrong = api_client.post("/mcp", json=_mcp_initialize_payload(), headers=_mcp_headers("wrong-pw"))
    assert mcp_wrong.status_code == 401

    # Valid Bearer token unlocks both REST API and MCP
    assert api_client.get("/api/accounts", headers={"Authorization": "Bearer super-secret-pw"}).status_code == 200
    mcp_ok = api_client.post("/mcp", json=_mcp_initialize_payload(), headers=_mcp_headers("super-secret-pw"))
    assert mcp_ok.status_code == 200
    assert "result" in mcp_ok.json()


def test_login_cookie_lifecycle_and_password_rotation(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_password", "my-lan-pass")

    # Wrong password rejected
    bad = api_client.post("/api/auth/login", json={"password": "nope"})
    assert bad.status_code == 401
    assert api_client.get("/api/accounts").status_code == 401

    # Correct password sets HttpOnly session cookie
    ok = api_client.post("/api/auth/login", json={"password": "my-lan-pass"})
    assert ok.status_code == 200
    assert ok.json() == {"auth_enabled": True, "authenticated": True}
    set_cookie = ok.headers.get("set-cookie", "")
    assert "cashflow_session=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()

    # Session cookie unlocks status and protected routes
    assert api_client.get("/api/auth/status").json() == {"auth_enabled": True, "authenticated": True}
    assert api_client.get("/api/accounts").status_code == 200

    # Rotating APP_PASSWORD immediately invalidates existing cookies
    monkeypatch.setattr(settings, "app_password", "rotated-pass")
    assert api_client.get("/api/accounts").status_code == 401
    assert api_client.get("/api/auth/status").json() == {"auth_enabled": True, "authenticated": False}

    # Re-login with new password and log out
    assert api_client.post("/api/auth/login", json={"password": "rotated-pass"}).status_code == 200
    assert api_client.get("/api/accounts").status_code == 200

    out = api_client.post("/api/auth/logout")
    assert out.status_code == 200
    assert api_client.get("/api/accounts").status_code == 401


def test_login_rate_limiting(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_password", "correct-pw")
    app_auth._failed_logins.clear()

    for _ in range(app_auth._LOGIN_MAX_FAILURES):
        res = api_client.post("/api/auth/login", json={"password": "wrong"})
        assert res.status_code == 401

    blocked = api_client.post("/api/auth/login", json={"password": "correct-pw"})
    assert blocked.status_code == 429
