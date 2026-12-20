from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.models import Category, CategoryRule, Transaction, TransactionCategoryOverride
from app.services.cashflow import compute_monthly_cashflow, list_accounts_with_balances
from app.services.categorization import CategoryResolver, resolve_account_by_ref
from app.services.fx import FxLookupCache
from app.services.money import convert_minor_to_usd_and_jpy, normalize_description
from app.services.reconciliation import compute_missing_statements
from app.services.spenders import resolve_tx_spender

DisplayCurrency = Literal["JPY", "USD"]

_TRAILING_MONTH_RE = re.compile(r"\s*(?:\d{4}[/-])?\d{1,2}月分?\s*$")


def _today_local() -> date:
    return datetime.now(ZoneInfo(settings.sync_timezone)).date()


def _to_currency_amount(tx: Transaction, currency: DisplayCurrency, fx: FxLookupCache) -> Decimal:
    rate = fx.rate_on_or_before(tx.transacted_date)
    usd, jpy = convert_minor_to_usd_and_jpy(tx.amount_minor, tx.currency, rate)
    val = jpy if currency == "JPY" else usd
    if val is not None:
        return val
    if tx.currency == currency:
        return Decimal(tx.amount_minor) / (Decimal("100") if currency == "USD" else Decimal("1"))
    return Decimal("0")


def _round_money(val: Decimal, currency: DisplayCurrency) -> float:
    return float(round(val, 0 if currency == "JPY" else 2))


def get_financial_overview(db: Session, currency: DisplayCurrency = "JPY") -> dict[str, Any]:
    accounts = list_accounts_with_balances(db)
    cashflow = compute_monthly_cashflow(db)
    missing = compute_missing_statements(db)

    bank_accounts = []
    total_cash = Decimal("0")
    for a in accounts:
        if a.account_type == "credit_card":
            continue
        conv = a.latest_balance_jpy if currency == "JPY" else a.latest_balance_usd
        if conv is not None:
            total_cash += conv
        bank_accounts.append(
            {
                "id": str(a.id),
                "name": a.display_name,
                "account_type": a.account_type,
                "currency": a.currency,
                "balance_native": float(
                    Decimal(a.latest_balance_minor) / (Decimal("100") if a.currency == "USD" else Decimal("1"))
                )
                if a.latest_balance_minor is not None
                else None,
                "balance_converted": _round_money(conv, currency) if conv is not None else None,
                "as_of": a.latest_balance_as_of.isoformat() if a.latest_balance_as_of else None,
            }
        )

    unified = cashflow.by_month_unified
    recent_months = [
        {
            "month": m["month"],
            "income": _round_money(m["income_jpy"] if currency == "JPY" else m["income_usd"], currency),
            "expense": _round_money(m["expense_jpy"] if currency == "JPY" else m["expense_usd"], currency),
            "net": _round_money(m["net_jpy"] if currency == "JPY" else m["net_usd"], currency),
        }
        for m in reversed(unified[-3:])
    ]

    # Categorization coverage
    resolver = CategoryResolver(db)
    active_txs = db.execute(
        select(Transaction).where(
            Transaction.verification_status != "superseded",
            Transaction.excluded_from_cashflow.is_(False),
            Transaction.status == "posted",
        )
    ).scalars().all()
    categorized_count = sum(1 for tx in active_txs if resolver.resolve(tx) is not None)

    return {
        "as_of_date": _today_local().isoformat(),
        "display_currency": currency,
        "latest_usd_jpy_rate": float(cashflow.latest_usd_jpy_rate) if cashflow.latest_usd_jpy_rate else None,
        "total_bank_cash": _round_money(total_cash, currency),
        "bank_accounts": bank_accounts,
        "all_accounts": [
            {
                "id": str(a.id),
                "name": a.display_name,
                "account_type": a.account_type,
                "currency": a.currency,
                "provider": a.provider,
                "statement_key": a.statement_key,
                "default_spender": a.default_spender,
                "spender_aliases": a.spender_aliases,
                "observed_raw_spenders": a.observed_raw_spenders,
            }
            for a in accounts
        ],
        "recent_monthly_cashflow": recent_months,
        "statement_coverage": {
            "current_month": missing.current_month,
            "missing_or_partial_months": len(missing.action_needed),
            "accounts_needing_statements": [
                {
                    "account": a.account_name,
                    "months_needed": a.months_needing_statements,
                    "last_verified_date": a.last_verified_date.isoformat() if a.last_verified_date else None,
                }
                for a in missing.accounts
                if a.months_needing_statements > 0
            ],
        },
        "categorization": {
            "total_transactions": len(active_txs),
            "categorized_transactions": categorized_count,
            "uncategorized_transactions": len(active_txs) - categorized_count,
            "categorized_pct": round((categorized_count / len(active_txs)) * 100, 1) if active_txs else 100.0,
            "categories_count": int(db.execute(select(func.count(Category.id))).scalar_one()),
            "rules_count": int(db.execute(select(func.count(CategoryRule.id))).scalar_one()),
            "overrides_count": int(
                db.execute(select(func.count(TransactionCategoryOverride.transaction_id))).scalar_one()
            ),
        },
    }


