from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Account,
    BalanceSnapshot,
    Institution,
    Statement,
    SyncRun,
    Transaction,
    utcnow,
)
from app.schemas import NormalizedSyncPayload, NormalizedTransaction
from app.services.money import clean_merchant, compute_dedup_hash, normalize_description
from app.services.transfers import looks_like_cc_payment, pair_transfers


def _infer_tx_kind(tx: NormalizedTransaction, account: Account) -> tuple[str, bool]:
    if tx.kind is not None:
        excluded = tx.kind in ("transfer", "cc_payment")
        return tx.kind, excluded
    if tx.is_transfer:
        if account.account_type == "credit_card" or looks_like_cc_payment(tx.raw_description):
            return "cc_payment", True
        return "transfer", True
    if tx.amount_minor > 0:
        # Positive entry on a credit card is either a CC payment or a refund.
        if account.account_type == "credit_card" and looks_like_cc_payment(tx.raw_description):
            return "cc_payment", True
        return "income", False
    return "expense", False


def _find_matching_pending(
    db: Session,
    account_id: uuid.UUID,
    tx: NormalizedTransaction,
) -> Transaction | None:
    """Match an incoming posted transaction to an existing pending row on the same account."""
    if tx.status != "posted":
        return None
    min_date = tx.transacted_date - timedelta(days=5)
    max_date = tx.transacted_date + timedelta(days=5)
    pending_rows = db.execute(
        select(Transaction).where(
            Transaction.account_id == account_id,
            Transaction.status == "pending",
            Transaction.transacted_date >= min_date,
            Transaction.transacted_date <= max_date,
        )
    ).scalars().all()

    # First pass: exact amount match
    for row in pending_rows:
        if row.amount_minor == tx.amount_minor:
            return row

    # Second pass: same merchant + amount within 25% (e.g., restaurant tip added on settlement)
    norm_incoming = normalize_description(tx.merchant or tx.raw_description)
    for row in pending_rows:
        if row.amount_minor == 0:
            continue
        if (row.amount_minor < 0) != (tx.amount_minor < 0):
            continue
        norm_existing = normalize_description(row.merchant or row.raw_description)
        if norm_incoming and norm_existing and (norm_incoming in norm_existing or norm_existing in norm_incoming):
            diff_ratio = abs(tx.amount_minor - row.amount_minor) / abs(row.amount_minor)
            if diff_ratio <= 0.25:
                return row
    return None


