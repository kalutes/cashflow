from __future__ import annotations

from datetime import date
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Institution, SyncRun
from app.schemas import (
    MoneyForwardSessionUpload,
    MoneyForwardSyncRequest,
    SimpleFINClaimRequest,
    SimpleFINSyncRequest,
    SyncRunOut,
)
from app.services.fx import sync_fx_rates
from app.services.moneyforward import (
    get_moneyforward_status,
    sync_moneyforward,
    trigger_moneyforward_refresh,
    upload_moneyforward_session,
)
from app.services.simplefin import claim_setup_token, get_simplefin_access_url, sync_simplefin

router = APIRouter(prefix="/api/sync", tags=["sync"])


@router.get("/status")
def sync_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    institutions = db.execute(select(Institution).order_by(Institution.region, Institution.name)).scalars().all()
    recent_runs = db.execute(select(SyncRun).order_by(desc(SyncRun.started_at)).limit(20)).scalars().all()

    mf_status: dict[str, Any]
    try:
        mf_status = get_moneyforward_status()
    except Exception as exc:
        mf_status = {"reachable": False, "error": str(exc)}

    return {
        "simplefin_configured": get_simplefin_access_url(db) is not None,
        "moneyforward_collector": mf_status,
        "institutions": [
            {
                "id": str(i.id),
                "provider": i.provider,
                "name": i.name,
                "region": i.region,
                "status": i.status,
                "last_synced_at": i.last_synced_at,
                "last_error": i.last_error,
            }
            for i in institutions
        ],
        "recent_runs": [SyncRunOut.model_validate(r) for r in recent_runs],
    }


@router.post("/fx", response_model=SyncRunOut)
def run_fx_sync(
    start_date: date | None = Query(default=None),
    db: Session = Depends(get_db),
) -> SyncRunOut:
    try:
        run = sync_fx_rates(db, start_date=start_date, trigger="manual")
        return SyncRunOut.model_validate(run)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Frankfurter FX error: {exc}") from exc


@router.post("/simplefin/claim")
def claim_simplefin(
    body: SimpleFINClaimRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    try:
        claim_setup_token(db, body.setup_token)
        return {"status": "configured"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"SimpleFIN claim failed: {exc}") from exc


@router.post("/simplefin", response_model=SyncRunOut)
def run_simplefin_sync(
    body: SimpleFINSyncRequest = SimpleFINSyncRequest(),
    db: Session = Depends(get_db),
) -> SyncRunOut:
    try:
        run = sync_simplefin(
            db,
            lookback_days=body.lookback_days,
            include_pending=body.include_pending,
            trigger="manual",
        )
        return SyncRunOut.model_validate(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"SimpleFIN API error: {exc}") from exc


@router.post("/moneyforward/session")
def push_moneyforward_session(body: MoneyForwardSessionUpload) -> dict[str, Any]:
    if not body.storage_state and not body.cookies:
        raise HTTPException(status_code=400, detail="Provide either storage_state or cookies")
    try:
        return upload_moneyforward_session(body)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"mf-collector unreachable: {exc}") from exc


@router.post("/moneyforward/refresh")
def run_moneyforward_refresh() -> dict[str, Any]:
    try:
        return trigger_moneyforward_refresh()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"mf-collector error: {exc}") from exc


@router.post("/moneyforward", response_model=SyncRunOut)
def run_moneyforward_sync(
    body: MoneyForwardSyncRequest = MoneyForwardSyncRequest(),
    db: Session = Depends(get_db),
) -> SyncRunOut:
    try:
        run = sync_moneyforward(
            db,
            months_back=body.months_back,
            trigger_refresh=body.trigger_refresh,
            trigger="manual",
        )
        return SyncRunOut.model_validate(run)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"mf-collector error: {exc}") from exc

