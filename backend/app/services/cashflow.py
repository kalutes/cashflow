from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, joinedload

from app.models import Account, BalanceSnapshot, Transaction
from app.schemas import AccountOut, MonthlyCashflowResponse, MonthlyCashflowRow
from app.services.fx import FxLookupCache
from app.services.money import convert_minor_to_usd_and_jpy


def list_accounts_with_balances(db: Session, include_inactive: bool = False) -> list[AccountOut]:
    fx = FxLookupCache(db)
    spot_rate = fx.latest

    stmt = select(Account).options(joinedload(Account.institution)).order_by(Account.currency, Account.display_name)
    if not include_inactive:
        stmt = stmt.where(Account.is_active.is_(True))
    accounts = db.execute(stmt).scalars().all()

    raw_spender_rows = db.execute(
        select(Transaction.account_id, Transaction.raw_spender)
        .where(
            Transaction.raw_spender.is_not(None),
            Transaction.verification_status != "superseded",
        )
        .distinct()
    ).all()
    observed_by_acct: dict[Any, list[str]] = defaultdict(list)
    for acct_id, raw_sp in raw_spender_rows:
        if raw_sp and raw_sp.strip():
            observed_by_acct[acct_id].append(raw_sp.strip())
    for vals in observed_by_acct.values():
        vals.sort()

    results: list[AccountOut] = []
    for acct in accounts:
        latest_snap = None
        if acct.account_type != "credit_card":
            latest_snap = db.execute(
                select(BalanceSnapshot)
                .where(BalanceSnapshot.account_id == acct.id)
                .order_by(desc(BalanceSnapshot.as_of_date), desc(BalanceSnapshot.as_of_at))
                .limit(1)
            ).scalar_one_or_none()

        bal_minor = latest_snap.balance_minor if latest_snap else None
        bal_usd, bal_jpy = (
            convert_minor_to_usd_and_jpy(bal_minor, acct.currency, spot_rate)
            if bal_minor is not None
            else (None, None)
        )
        results.append(
            AccountOut(
                id=acct.id,
                institution_id=acct.institution_id,
                institution_name=acct.institution.name,
                institution_status=acct.institution.status,
                region=acct.institution.region,
                provider=acct.provider,
                statement_key=acct.statement_key,
                account_number_last4=acct.account_number_last4,
                name=acct.name,
                display_name=acct.display_name,
                account_type=acct.account_type,
                currency=acct.currency,
                default_spender=acct.default_spender,
                spender_aliases=dict(acct.spender_aliases or {}),
                observed_raw_spenders=observed_by_acct.get(acct.id, []),
                is_active=acct.is_active,
                latest_balance_minor=bal_minor,
                latest_balance_as_of=latest_snap.as_of_at if latest_snap else None,
                latest_balance_usd=bal_usd,
                latest_balance_jpy=bal_jpy,
            )
        )
    return results


def compute_monthly_cashflow(
    db: Session,
    start_date: date | None = None,
    end_date: date | None = None,
    include_pending: bool = False,
) -> MonthlyCashflowResponse:
    fx = FxLookupCache(db)

    stmt = select(Transaction).where(
        Transaction.excluded_from_cashflow.is_(False),
        Transaction.verification_status != "superseded",
    )
    if not include_pending:
        stmt = stmt.where(Transaction.status == "posted")
    if start_date:
        stmt = stmt.where(Transaction.transacted_date >= start_date)
    if end_date:
        stmt = stmt.where(Transaction.transacted_date <= end_date)
    stmt = stmt.order_by(Transaction.transacted_date.asc())

    txs = db.execute(stmt).scalars().all()

    # Key: (YYYY-MM, currency)
    buckets: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "income_minor": 0,
            "expense_minor": 0,
            "income_usd": Decimal("0.00"),
            "expense_usd": Decimal("0.00"),
            "income_jpy": Decimal("0"),
            "expense_jpy": Decimal("0"),
        }
    )

    for tx in txs:
        month_key = tx.transacted_date.strftime("%Y-%m")
        rate = fx.rate_on_or_before(tx.transacted_date)
        amt_usd, amt_jpy = convert_minor_to_usd_and_jpy(tx.amount_minor, tx.currency, rate)

        b = buckets[(month_key, tx.currency)]
        if tx.amount_minor >= 0:
            b["income_minor"] += tx.amount_minor
            if amt_usd is not None:
                b["income_usd"] += amt_usd
            if amt_jpy is not None:
                b["income_jpy"] += amt_jpy
        else:
            b["expense_minor"] += tx.amount_minor
            if amt_usd is not None:
                b["expense_usd"] += amt_usd
            if amt_jpy is not None:
                b["expense_jpy"] += amt_jpy

    rows: list[MonthlyCashflowRow] = []
    unified: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {
            "income_usd": Decimal("0.00"),
            "expense_usd": Decimal("0.00"),
            "income_jpy": Decimal("0"),
            "expense_jpy": Decimal("0"),
        }
    )

    for (month, currency), b in sorted(buckets.items()):
        rows.append(
            MonthlyCashflowRow(
                month=month,
                currency=currency,
                income_minor=b["income_minor"],
                expense_minor=b["expense_minor"],
                net_minor=b["income_minor"] + b["expense_minor"],
                income_usd=b["income_usd"],
                expense_usd=b["expense_usd"],
                net_usd=b["income_usd"] + b["expense_usd"],
                income_jpy=b["income_jpy"],
                expense_jpy=b["expense_jpy"],
                net_jpy=b["income_jpy"] + b["expense_jpy"],
            )
        )
        u = unified[month]
        u["income_usd"] += b["income_usd"]
        u["expense_usd"] += b["expense_usd"]
        u["income_jpy"] += b["income_jpy"]
        u["expense_jpy"] += b["expense_jpy"]

    by_month_unified = [
        {
            "month": m,
            "income_usd": u["income_usd"],
            "expense_usd": u["expense_usd"],
            "net_usd": u["income_usd"] + u["expense_usd"],
            "income_jpy": u["income_jpy"],
            "expense_jpy": u["expense_jpy"],
            "net_jpy": u["income_jpy"] + u["expense_jpy"],
        }
        for m, u in sorted(unified.items())
    ]

    return MonthlyCashflowResponse(
        months=rows,
        by_month_unified=by_month_unified,
        latest_usd_jpy_rate=fx.latest,
    )