def get_monthly_cashflow_report(
    db: Session,
    months: int = 12,
    currency: DisplayCurrency = "JPY",
    group_by_category: bool = False,
) -> dict[str, Any]:
    cashflow = compute_monthly_cashflow(db)
    unified_slice = list(reversed(cashflow.by_month_unified[-max(1, min(months, 60)) :]))
    target_months = {m["month"] for m in unified_slice}

    by_month_cat: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    if group_by_category and target_months:
        resolver = CategoryResolver(db)
        fx = FxLookupCache(db)
        min_month = min(target_months)
        min_y, min_m = (int(p) for p in min_month.split("-"))
        txs = db.execute(
            select(Transaction).where(
                Transaction.excluded_from_cashflow.is_(False),
                Transaction.verification_status != "superseded",
                Transaction.status == "posted",
                Transaction.transacted_date >= date(min_y, min_m, 1),
            )
        ).scalars().all()
        for tx in txs:
            ym = tx.transacted_date.strftime("%Y-%m")
            if ym not in target_months:
                continue
            res = resolver.resolve(tx)
            cat_label = res.name if res else "Uncategorized"
            by_month_cat[ym][cat_label] += _to_currency_amount(tx, currency, fx)

    rows = []
    for m in unified_slice:
        row: dict[str, Any] = {
            "month": m["month"],
            "income": _round_money(m["income_jpy"] if currency == "JPY" else m["income_usd"], currency),
            "expense": _round_money(m["expense_jpy"] if currency == "JPY" else m["expense_usd"], currency),
            "net": _round_money(m["net_jpy"] if currency == "JPY" else m["net_usd"], currency),
        }
        if group_by_category:
            cats = by_month_cat.get(m["month"], {})
            row["by_category"] = {
                k: _round_money(v, currency)
                for k, v in sorted(cats.items(), key=lambda kv: kv[1])
            }
        rows.append(row)

    return {
        "display_currency": currency,
        "latest_usd_jpy_rate": float(cashflow.latest_usd_jpy_rate) if cashflow.latest_usd_jpy_rate else None,
        "months": rows,
    }


def _matches_spender_filter(tx: Transaction, spender_filter: str | None) -> bool:
    if not spender_filter:
        return True
    resolved = resolve_tx_spender(tx)
    if spender_filter == "__untagged__" or spender_filter == "untagged":
        return resolved is None
    return (resolved or "").lower() == spender_filter


