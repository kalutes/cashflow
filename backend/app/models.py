from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

JSONVariant = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Institution(Base):
    __tablename__ = "institutions"
    __table_args__ = (
        UniqueConstraint("provider", "external_id", name="uq_institutions_provider_ext"),
        CheckConstraint("provider IN ('simplefin', 'moneyforward', 'statement', 'manual')", name="ck_inst_provider"),
        CheckConstraint("region IN ('US', 'JP')", name="ck_inst_region"),
        CheckConstraint("status IN ('ok', 'needs_reauth', 'error')", name="ck_inst_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    region: Mapped[str] = mapped_column(String(4), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ok")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)

    accounts: Mapped[list[Account]] = relationship(back_populates="institution")


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("provider", "external_id", name="uq_accounts_provider_ext"),
        CheckConstraint("provider IN ('simplefin', 'moneyforward', 'statement', 'manual')", name="ck_acct_provider"),
        CheckConstraint("account_type IN ('checking', 'savings', 'credit_card', 'cash')", name="ck_acct_type"),
        CheckConstraint("currency IN ('USD', 'JPY')", name="ck_acct_currency"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    institution_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("institutions.id"), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    statement_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    account_number_last4: Mapped[str | None] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    account_type: Mapped[str] = mapped_column(String(32), nullable=False, default="checking")
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    default_spender: Mapped[str | None] = mapped_column(String(64))
    spender_aliases: Mapped[dict[str, str] | None] = mapped_column(JSONVariant)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    institution: Mapped[Institution] = relationship(back_populates="accounts")
    balances: Mapped[list[BalanceSnapshot]] = relationship(back_populates="account")
    statements: Mapped[list[Statement]] = relationship(back_populates="account")
    transactions: Mapped[list[Transaction]] = relationship(back_populates="account")


class SyncRun(Base):
    __tablename__ = "sync_runs"
    __table_args__ = (
        CheckConstraint("trigger IN ('scheduled', 'manual', 'statement_upload')", name="ck_sync_trigger"),
        CheckConstraint(
            "status IN ('running', 'success', 'partial', 'needs_reauth', 'failed')",
            name="ck_sync_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    trigger: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    accounts_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tx_inserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tx_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tx_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_summary: Mapped[str | None] = mapped_column(Text)
    raw_errors: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(JSONVariant)


class BalanceSnapshot(Base):
    __tablename__ = "balance_snapshots"
    __table_args__ = (
        UniqueConstraint("account_id", "as_of_date", name="uq_balance_acct_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("accounts.id"), nullable=False)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    as_of_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    balance_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    available_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("sync_runs.id"))

    account: Mapped[Account] = relationship(back_populates="balances")


class Statement(Base):
    """Authoritative PDF or official CSV statement archived and reconciled against provisional data."""

    __tablename__ = "statements"
    __table_args__ = (
        UniqueConstraint("account_id", "file_sha256", name="uq_statements_acct_sha256"),
        Index("idx_statements_acct_period", "account_id", "period_start", "period_end"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("accounts.id"), nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    archived_path: Mapped[str | None] = mapped_column(Text)
    parser_name: Mapped[str] = mapped_column(String(64), nullable=False)
    statement_date: Mapped[date] = mapped_column(Date, nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    ending_balance_minor: Mapped[int | None] = mapped_column(BigInteger)
    tx_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tx_matched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tx_inserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tx_superseded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    account: Mapped[Account] = relationship(back_populates="statements")


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('simplefin', 'moneyforward', 'statement', 'manual')",
            name="ck_tx_provider",
        ),
        CheckConstraint("currency IN ('USD', 'JPY')", name="ck_tx_currency"),
        CheckConstraint("status IN ('pending', 'posted')", name="ck_tx_status"),
        CheckConstraint("kind IN ('income', 'expense', 'transfer', 'cc_payment')", name="ck_tx_kind"),
        CheckConstraint(
            "verification_status IN ('provisional', 'verified', 'superseded')",
            name="ck_tx_verification_status",
        ),
        Index(
            "idx_tx_provider_ext_id",
            "account_id",
            "provider",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
            sqlite_where=text("external_id IS NOT NULL"),
        ),
        Index("idx_tx_account_date", "account_id", "transacted_date"),
        Index("idx_tx_dedup_hash", "account_id", "dedup_hash"),
        Index("idx_tx_acct_verif_date", "account_id", "verification_status", "transacted_date"),
        Index("idx_tx_acct_raw_spender", "account_id", "raw_spender"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("accounts.id"), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str | None] = mapped_column(Text)
    dedup_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    transacted_date: Mapped[date] = mapped_column(Date, nullable=False)
    posted_date: Mapped[date | None] = mapped_column(Date)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    raw_description: Mapped[str] = mapped_column(Text, nullable=False)
    merchant: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="posted")
    verification_status: Mapped[str] = mapped_column(String(16), nullable=False, default="provisional")
    statement_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("statements.id"))
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="expense")
    transfer_pair_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("transactions.id"))
    excluded_from_cashflow: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    raw_spender: Mapped[str | None] = mapped_column(String(64))
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False, default=dict)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    account: Mapped[Account] = relationship(back_populates="transactions")
    statement: Mapped[Statement | None] = relationship()


class FxRate(Base):
    __tablename__ = "fx_rates"

    rate_date: Mapped[date] = mapped_column(Date, primary_key=True)
    base_currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    quote_currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    rate: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="frankfurter")


class ConnectorState(Base):
    __tablename__ = "connector_state"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False, default=dict)
    cursor_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    group_name: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    rules: Mapped[list[CategoryRule]] = relationship(back_populates="category", cascade="all, delete-orphan")


class CategoryRule(Base):
    """Pattern-based merchant/description rule evaluated in ascending priority order."""

    __tablename__ = "category_rules"
    __table_args__ = (
        CheckConstraint("match_type IN ('exact', 'substring', 'regex')", name="ck_cat_rule_match_type"),
        CheckConstraint("direction IS NULL OR direction IN ('inflow', 'outflow')", name="ck_cat_rule_direction"),
        Index("idx_category_rules_priority", "priority", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    category_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("categories.id", ondelete="CASCADE"), nullable=False
    )
    match_type: Mapped[str] = mapped_column(String(16), nullable=False, default="substring")
    pattern: Mapped[str] = mapped_column(Text, nullable=False)
    account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("accounts.id", ondelete="CASCADE"))
    direction: Mapped[str | None] = mapped_column(String(16))
    min_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    max_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    category: Mapped[Category] = relationship(back_populates="rules")
    account: Mapped[Account | None] = relationship()


class TransactionCategoryOverride(Base):
    """Sparse per-transaction category override that never mutates the core transactions table."""

    __tablename__ = "transaction_category_overrides"

    transaction_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("transactions.id", ondelete="CASCADE"), primary_key=True
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("categories.id", ondelete="CASCADE"), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    category: Mapped[Category] = relationship()

