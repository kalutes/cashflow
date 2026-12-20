from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Account, BalanceSnapshot
from app.schemas import AccountOut, AccountPatch, BalanceSnapshotOut
from app.services.cashflow import list_accounts_with_balances

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


@router.get("", response_model=list[AccountOut])
def get_accounts(
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> list[AccountOut]:
    return list_accounts_with_balances(db, include_inactive=include_inactive)


@router.patch("/{account_id}", response_model=AccountOut)
def update_account(
    account_id: uuid.UUID,
    patch: AccountPatch,
    db: Session = Depends(get_db),
) -> AccountOut:
    acct = db.get(Account, account_id)
    if acct is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if patch.display_name is not None:
        acct.display_name = patch.display_name
    if patch.account_type is not None:
        acct.account_type = patch.account_type
    if patch.statement_key is not None:
        acct.statement_key = patch.statement_key
    if patch.account_number_last4 is not None:
        acct.account_number_last4 = patch.account_number_last4
    if "default_spender" in patch.model_fields_set:
        val = (patch.default_spender or "").strip()
        acct.default_spender = val or None
    if "spender_aliases" in patch.model_fields_set:
        cleaned = {
            k.strip(): v.strip()
            for k, v in (patch.spender_aliases or {}).items()
            if k.strip() and v.strip()
        }
        acct.spender_aliases = cleaned
    if patch.is_active is not None:
        acct.is_active = patch.is_active
    db.commit()

    for out in list_accounts_with_balances(db, include_inactive=True):
        if out.id == account_id:
            return out
    raise HTTPException(status_code=404, detail="Account not found")


@router.get("/{account_id}/balances", response_model=list[BalanceSnapshotOut])
def get_account_balances(
    account_id: uuid.UUID,
    limit: int = Query(default=90, ge=1, le=730),
    db: Session = Depends(get_db),
) -> list[BalanceSnapshotOut]:
    if db.get(Account, account_id) is None:
        raise HTTPException(status_code=404, detail="Account not found")
    rows = db.execute(
        select(BalanceSnapshot)
        .where(BalanceSnapshot.account_id == account_id)
        .order_by(desc(BalanceSnapshot.as_of_date))
        .limit(limit)
    ).scalars().all()
    return [BalanceSnapshotOut.model_validate(r) for r in rows]
