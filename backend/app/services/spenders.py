from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import Account, ConnectorState, Transaction, utcnow

logger = logging.getLogger(__name__)

_SPENDER_SEED_KEY = "spender_defaults_v1"


def extract_raw_spender_from_payload(raw_payload: dict[str, Any] | None) -> str | None:
    """Extract the raw cardholder tag from a statement transaction's raw_payload, if present."""
    if not isinstance(raw_payload, dict):
        return None

    for key in ("authorized_user", "user"):
        val = raw_payload.get(key)
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned and cleaned != "Primary":
                return cleaned
    return None


def resolve_tx_spender(tx: Transaction, account: Account | None = None) -> str | None:
    """Resolve the display spender for a transaction using account aliases and default_spender."""
    acct = account or tx.account
    raw = (tx.raw_spender or "").strip()
    if raw:
        aliases = (acct.spender_aliases or {}) if acct is not None else {}
        mapped = aliases.get(raw)
        if isinstance(mapped, str) and mapped.strip():
            return mapped.strip()
        return raw
    if acct is not None and acct.default_spender and acct.default_spender.strip():
        return acct.default_spender.strip()
    return None


def ensure_spender_schema_and_backfill(engine: Engine, db: Session) -> None:
    """Idempotently add spender columns on existing DBs, backfill raw_spender, and seed solo defaults once."""
    insp = inspect(engine)
    dialect = engine.dialect.name
    json_type = "JSONB" if dialect == "postgresql" else "JSON"

    with engine.begin() as conn:
        if insp.has_table("accounts"):
            acct_cols = {c["name"] for c in insp.get_columns("accounts")}
            if "default_spender" not in acct_cols:
                conn.execute(text("ALTER TABLE accounts ADD COLUMN default_spender VARCHAR(64)"))
            if "spender_aliases" not in acct_cols:
                conn.execute(text(f"ALTER TABLE accounts ADD COLUMN spender_aliases {json_type}"))
        if insp.has_table("transactions"):
            tx_cols = {c["name"] for c in insp.get_columns("transactions")}
            if "raw_spender" not in tx_cols:
                conn.execute(text("ALTER TABLE transactions ADD COLUMN raw_spender VARCHAR(64)"))
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_tx_acct_raw_spender "
                    "ON transactions (account_id, raw_spender)"
                )
            )

    # Backfill raw_spender from existing raw_payload JSON on verified rows
    txs_without_raw = db.execute(
        select(Transaction).where(
            Transaction.raw_spender.is_(None),
            Transaction.verification_status != "superseded",
        )
    ).scalars().all()

    backfilled = 0
    for tx in txs_without_raw:
        extracted = extract_raw_spender_from_payload(tx.raw_payload)
        if extracted:
            tx.raw_spender = extracted
            backfilled += 1
    if backfilled:
        db.flush()
        logger.info("Backfilled raw_spender on %d existing transactions", backfilled)

    # One-time default_spender='Me' seed for single-user accounts (never overwrites subsequent user edits)
    seed_state = db.get(ConnectorState, _SPENDER_SEED_KEY)
    if seed_state is None:
        accounts = db.execute(select(Account)).scalars().all()
        seeded_accts = 0
        for acct in accounts:
            if acct.default_spender is not None:
                continue
            distinct_raw = db.execute(
                select(Transaction.raw_spender)
                .where(
                    Transaction.account_id == acct.id,
                    Transaction.raw_spender.is_not(None),
                    Transaction.verification_status != "superseded",
                )
                .distinct()
            ).scalars().all()
            if len(distinct_raw) < 2:
                acct.default_spender = "Me"
                seeded_accts += 1
        db.add(
            ConnectorState(
                provider=_SPENDER_SEED_KEY,
                config_json={"seeded_accounts": seeded_accts},
                cursor_json={},
                updated_at=utcnow(),
            )
        )
        db.commit()
        if seeded_accts:
            logger.info("Seeded default_spender='Me' on %d single-user accounts", seeded_accts)
    elif backfilled:
        db.commit()
