from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Currency = Literal["USD", "JPY"]
Provider = Literal["simplefin", "moneyforward", "statement", "manual"]
AccountType = Literal["checking", "savings", "credit_card", "cash"]
TxStatus = Literal["pending", "posted"]
TxKind = Literal["income", "expense", "transfer", "cc_payment"]
VerificationStatus = Literal["provisional", "verified", "superseded"]


# --- Internal Normalized Sync Contract ---


class NormalizedInstitution(BaseModel):
    provider: Literal["simplefin", "moneyforward", "statement", "manual"]
    external_id: str
    name: str
    region: Literal["US", "JP"]
    status: Literal["ok", "needs_reauth", "error"] = "ok"
    last_error: str | None = None


class NormalizedAccount(BaseModel):
    provider: Literal["simplefin", "moneyforward", "statement", "manual"]
    institution_external_id: str
    external_id: str
    name: str
    account_type: AccountType = "checking"
    currency: Currency
    statement_key: str | None = None
    account_number_last4: str | None = None


class NormalizedBalance(BaseModel):
    account_external_id: str
    as_of_date: date
    as_of_at: datetime
    balance_minor: int
    available_minor: int | None = None
    currency: Currency


class NormalizedTransaction(BaseModel):
    account_external_id: str
    provider: Provider
    external_id: str | None = None
    transacted_date: date
    posted_date: date | None = None
    amount_minor: int
    currency: Currency
    raw_description: str
    merchant: str | None = None
    status: TxStatus = "posted"
    kind: TxKind | None = None
    is_transfer: bool = False
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class NormalizedSyncPayload(BaseModel):
    provider: Literal["simplefin", "moneyforward", "manual"]
    institutions: list[NormalizedInstitution] = Field(default_factory=list)
    accounts: list[NormalizedAccount] = Field(default_factory=list)
    balances: list[NormalizedBalance] = Field(default_factory=list)
    transactions: list[NormalizedTransaction] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    needs_reauth: bool = False


# --- API Request / Response Models ---


class SimpleFINClaimRequest(BaseModel):
    setup_token: str = Field(..., min_length=10, description="Base64 Setup Token from SimpleFIN Bridge")


class SimpleFINSyncRequest(BaseModel):
    lookback_days: int = Field(default=45, ge=1, le=90)
    include_pending: bool = True


class MoneyForwardSyncRequest(BaseModel):
    months_back: int = Field(default=2, ge=1, le=12)
    trigger_refresh: bool = False


class MoneyForwardSessionUpload(BaseModel):
    """Accepts either Playwright storageState JSON or Cookie-Editor JSON array."""

    storage_state: dict[str, Any] | None = None
    cookies: list[dict[str, Any]] | None = None


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    institution_id: uuid.UUID
    institution_name: str
    institution_status: str
    region: str
    provider: str
    statement_key: str | None = None
    account_number_last4: str | None = None
    name: str
    display_name: str
    account_type: str
    currency: str
    default_spender: str | None = None
    spender_aliases: dict[str, str] = Field(default_factory=dict)
    observed_raw_spenders: list[str] = Field(default_factory=list)
    is_active: bool
    latest_balance_minor: int | None = None
    latest_balance_as_of: datetime | None = None
    latest_balance_usd: Decimal | None = None
    latest_balance_jpy: Decimal | None = None


class AccountPatch(BaseModel):
    display_name: str | None = None
    account_type: AccountType | None = None
    statement_key: str | None = None
    account_number_last4: str | None = None
    default_spender: str | None = None
    spender_aliases: dict[str, str] | None = None
    is_active: bool | None = None


class BalanceSnapshotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    as_of_date: date
    as_of_at: datetime
    balance_minor: int
    available_minor: int | None
    currency: str
    source: str


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    account_name: str
    provider: str
    transacted_date: date
    posted_date: date | None
    amount_minor: int
    currency: str
    amount_usd: Decimal | None = None
    amount_jpy: Decimal | None = None
    raw_description: str
    merchant: str
    status: str
    verification_status: str
    statement_id: uuid.UUID | None
    statement_archived_name: str | None = None
    statement_original_filename: str | None = None
    statement_period_start: date | None = None
    statement_period_end: date | None = None
    kind: str
    transfer_pair_id: uuid.UUID | None
    excluded_from_cashflow: bool
    spender: str | None = None
    raw_spender: str | None = None
    category_name: str | None = None
    category_group: str | None = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class StatementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    account_name: str
    file_sha256: str
    original_filename: str
    archived_path: str | None
    archived_name: str | None = None
    parser_name: str
    statement_date: date
    period_start: date
    period_end: date
    ending_balance_minor: int | None
    tx_total: int
    tx_matched: int
    tx_inserted: int
    tx_superseded: int
    imported_at: datetime


class StatementAccountImportResult(BaseModel):
    statement_id: uuid.UUID | None = None
    account_id: uuid.UUID
    account_name: str
    statement_key: str
    currency: str
    statement_date: date
    period_start: date
    period_end: date
    ending_balance_minor: int | None = None
    already_imported: bool = False
    tx_total: int = 0
    tx_matched: int = 0
    tx_inserted: int = 0
    tx_superseded: int = 0


class StatementFileImportResult(BaseModel):
    filename: str
    success: bool
    parser_name: str | None = None
    archived_path: str | None = None
    accounts: list[StatementAccountImportResult] = Field(default_factory=list)
    error: str | None = None


class BulkStatementImportResponse(BaseModel):
    total_files: int
    succeeded_files: int
    failed_files: int
    results: list[StatementFileImportResult]


class UnverifiedMonthGap(BaseModel):
    account_id: uuid.UUID
    account_name: str
    institution_name: str
    account_type: str
    currency: str
    month: str  # YYYY-MM
    earliest_date: date
    latest_date: date
    provisional_count: int
    verified_count: int
    is_current_month: bool
    status: Literal["needs_statement", "partial", "in_progress"]


class AccountCoverageSummary(BaseModel):
    account_id: uuid.UUID
    account_name: str
    institution_name: str
    account_type: str
    currency: str
    statement_count: int
    last_verified_date: date | None
    months_needing_statements: int
    provisional_tx_count: int
    verified_tx_count: int
    month_status: dict[str, str]


class MissingStatementsResponse(BaseModel):
    current_month: str
    all_months: list[str]
    action_needed: list[UnverifiedMonthGap]
    in_progress: list[UnverifiedMonthGap]
    accounts: list[AccountCoverageSummary]


class SyncRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: str
    trigger: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    accounts_updated: int
    tx_inserted: int
    tx_updated: int
    tx_skipped: int
    error_summary: str | None
    raw_errors: Any = None


class MonthlyCashflowRow(BaseModel):
    month: str  # YYYY-MM
    currency: str
    income_minor: int
    expense_minor: int
    net_minor: int
    income_usd: Decimal
    expense_usd: Decimal
    net_usd: Decimal
    income_jpy: Decimal
    expense_jpy: Decimal
    net_jpy: Decimal


class MonthlyCashflowResponse(BaseModel):
    months: list[MonthlyCashflowRow]
    by_month_unified: list[dict[str, Any]]
    latest_usd_jpy_rate: Decimal | None

