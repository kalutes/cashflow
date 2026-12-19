from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATE_DIR = Path(os.environ.get("MF_STATE_DIR", "/data/mf-state"))
STORAGE_STATE_FILE = STATE_DIR / "storageState.json"


def _normalize_same_site(val: Any) -> str:
    if not val:
        return "Lax"
    low = str(val).strip().lower()
    if low in ("strict",):
        return "Strict"
    if low in ("none", "no_restriction"):
        return "None"
    return "Lax"


def convert_browser_cookies_to_storage_state(cookies: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert Chrome/Firefox Cookie-Editor JSON arrays into Playwright storageState format."""
    pw_cookies: list[dict[str, Any]] = []
    for c in cookies:
        name = c.get("name")
        value = c.get("value")
        domain = c.get("domain")
        if not name or value is None or not domain:
            continue
        expires_raw = c.get("expires", c.get("expirationDate", -1))
        try:
            expires = float(expires_raw) if expires_raw is not None else -1.0
        except (TypeError, ValueError):
            expires = -1.0

        pw_cookies.append(
            {
                "name": str(name),
                "value": str(value),
                "domain": str(domain),
                "path": str(c.get("path") or "/"),
                "expires": expires,
                "httpOnly": bool(c.get("httpOnly", False)),
                "secure": bool(c.get("secure", True)),
                "sameSite": _normalize_same_site(c.get("sameSite")),
            }
        )
    return {"cookies": pw_cookies, "origins": []}


def save_storage_state(
    storage_state: dict[str, Any] | None = None,
    cookies: list[dict[str, Any]] | None = None,
    state_file: Path = STORAGE_STATE_FILE,
) -> dict[str, Any]:
    """Persist Playwright storageState atomically."""
    if storage_state is not None:
        state_obj = storage_state
        if "cookies" not in state_obj:
            raise ValueError("storage_state must contain a 'cookies' key")
        state_obj.setdefault("origins", [])
    elif cookies is not None:
        state_obj = convert_browser_cookies_to_storage_state(cookies)
    else:
        raise ValueError("Provide either storage_state or cookies")

    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_file.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(state_file)
    return {
        "saved": True,
        "cookie_count": len(state_obj.get("cookies", [])),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def get_session_status(state_file: Path = STORAGE_STATE_FILE) -> dict[str, Any]:
    if not state_file.exists():
        return {"reachable": True, "has_session": False, "cookie_count": 0, "updated_at": None}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        mtime = datetime.fromtimestamp(state_file.stat().st_mtime, tz=timezone.utc).isoformat()
        return {
            "reachable": True,
            "has_session": len(data.get("cookies", [])) > 0,
            "cookie_count": len(data.get("cookies", [])),
            "updated_at": mtime,
        }
    except Exception as exc:
        return {"reachable": True, "has_session": False, "error": str(exc)}
