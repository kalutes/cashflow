from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Account, Transaction
from app.services.money import normalize_description

# Keywords hinting a bank withdrawal is a credit card payment (US + Japan)
_CC_PAYMENT_HINTS = (
    "capital one",
    "rakuten card",
    "rakuten",
    "楽天カード",
    "ラクテンカード",
    "三菱ufjニコス",
    "ufjニコス",
    "ミツビシufjニコス",
    "mufgカード",
    "mufg card",
    "paypayカード",
    "ペイペイカード",
    "カード引落",
    "カード引き落とし",
    "クレジット",
    "autopay",
    "card payment",
)

# Map bank-withdrawal description keywords to the statement_key of the tracked credit card they pay off.
# Japanese CC CSVs don't emit a positive "payment received" line, so these bank debits cannot be paired
# 1-to-1 and must be flagged as cc_payment / excluded_from_cashflow directly when the card is tracked.
_TRACKED_CC_DEBIT_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("rakuten-card", ("ラクテンカード", "楽天カード", "rakuten card")),
    ("mufg-card", ("ミツビシufjニコス", "三菱ufjニコス", "ufjニコス", "mufgカード", "mufg card")),
    ("capital-one-venture-x", ("capital one",)),
    ("capital-one-venture-one", ("capital one",)),
)


def looks_like_cc_payment(description: str) -> bool:
    norm = normalize_description(description)
    return any(normalize_description(hint) in norm for hint in _CC_PAYMENT_HINTS)


def _matches_tracked_cc_debit(description: str, tracked_cc_keys: set[str]) -> bool:
    norm = normalize_description(description)
    for stmt_key, hints in _TRACKED_CC_DEBIT_HINTS:
        if stmt_key in tracked_cc_keys and any(normalize_description(h) in norm for h in hints):
            return True
    return False


def pair_transfers(db: Session, window_days: int = 5) -> int:
    """Pair opposite-signed same-currency transactions across different accounts.

    Typical cases:
      - MUFG Bank (-¥82,400) <-> Rakuten Card (+¥82,400) -> kind='cc_payment'
      - First Tech (-$1,250.00) <-> Capital One (+$1,250.00) -> kind='cc_payment'
      - Checking (-$500) <-> Savings (+$500) -> kind='transfer'
    Returns the number of pairs linked.
    """
    accounts = {a.id: a for a in db.execute(select(Account)).scalars().all()}
    tracked_cc_keys = {
        a.statement_key
        for a in accounts.values()
        if a.account_type == "credit_card" and a.statement_key
    }

    unpaired_outflows = db.execute(
        select(Transaction)
        .where(
            Transaction.transfer_pair_id.is_(None),
            Transaction.amount_minor < 0,
            Transaction.status == "posted",
            Transaction.verification_status != "superseded",
        )
        .order_by(Transaction.transacted_date.asc())
    ).scalars().all()

    paired_count = 0
    for outflow in unpaired_outflows:
        if outflow.transfer_pair_id is not None:
            continue
        src_acct = accounts.get(outflow.account_id)
        if src_acct is None:
            continue

        min_date = outflow.transacted_date - timedelta(days=window_days)
        max_date = outflow.transacted_date + timedelta(days=window_days)

        candidates = db.execute(
            select(Transaction)
            .where(
                Transaction.transfer_pair_id.is_(None),
                Transaction.account_id != outflow.account_id,
                Transaction.currency == outflow.currency,
                Transaction.amount_minor == -outflow.amount_minor,
                Transaction.transacted_date >= min_date,
                Transaction.transacted_date <= max_date,
                Transaction.status == "posted",
                Transaction.verification_status != "superseded",
            )
            .order_by(Transaction.transacted_date.asc())
        ).scalars().all()

        if not candidates:
            # Unpaired bank auto-debit paying a tracked credit card (e.g., MUFG Bank -> Rakuten / MUFG Card)
            if (
                src_acct.account_type in ("checking", "savings")
                and (
                    _matches_tracked_cc_debit(outflow.raw_description, tracked_cc_keys)
                    or _matches_tracked_cc_debit(outflow.merchant, tracked_cc_keys)
                )
            ):
                if outflow.kind != "cc_payment" or not outflow.excluded_from_cashflow:
                    outflow.kind = "cc_payment"
                    outflow.excluded_from_cashflow = True
                    paired_count += 1
            continue

        # Prefer pairing with a credit card account if one matches, else closest date
        def score(tx: Transaction) -> tuple[int, int]:
            dst_acct = accounts.get(tx.account_id)
            is_cc_pair = 0 if (
                dst_acct is not None
                and ((src_acct.account_type != "credit_card") != (dst_acct.account_type != "credit_card"))
            ) else 1
            day_diff = abs((tx.transacted_date - outflow.transacted_date).days)
            return (is_cc_pair, day_diff)

        best = min(candidates, key=score)
        dst_acct = accounts.get(best.account_id)

        involves_cc = (
            src_acct.account_type == "credit_card"
            or (dst_acct is not None and dst_acct.account_type == "credit_card")
        )
        # Only auto-pair bank<->bank if one of them is already marked transfer or description hints it,
        # whereas bank<->credit_card exact amount match within 5 days is almost always a CC payment.
        if not involves_cc:
            if (
                outflow.kind != "transfer"
                and best.kind != "transfer"
                and not looks_like_cc_payment(outflow.raw_description)
                and "transfer" not in outflow.raw_description.lower()
                and "振替" not in outflow.raw_description
                and "振込" not in outflow.raw_description
            ):
                continue

        pair_kind = "cc_payment" if involves_cc else "transfer"
        outflow.transfer_pair_id = best.id
        best.transfer_pair_id = outflow.id
        outflow.kind = pair_kind
        best.kind = pair_kind
        outflow.excluded_from_cashflow = True
        best.excluded_from_cashflow = True
        paired_count += 1

    return paired_count