def get_spending_breakdown(
    db: Session,
    start_date: date,
    end_date: date,
    group_by: Literal["category", "group", "merchant", "account", "spender"] = "category",
    currency: DisplayCurrency = "JPY",
    direction: Literal["outflow", "inflow", "all"] = "outflow",
    spender: str | None = None,
    include_transfers: bool = False,
    limit: int = 30,
) -> dict[str, Any]:
    resolver = CategoryResolver(db)
    fx = FxLookupCache(db)

    stmt = (
        select(Transaction)
        .options(joinedload(Transaction.account))
        .where(
            Transaction.verification_status != "superseded",
            Transaction.status == "posted",
            Transaction.transacted_date >= start_date,
            Transaction.transacted_date <= end_date,
        )
    )
    if not include_transfers:
        stmt = stmt.where(Transaction.excluded_from_cashflow.is_(False))
    if direction == "outflow":
        stmt = stmt.where(Transaction.amount_minor < 0)
    elif direction == "inflow":
        stmt = stmt.where(Transaction.amount_minor > 0)

    spender_filter = spender.strip().lower() if spender and spender.strip() else None
    txs = [tx for tx in db.execute(stmt).scalars().all() if _matches_spender_filter(tx, spender_filter)]

    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": Decimal("0"), "count": 0, "group": None}
    )
    grand_total = Decimal("0")

    for tx in txs:
        amt = _to_currency_amount(tx, currency, fx)
        grand_total += amt
        res = resolver.resolve(tx)
        if group_by == "category":
            key = res.name if res else "Uncategorized"
            grp = res.group_name if res else None
        elif group_by == "group":
            key = (res.group_name or res.name) if res else "Uncategorized"
            grp = None
        elif group_by == "merchant":
            key = tx.merchant
            grp = res.name if res else "Uncategorized"
        elif group_by == "spender":
            key = resolve_tx_spender(tx) or "Untagged"
            grp = None
        else:
            key = tx.account.display_name
            grp = tx.account.currency

        b = buckets[key]
        b["total"] += amt
        b["count"] += 1
        if grp is not None:
            b["group"] = grp

    denom = abs(grand_total) if grand_total != 0 else Decimal("1")
    items = sorted(buckets.items(), key=lambda kv: abs(kv[1]["total"]), reverse=True)
    breakdown = [
        {
            "label": label,
            "meta": b["group"],
            "total": _round_money(b["total"], currency),
            "count": b["count"],
            "avg": _round_money(b["total"] / Decimal(b["count"]), currency),
            "share_pct": round(float((abs(b["total"]) / denom) * Decimal("100")), 1),
        }
        for label, b in items[: max(1, min(limit, 100))]
    ]

    return {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "group_by": group_by,
        "direction": direction,
        "display_currency": currency,
        "transaction_count": len(txs),
        "grand_total": _round_money(grand_total, currency),
        "breakdown": breakdown,
    }


def compare_periods(
    db: Session,
    period_a_start: date,
    period_a_end: date,
    period_b_start: date,
    period_b_end: date,
    currency: DisplayCurrency = "JPY",
    spender: str | None = None,
    include_transfers: bool = False,
) -> dict[str, Any]:
    resolver = CategoryResolver(db)
    fx = FxLookupCache(db)
    spender_filter = spender.strip().lower() if spender and spender.strip() else None

    def _summarize(s: date, e: date) -> dict[str, Any]:
        stmt = (
            select(Transaction)
            .options(joinedload(Transaction.account))
            .where(
                Transaction.verification_status != "superseded",
                Transaction.status == "posted",
                Transaction.transacted_date >= s,
                Transaction.transacted_date <= e,
            )
        )
        if not include_transfers:
            stmt = stmt.where(Transaction.excluded_from_cashflow.is_(False))
        txs = [tx for tx in db.execute(stmt).scalars().all() if _matches_spender_filter(tx, spender_filter)]

        income = Decimal("0")
        expense = Decimal("0")
        by_cat: dict[str, Decimal] = defaultdict(Decimal)
        by_merchant: dict[str, Decimal] = defaultdict(Decimal)

        for tx in txs:
            amt = _to_currency_amount(tx, currency, fx)
            if tx.amount_minor >= 0:
                income += amt
            else:
                expense += amt
                res = resolver.resolve(tx)
                by_cat[res.name if res else "Uncategorized"] += abs(amt)
                by_merchant[tx.merchant] += abs(amt)

        return {
            "count": len(txs),
            "income": income,
            "expense": expense,
            "net": income + expense,
            "by_cat": by_cat,
            "by_merchant": by_merchant,
        }

    a = _summarize(period_a_start, period_a_end)
    b = _summarize(period_b_start, period_b_end)

    def _deltas(map_a: dict[str, Decimal], map_b: dict[str, Decimal], top_n: int) -> list[dict[str, Any]]:
        keys = set(map_a) | set(map_b)
        rows = []
        for k in keys:
            va = map_a.get(k, Decimal("0"))
            vb = map_b.get(k, Decimal("0"))
            diff = vb - va
            rows.append(
                {
                    "label": k,
                    "period_a": _round_money(va, currency),
                    "period_b": _round_money(vb, currency),
                    "delta": _round_money(diff, currency),
                    "pct_change": round(float((diff / va) * Decimal("100")), 1) if va != 0 else None,
                }
            )
        rows.sort(key=lambda r: abs(r["delta"]), reverse=True)
        return rows[:top_n]

    return {
        "display_currency": currency,
        "period_a": {
            "start": period_a_start.isoformat(),
            "end": period_a_end.isoformat(),
            "transaction_count": a["count"],
            "income": _round_money(a["income"], currency),
            "expense": _round_money(a["expense"], currency),
            "net": _round_money(a["net"], currency),
        },
        "period_b": {
            "start": period_b_start.isoformat(),
            "end": period_b_end.isoformat(),
            "transaction_count": b["count"],
            "income": _round_money(b["income"], currency),
            "expense": _round_money(b["expense"], currency),
            "net": _round_money(b["net"], currency),
        },
        "summary_delta_b_minus_a": {
            "income": _round_money(b["income"] - a["income"], currency),
            "expense": _round_money(b["expense"] - a["expense"], currency),
            "net": _round_money(b["net"] - a["net"], currency),
        },
        "top_expense_category_changes": _deltas(a["by_cat"], b["by_cat"], 15),
        "top_expense_merchant_changes": _deltas(a["by_merchant"], b["by_merchant"], 15),
    }