def ingest_sync_payload(
    db: Session,
    payload: NormalizedSyncPayload,
    trigger: str = "manual",
) -> SyncRun:
    """Idempotently ingest a NormalizedSyncPayload into PostgreSQL."""
    run = SyncRun(provider=payload.provider, trigger=trigger, status="running")
    db.add(run)
    db.flush()

    now = utcnow()
    inst_map: dict[str, Institution] = {}
    acct_map: dict[str, Account] = {}

    # 1. Upsert institutions
    for n_inst in payload.institutions:
        inst = db.execute(
            select(Institution).where(
                Institution.provider == n_inst.provider,
                Institution.external_id == n_inst.external_id,
            )
        ).scalar_one_or_none()
        if inst is None:
            inst = Institution(
                provider=n_inst.provider,
                external_id=n_inst.external_id,
                name=n_inst.name,
                region=n_inst.region,
                status=n_inst.status,
                last_synced_at=now if n_inst.status == "ok" else None,
                last_error=n_inst.last_error,
            )
            db.add(inst)
            db.flush()
        else:
            inst.name = n_inst.name
            inst.status = n_inst.status
            inst.last_error = n_inst.last_error
            if n_inst.status == "ok":
                inst.last_synced_at = now
        inst_map[n_inst.external_id] = inst

    # 2. Upsert accounts (binding onto existing statement-created accounts via statement_key if present)
    from app.services.reconciliation import infer_statement_key

    for n_acct in payload.accounts:
        inst = inst_map.get(n_acct.institution_external_id)
        if inst is None:
            inst = db.execute(
                select(Institution).where(
                    Institution.provider == n_acct.provider,
                    Institution.external_id == n_acct.institution_external_id,
                )
            ).scalar_one_or_none()
        if inst is None:
            continue

        inferred_key = n_acct.statement_key or infer_statement_key(
            inst.name,
            n_acct.name,
            n_acct.currency,
            n_acct.account_type,
        )

        acct = db.execute(
            select(Account).where(
                Account.provider == n_acct.provider,
                Account.external_id == n_acct.external_id,
            )
        ).scalar_one_or_none()

        # If an account was already created from historical statements, bind this aggregator to it!
        if acct is None and inferred_key:
            stmt_acct = db.execute(
                select(Account).where(Account.statement_key == inferred_key)
            ).scalar_one_or_none()
            if stmt_acct is not None and stmt_acct.provider == "statement":
                stmt_acct.provider = n_acct.provider
                stmt_acct.external_id = n_acct.external_id
                stmt_acct.institution_id = inst.id
                stmt_acct.name = n_acct.name
                acct = stmt_acct

        if acct is None:
            # Avoid unique collision on statement_key if another account already claimed it
            claim_key = inferred_key
            if claim_key:
                taken = db.execute(select(Account).where(Account.statement_key == claim_key)).scalar_one_or_none()
                if taken is not None:
                    claim_key = None
            acct = Account(
                institution_id=inst.id,
                provider=n_acct.provider,
                external_id=n_acct.external_id,
                statement_key=claim_key,
                account_number_last4=n_acct.account_number_last4,
                name=n_acct.name,
                display_name=n_acct.name,
                account_type=n_acct.account_type,
                currency=n_acct.currency,
                default_spender="Me",
            )
            db.add(acct)
            db.flush()
        else:
            acct.name = n_acct.name
            acct.institution_id = inst.id
            if acct.statement_key is None and inferred_key:
                taken = db.execute(select(Account).where(Account.statement_key == inferred_key)).scalar_one_or_none()
                if taken is None:
                    acct.statement_key = inferred_key
        acct_map[n_acct.external_id] = acct
        run.accounts_updated += 1

    # Also allow transactions/balances to reference previously existing accounts for this provider
    if payload.provider in ("simplefin", "moneyforward", "manual"):
        for existing_acct in db.execute(
            select(Account).where(Account.provider == payload.provider)
        ).scalars().all():
            acct_map.setdefault(existing_acct.external_id, existing_acct)

    # 3. Upsert balance snapshots (bank accounts only: checking / savings; never overwrite authoritative statements)
    for n_bal in payload.balances:
        acct = acct_map.get(n_bal.account_external_id)
        if acct is None or acct.account_type == "credit_card":
            continue
        snap = db.execute(
            select(BalanceSnapshot).where(
                BalanceSnapshot.account_id == acct.id,
                BalanceSnapshot.as_of_date == n_bal.as_of_date,
            )
        ).scalar_one_or_none()
        if snap is None:
            db.add(
                BalanceSnapshot(
                    account_id=acct.id,
                    as_of_date=n_bal.as_of_date,
                    as_of_at=n_bal.as_of_at,
                    balance_minor=n_bal.balance_minor,
                    available_minor=n_bal.available_minor,
                    currency=n_bal.currency,
                    source=payload.provider,
                    sync_run_id=run.id,
                )
            )
        elif snap.source != "statement":
            snap.as_of_at = n_bal.as_of_at
            snap.balance_minor = n_bal.balance_minor
            snap.available_minor = n_bal.available_minor
            snap.source = payload.provider
            snap.sync_run_id = run.id

    # Pre-load verified statement periods per account so aggregators never pollute closed periods
    closed_periods: dict[uuid.UUID, list[tuple]] = {}
    for st in db.execute(select(Statement)).scalars().all():
        closed_periods.setdefault(st.account_id, []).append((st.period_start, st.period_end))

    # 4. Upsert transactions with multi-stage deduplication + closed-period protection
    is_aggregator = payload.provider in ("simplefin", "moneyforward")

    for n_tx in payload.transactions:
        acct = acct_map.get(n_tx.account_external_id)
        if acct is None:
            run.tx_skipped += 1
            continue

        merchant = clean_merchant(n_tx.merchant or n_tx.raw_description)
        dedup_hash = compute_dedup_hash(
            str(acct.id),
            n_tx.posted_date or n_tx.transacted_date,
            n_tx.amount_minor,
            n_tx.raw_description,
        )

        existing: Transaction | None = None

        # Stage A: Exact (account, provider, external_id) match
        if n_tx.external_id:
            existing = db.execute(
                select(Transaction).where(
                    Transaction.account_id == acct.id,
                    Transaction.provider == n_tx.provider,
                    Transaction.external_id == n_tx.external_id,
                )
            ).scalar_one_or_none()

        # Stage B: Pending -> Posted promotion
        if existing is None and n_tx.status == "posted":
            existing = _find_matching_pending(db, acct.id, n_tx)

        # Stage C: Fallback dedup_hash (Capital One rotated IDs, or CSV overlap)
        if existing is None:
            existing = db.execute(
                select(Transaction).where(
                    Transaction.account_id == acct.id,
                    Transaction.dedup_hash == dedup_hash,
                )
            ).scalars().first()

        if existing is not None:
            # Authoritative verified or superseded rows are immutable to aggregator re-syncs
            if existing.verification_status in ("verified", "superseded"):
                run.tx_skipped += 1
                continue

            changed = False
            # Promote pending -> posted or refresh rotating external_id
            if existing.status == "pending" and n_tx.status == "posted":
                existing.status = "posted"
                existing.posted_date = n_tx.posted_date or n_tx.transacted_date
                existing.amount_minor = n_tx.amount_minor
                existing.dedup_hash = dedup_hash
                changed = True
            if n_tx.external_id and existing.external_id != n_tx.external_id and existing.provider == n_tx.provider:
                existing.external_id = n_tx.external_id
                changed = True
            if existing.raw_description != n_tx.raw_description and n_tx.status == "posted":
                existing.raw_description = n_tx.raw_description
                changed = True
            if n_tx.is_transfer and existing.kind not in ("transfer", "cc_payment"):
                kind, excluded = _infer_tx_kind(n_tx, acct)
                existing.kind = kind
                existing.excluded_from_cashflow = excluded
                changed = True
            if changed:
                existing.raw_payload = n_tx.raw_payload
                existing.updated_at = now
                run.tx_updated += 1
            else:
                run.tx_skipped += 1
            continue

        # Closed-period guard: don't let aggregators re-insert provisional rows inside a verified statement period
        if is_aggregator:
            in_closed = any(
                p_start <= n_tx.transacted_date <= p_end
                for p_start, p_end in closed_periods.get(acct.id, [])
            )
            if in_closed:
                run.tx_skipped += 1
                continue

        # New transaction
        kind, excluded = _infer_tx_kind(n_tx, acct)

        db.add(
            Transaction(
                account_id=acct.id,
                provider=n_tx.provider,
                external_id=n_tx.external_id,
                dedup_hash=dedup_hash,
                transacted_date=n_tx.transacted_date,
                posted_date=n_tx.posted_date,
                amount_minor=n_tx.amount_minor,
                currency=n_tx.currency,
                raw_description=n_tx.raw_description,
                merchant=merchant,
                status=n_tx.status,
                verification_status="provisional" if is_aggregator else "verified",
                kind=kind,
                excluded_from_cashflow=excluded,
                raw_payload=n_tx.raw_payload,
            )
        )
        run.tx_inserted += 1

    db.flush()

    # 5. Pair cross-account transfers & credit card payments
    pair_transfers(db)

    # 6. Finalize sync run status
    if payload.needs_reauth:
        run.status = "needs_reauth"
    elif payload.errors:
        run.status = "partial" if (run.accounts_updated > 0 or run.tx_inserted > 0) else "failed"
    else:
        run.status = "success"

    if payload.errors:
        run.raw_errors = payload.errors
        run.error_summary = "; ".join(
            str(e.get("description") or e.get("message") or e) for e in payload.errors
        )[:1000]
    run.finished_at = utcnow()
    db.commit()
    return run
