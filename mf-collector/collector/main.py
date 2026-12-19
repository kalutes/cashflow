from __future__ import annotations

import threading
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from collector.scraper import run_refresh_pass, run_scrape_pass
from collector.session import get_session_status, save_storage_state

app = FastAPI(title="Cashflow Money Forward Collector", version="0.1.0")
_browser_lock = threading.Lock()


class SessionUpload(BaseModel):
    storage_state: dict[str, Any] | None = None
    cookies: list[dict[str, Any]] | None = None


class ScrapeRequest(BaseModel):
    months_back: int = Field(default=2, ge=1, le=12)
    trigger_refresh: bool = False


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/session/status")
def session_status() -> dict[str, Any]:
    return get_session_status()


@app.post("/session")
def upload_session(body: SessionUpload) -> dict[str, Any]:
    try:
        with _browser_lock:
            return save_storage_state(storage_state=body.storage_state, cookies=body.cookies)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/refresh")
def trigger_refresh() -> dict[str, Any]:
    with _browser_lock:
        return run_refresh_pass()


@app.post("/scrape")
def scrape(body: ScrapeRequest = ScrapeRequest()) -> dict[str, Any]:
    with _browser_lock:
        return run_scrape_pass(
            months_back=body.months_back,
            trigger_refresh=body.trigger_refresh,
        )