def detect_recurring_charges(
    db: Session,
    months: int = 6,
    currency: DisplayCurrency = "JPY",
    min_occurrences: int = 2,
) -> dict[str, Any]:
    resolver = CategoryResolver(db)
    fx = FxLookupCache(db)
    today = _today_local()
    start_date = today - timedelta(days=max(1, min(months, 36)) * 31)

    txs = db.execute(
        select(Transaction)
        .options(joinedload(Transaction.account))
        .where(
            Transaction.verification_status != "superseded",
            Transaction.status == "posted",
            Transaction.excluded_from_cashflow.is_(False),
            Transaction.amount_minor < 0,
            Transaction.transacted_date >= start_date,
        )
        .order_by(Transaction.transacted_date.asc())
    ).scalars().all()

    grouped: dict[str, list[Transaction]] = defaultdict(list)
    for tx in txs:
        base_key = _TRAILING_MONTH_RE.sub("", normalize_description(tx.merchant)).strip()
        if not base_key:
            continue
        grouped[base_key].append(tx)

    recurring: list[dict[str, Any]] = []
    for _key, items in grouped.items():
        distinct_months = {t.transacted_date.strftime("%Y-%m") for t in items}
        if len(items) < min_occurrences or len(distinct_months) < 2:
            continue

        # Sort by date and compute gaps between consecutive charges
        items_sorted = sorted(items, key=lambda t: t.transacted_date)
        gaps = [
            (items_sorted[i].transacted_date - items_sorted[i - 1].transacted_date).days
            for i in range(1, len(items_sorted))
        ]
        avg_gap = sum(gaps) / len(gaps) if gaps else 0.0

        # Filter out high-frequency everyday stores (e.g. convenience stores hit every 2-3 days)
        if avg_gap < 10.0:
            continue

        amounts = [abs(_to_currency_amount(t, currency, fx)) for t in items_sorted]
        avg_amt = sum(amounts, Decimal("0")) / Decimal(len(amounts))
        min_amt = min(amounts)
        max_amt = max(amounts)
        latest_amt = amounts[-1]
        earliest_amt = amounts[0]

        if 25 <= avg_gap <= 36:
            cadence = "monthly"
        elif 12 <= avg_gap <= 17:
            cadence = "biweekly"
        elif 80 <= avg_gap <= 100:
            cadence = "quarterly"
        elif 340 <= avg_gap <= 390:
            cadence = "annual"
        else:
            cadence = "periodic"

        # Prefer recurring signals: consistent amount (<= 25% spread) OR regular monthly/quarterly cadence
        spread_ratio = float((max_amt - min_amt) / avg_amt) if avg_amt > 0 else 1.0
        if cadence == "periodic" and spread_ratio > 0.25:
            continue

        display_name = Counter(t.merchant for t in items_sorted).most_common(1)[0][0]
        res = resolver.resolve(items_sorted[-1])
        recurring.append(
            {
                "merchant": display_name,
                "category": res.name if res else "Uncategorized",
                "account": items_sorted[-1].account.display_name,
                "cadence": cadence,
                "occurrences": len(items_sorted),
                "distinct_months": len(distinct_months),
                "avg_interval_days": round(avg_gap, 1),
                "avg_amount": _round_money(avg_amt, currency),
                "latest_amount": _round_money(latest_amt, currency),
                "amount_change_since_first": _round_money(latest_amt - earliest_amt, currency),
                "is_fixed_amount": spread_ratio <= 0.05,
                "first_date": items_sorted[0].transacted_date.isoformat(),
                "last_date": items_sorted[-1].transacted_date.isoformat(),
            }
        )

    recurring.sort(key=lambda r: (-r["distinct_months"], -r["avg_amount"]))
    return {
        "lookback_months": months,
        "display_currency": currency,
        "recurring_count": len(recurring),
        "estimated_monthly_total": round(
            sum(
                r["avg_amount"]
                for r in recurring
                if r["cadence"] == "monthly"
            ),
            0 if currency == "JPY" else 2,
        ),
        "charges": recurring[:60],
    }


