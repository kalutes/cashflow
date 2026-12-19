from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import MonthlyCashflowResponse
from app.services.cashflow import compute_monthly_cashflow

router = APIRouter(prefix="/api/cashflow", tags=["cashflow"])


@router.get("/monthly", response_model=MonthlyCashflowResponse)
def monthly_cashflow(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    include_pending: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> MonthlyCashflowResponse:
    return compute_monthly_cashflow(
        db,
        start_date=start_date,
        end_date=end_date,
        include_pending=include_pending,
    )
