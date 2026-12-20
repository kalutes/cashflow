from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, joinedload

from app.db import get_db
from app.models import Transaction
from app.routers.statements import _format_archived_name
from app.schemas import TransactionOut
from app.services.categorization import CategoryResolver, ResolvedCategory
from app.services.fx import FxLookupCache
from app.services.money import convert_minor_to_usd_and_jpy
from app.services.spenders import resolve_tx_spender

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


def _to_tx_out(tx: Transaction, fx: FxLookupCache, resolved_cat: ResolvedCategory | None) -> TransactionOut:
    rate = fx.rate_on_or_before(tx.transacted_date)
    usd, jpy = convert_minor_to_usd_and_jpy(tx.amount_minor, tx.currency, rate)
    st = tx.statement
    return TransactionOut(
        id=tx.id,
        account_id=tx.account_id,
        account_name=tx.account.display_name,
        provider=tx.provider,
        transacted_date=tx.transacted_date,
        posted_date=tx.posted_date,
        amount_minor=tx.amount_minor,
        currency=tx.currency,
        amount_usd=usd,
        amount_jpy=jpy,
        raw_description=tx.raw_description,
        merchant=tx.merchant,
        status=tx.status,
        verification_status=tx.verification_status,
        statement_id=tx.statement_id,
        statement_archived_name=_format_archived_name(st.archived_path) if st else None,
        statement_original_filename=st.original_filename if st else None,
        statement_period_start=st.period_start if st else None,
        statement_period_end=st.period_end if st else None,
        kind=tx.kind,
        transfer_pair_id=tx.transfer_pair_id,
        excluded_from_cashflow=tx.excluded_from_cashflow,
        spender=resolve_tx_spender(tx),
        raw_spender=tx.raw_spender,
        category_name=resolved_cat.name if resolved_cat else None,
        category_group=resolved_cat.group_name if resolved_cat else None,
        raw_payload=tx.raw_payload or {},
    )


@router.get("", response_model=list[TransactionOut])
def list_transactions(
    account_id: uuid.UUID | None = Query(default=None),
    currency: str | None = Query(default=None),
    verification_status: str | None = Query(default=None, description="provisional | verified | superseded"),
    include_superseded: bool = Query(default=False),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    include_excluded: bool = Query(default=True),
    spender: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[TransactionOut]:
    fx = FxLookupCache(db)
    resolver = CategoryResolver(db)
    stmt = (
        select(Transaction)
        .options(joinedload(Transaction.account), joinedload(Transaction.statement))
        .order_by(desc(Transaction.transacted_date), desc(Transaction.first_seen_at))
    )
    if account_id:
        stmt = stmt.where(Transaction.account_id == account_id)
    if currency:
        stmt = stmt.where(Transaction.currency == currency.upper())
    if verification_status:
        stmt = stmt.where(Transaction.verification_status == verification_status)
    elif not include_superseded:
        stmt = stmt.where(Transaction.verification_status != "superseded")
    if start_date:
        stmt = stmt.where(Transaction.transacted_date >= start_date)
    if end_date:
        stmt = stmt.where(Transaction.transacted_date <= end_date)
    if not include_excluded:
        stmt = stmt.where(Transaction.excluded_from_cashflow.is_(False))
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(
            Transaction.merchant.ilike(pattern) | Transaction.raw_description.ilike(pattern)
        )

    spender_filter = spender.strip() if spender and spender.strip() else None
    if spender_filter:
        all_rows = db.execute(stmt).scalars().all()
        target_lower = spender_filter.lower()
        filtered = [
            r
            for r in all_rows
            if (
                resolve_tx_spender(r) is None
                if target_lower == "__untagged__"
                else (resolve_tx_spender(r) or "").lower() == target_lower
            )
        ]
        rows = filtered[offset : offset + limit]
    else:
        rows = db.execute(stmt.offset(offset).limit(limit)).scalars().all()
    return [_to_tx_out(r, fx, resolver.resolve(r)) for r in rows]