def search_transactions_rich(
    db: Session,
    start_date: date | None = None,
    end_date: date | None = None,
    account: str | None = None,
    category: str | None = None,
    spender: str | None = None,
    uncategorized_only: bool = False,
    query: str | None = None,
    min_amount: float | None = None,
    max_amount: float | None = None,
    currency: DisplayCurrency = "JPY",
    include_transfers: bool = False,
    include_pending: bool = True,
    limit: int = 100,
) -> dict[str, Any]:
    resolver = CategoryResolver(db)
    fx = FxLookupCache(db)

    stmt = (
        select(Transaction)
        .options(joinedload(Transaction.account))
        .where(Transaction.verification_status != "superseded")
        .order_by(desc(Transaction.transacted_date), desc(Transaction.first_seen_at))
    )
    if account:
        acct_obj = resolve_account_by_ref(db, account)
        stmt = stmt.where(Transaction.account_id == acct_obj.id)
    if start_date:
        stmt = stmt.where(Transaction.transacted_date >= start_date)
    if end_date:
        stmt = stmt.where(Transaction.transacted_date <= end_date)
    if not include_transfers:
        stmt = stmt.where(Transaction.excluded_from_cashflow.is_(False))
    if not include_pending:
        stmt = stmt.where(Transaction.status == "posted")
    if query:
        like = f"%{query.strip()}%"
        stmt = stmt.where(Transaction.merchant.ilike(like) | Transaction.raw_description.ilike(like))

    rows = db.execute(stmt).scalars().all()
    cat_filter = category.strip().lower() if category and category.strip() else None
    spender_filter = spender.strip().lower() if spender and spender.strip() else None
    max_results = max(1, min(limit, 500))

    matched: list[dict[str, Any]] = []
    total_matching = 0
    total_converted = Decimal("0")

    for tx in rows:
        if not _matches_spender_filter(tx, spender_filter):
            continue
        res = resolver.resolve(tx)
        if uncategorized_only and res is not None:
            continue
        if cat_filter:
            if res is None:
                continue
            if res.name.lower() != cat_filter and (res.group_name or "").lower() != cat_filter:
                continue

        conv = _to_currency_amount(tx, currency, fx)
        abs_conv = abs(float(conv))
        if min_amount is not None and abs_conv < min_amount:
            continue
        if max_amount is not None and abs_conv > max_amount:
            continue

        total_matching += 1
        total_converted += conv
        if len(matched) < max_results:
            native_major = (
                Decimal(tx.amount_minor) / Decimal("100")
                if tx.currency == "USD"
                else Decimal(tx.amount_minor)
            )
            matched.append(
                {
                    "id": str(tx.id),
                    "date": tx.transacted_date.isoformat(),
                    "account": tx.account.display_name,
                    "spender": resolve_tx_spender(tx),
                    "merchant": tx.merchant,
                    "raw_description": tx.raw_description,
                    "amount_native": float(native_major),
                    "currency": tx.currency,
                    "amount_converted": _round_money(conv, currency),
                    "kind": tx.kind,
                    "status": tx.status,
                    "verification_status": tx.verification_status,
                    "excluded_from_cashflow": tx.excluded_from_cashflow,
                    "category": res.name if res else None,
                    "category_group": res.group_name if res else None,
                    "category_source": res.source if res else None,
                }
            )

    return {
        "display_currency": currency,
        "total_matching": total_matching,
        "returned": len(matched),
        "sum_converted": _round_money(total_converted, currency),
        "transactions": matched,
    }
