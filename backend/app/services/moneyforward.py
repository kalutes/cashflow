from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import ConnectorState, SyncRun, utcnow
from app.schemas import MoneyForwardSessionUpload, NormalizedSyncPayload
from app.services.ingestion import ingest_sync_payload


def get_moneyforward_status(client: httpx.Client | None = None) -> dict[str, Any]:
    owns_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        resp = http.get(f"{settings.mf_collector_url.rstrip('/')}/session/status")
        resp.raise_for_status()
        return resp.json()
    finally:
        if owns_client:
            http.close()


def upload_moneyforward_session(
    payload: MoneyForwardSessionUpload,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    owns_client = client is None
    http = client or httpx.Client(timeout=30.0)
    try:
        resp = http.post(
            f"{settings.mf_collector_url.rstrip('/')}/session",
            json=payload.model_dump(exclude_none=True),
        )
        resp.raise_for_status()
        return resp.json()
    finally:
        if owns_client:
            http.close()


def trigger_moneyforward_refresh(client: httpx.Client | None = None) -> dict[str, Any]:
    """Pass 1: ask mf-collector to trigger Money Forward ME upstream account refreshes."""
    owns_client = client is None
    http = client or httpx.Client(timeout=settings.mf_collector_timeout_seconds)
    try:
        resp = http.post(f"{settings.mf_collector_url.rstrip('/')}/refresh")
        resp.raise_for_status()
        return resp.json()
    finally:
        if owns_client:
            http.close()


def sync_moneyforward(
    db: Session,
    months_back: int = 2,
    trigger_refresh: bool = False,
    trigger: str = "manual",
    client: httpx.Client | None = None,
) -> SyncRun:
    """Pass 2 (or combined): scrape /accounts and /cf via mf-collector and ingest into PostgreSQL."""
    owns_client = client is None
    http = client or httpx.Client(timeout=settings.mf_collector_timeout_seconds)
    try:
        resp = http.post(
            f"{settings.mf_collector_url.rstrip('/')}/scrape",
            json={"months_back": months_back, "trigger_refresh": trigger_refresh},
        )
        resp.raise_for_status()
        raw = resp.json()
    finally:
        if owns_client:
            http.close()

    normalized = NormalizedSyncPayload.model_validate(raw)
    run = ingest_sync_payload(db, normalized, trigger=trigger)

    state = db.get(ConnectorState, "moneyforward")
    if state is None:
        state = ConnectorState(provider="moneyforward", config_json={}, cursor_json={})
        db.add(state)
    cursor = dict(state.cursor_json or {})
    cursor["last_sync_at"] = utcnow().isoformat()
    cursor["needs_reauth"] = normalized.needs_reauth
    state.cursor_json = cursor
    state.updated_at = utcnow()
    db.commit()
    return run
