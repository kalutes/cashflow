from __future__ import annotations

from datetime import date
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from app import db as app_db
from app.services import analytics, categorization

_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
_WRITE_IDEMPOTENT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
_WRITE_DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)


class CategoryRuleSpec(BaseModel):
    match_type: Literal["exact", "substring", "regex"] = "substring"
    pattern: str
    category_name: str
    account: str | None = None
    direction: Literal["inflow", "outflow"] | None = None
    min_amount_minor: int | None = None
    max_amount_minor: int | None = None
    priority: int = 100


mcp_server = MCPServer(
    name="cashflow",
    title="Cashflow Personal Finance MCP",
    instructions=(
        "Personal US/JP cashflow & transaction ledger (USD + JPY). "
        "Core transaction facts (dates, amounts, merchants, accounts, verification status) are strictly read-only. "
        "You may inspect balances, monthly cashflow, spending breakdowns, recurring charges, and raw transactions, "
        "and manage the 2-layer categorization overlay: pattern rules (`category_rules`) plus sparse per-transaction "
        "overrides (`transaction_category_overrides`). "
        "TAXONOMY GUIDELINE: Always call `list_categories()` first and read each category's `description`. "
        "Map merchants into EXISTING categories whenever possible; do NOT create a new category unless no existing "
        "category fits and the user has approved it. Use `merge_categories` to consolidate overlapping categories. "
        "RULE DESIGN GUIDELINE: Always create ONE focused rule per merchant (prefer `substring` or `exact`). "
        "Never pack multiple unrelated merchants into a single '|' mega-regex — reserve `regex` only for spelling "
        "variants of the SAME merchant (e.g. `東急ストア|トウキユウストア`) or a negative lookahead (e.g. `ローソン(?!チケット)`). "
        "Use `upsert_category_rules` to preview (`dry_run=True`) and save (`dry_run=False`) multiple one-merchant rules in one call, "
        "and reserve `set_transaction_category_override` for multi-purpose merchants (e.g. malls or one-off Venmo/Apple charges)."
    ),
)


def _parse_iso_date(val: str | None) -> date | None:
    if val is None or not val.strip():
        return None
    return date.fromisoformat(val.strip())


# --- Read-only Analytics & Discovery Tools ---


@mcp_server.tool(annotations=_READ_ONLY)
def get_financial_overview(currency: Literal["JPY", "USD"] = "JPY") -> dict[str, Any]:
    """Get bank balances, total cash, latest USD/JPY rate, recent monthly cashflow, statement coverage, and categorization progress."""
    with app_db.SessionLocal() as db:
        return analytics.get_financial_overview(db, currency=currency)


@mcp_server.tool(annotations=_READ_ONLY)
def get_monthly_cashflow(
    months: int = 12,
    currency: Literal["JPY", "USD"] = "JPY",
    group_by_category: bool = False,
) -> dict[str, Any]:
    """Get monthly unified income, expenses, and net cashflow (most recent month first), optionally broken down by category."""
    with app_db.SessionLocal() as db:
        return analytics.get_monthly_cashflow_report(
            db,
            months=months,
            currency=currency,
            group_by_category=group_by_category,
        )


@mcp_server.tool(annotations=_READ_ONLY)
def get_spending_breakdown(
    start_date: str,
    end_date: str,
    group_by: Literal["category", "group", "merchant", "account", "spender"] = "category",
    currency: Literal["JPY", "USD"] = "JPY",
    direction: Literal["outflow", "inflow", "all"] = "outflow",
    spender: str | None = None,
    include_transfers: bool = False,
    limit: int = 30,
) -> dict[str, Any]:
    """Aggregate transactions in [start_date, end_date] (YYYY-MM-DD) by category, category group, merchant, account, or spender with exact totals and % shares."""
    with app_db.SessionLocal() as db:
        return analytics.get_spending_breakdown(
            db,
            start_date=date.fromisoformat(start_date),
            end_date=date.fromisoformat(end_date),
            group_by=group_by,
            currency=currency,
            direction=direction,
            spender=spender,
            include_transfers=include_transfers,
            limit=limit,
        )


@mcp_server.tool(annotations=_READ_ONLY)
def compare_periods(
    period_a_start: str,
    period_a_end: str,
    period_b_start: str,
    period_b_end: str,
    currency: Literal["JPY", "USD"] = "JPY",
    spender: str | None = None,
    include_transfers: bool = False,
) -> dict[str, Any]:
    """Compare two date ranges (YYYY-MM-DD) side-by-side: income, expense, net, and largest category/merchant spending deltas (Period B minus Period A). Optionally filter by spender."""
    with app_db.SessionLocal() as db:
        return analytics.compare_periods(
            db,
            period_a_start=date.fromisoformat(period_a_start),
            period_a_end=date.fromisoformat(period_a_end),
            period_b_start=date.fromisoformat(period_b_start),
            period_b_end=date.fromisoformat(period_b_end),
            currency=currency,
            spender=spender,
            include_transfers=include_transfers,
        )


@mcp_server.tool(annotations=_READ_ONLY)
def detect_recurring_charges(
    months: int = 6,
    currency: Literal["JPY", "USD"] = "JPY",
    min_occurrences: int = 2,
) -> dict[str, Any]:
    """Detect subscriptions, utilities, and recurring bills over the past N months, including inferred cadence and price drift."""
    with app_db.SessionLocal() as db:
        return analytics.detect_recurring_charges(
            db,
            months=months,
            currency=currency,
            min_occurrences=min_occurrences,
        )


@mcp_server.tool(annotations=_READ_ONLY)
def search_transactions(
    start_date: str | None = None,
    end_date: str | None = None,
    account: str | None = None,
    category: str | None = None,
    spender: str | None = None,
    uncategorized_only: bool = False,
    query: str | None = None,
    min_amount: float | None = None,
    max_amount: float | None = None,
    currency: Literal["JPY", "USD"] = "JPY",
    include_transfers: bool = False,
    include_pending: bool = True,
    limit: int = 100,
) -> dict[str, Any]:
    """Search and filter individual transactions. Dates use YYYY-MM-DD; account accepts ID, statement_key, or display name substring; spender filters by resolved spender name (or 'untagged'); min/max_amount filter absolute converted amount."""
    with app_db.SessionLocal() as db:
        return analytics.search_transactions_rich(
            db,
            start_date=_parse_iso_date(start_date),
            end_date=_parse_iso_date(end_date),
            account=account,
            category=category,
            spender=spender,
            uncategorized_only=uncategorized_only,
            query=query,
            min_amount=min_amount,
            max_amount=max_amount,
            currency=currency,
            include_transfers=include_transfers,
            include_pending=include_pending,
            limit=limit,
        )


@mcp_server.tool(annotations=_READ_ONLY)
def list_categories() -> list[dict[str, Any]]:
    """List all defined categories with their group_name, description, rule count, and override count. Always call this before categorizing to reuse existing categories."""
    with app_db.SessionLocal() as db:
        return categorization.list_categories(db)


@mcp_server.tool(annotations=_READ_ONLY)
def list_category_rules() -> list[dict[str, Any]]:
    """List all category matching rules in evaluation order (ascending priority)."""
    with app_db.SessionLocal() as db:
        return categorization.list_category_rules(db)


@mcp_server.tool(annotations=_READ_ONLY)
def list_uncategorized_merchants(
    limit: int = 50,
    min_count: int = 1,
    include_transfers: bool = False,
    start_date: str | None = None,
    end_date: str | None = None,
    currency: Literal["JPY", "USD"] = "JPY",
) -> dict[str, Any]:
    """Group uncategorized transactions by normalized merchant (ranked by frequency and spend) to batch-create category rules efficiently."""
    with app_db.SessionLocal() as db:
        return categorization.list_uncategorized_merchants(
            db,
            limit=limit,
            min_count=min_count,
            include_transfers=include_transfers,
            start_date=_parse_iso_date(start_date),
            end_date=_parse_iso_date(end_date),
            currency=currency,
        )


# --- Scoped Categorization Write Tools (never mutate core transactions) ---


@mcp_server.tool(annotations=_WRITE_IDEMPOTENT)
def upsert_category(
    name: str,
    group_name: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """Create or update a category (matched case-insensitively by name). Check `list_categories` first to avoid duplicating existing categories; include a short `description` clarifying what belongs in it."""
    with app_db.SessionLocal() as db:
        return categorization.upsert_category(db, name=name, group_name=group_name, description=description)


@mcp_server.tool(annotations=_WRITE_DESTRUCTIVE)
def merge_categories(source_category: str, target_category: str) -> dict[str, Any]:
    """Merge `source_category` into `target_category`: moves all rules and transaction overrides to target and deletes source."""
    with app_db.SessionLocal() as db:
        return categorization.merge_categories(db, source_ref=source_category, target_ref=target_category)


@mcp_server.tool(annotations=_WRITE_DESTRUCTIVE)
def delete_category(category: str) -> dict[str, Any]:
    """Delete a category by name or UUID (cascades to its rules and overrides; never deletes transactions)."""
    with app_db.SessionLocal() as db:
        return categorization.delete_category(db, category_ref=category)


@mcp_server.tool(annotations=_WRITE_IDEMPOTENT)
def upsert_category_rule(
    match_type: Literal["exact", "substring", "regex"],
    pattern: str,
    category_name: str,
    account: str | None = None,
    direction: Literal["inflow", "outflow"] | None = None,
    min_amount_minor: int | None = None,
    max_amount_minor: int | None = None,
    priority: int = 100,
    rule_id: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Preview (dry_run=True) or save (dry_run=False) ONE single-merchant pattern rule. Prefer 'substring' or 'exact'; do not combine unrelated merchants with '|' (use upsert_category_rules for batch creation). Lower priority runs first (default 100)."""
    with app_db.SessionLocal() as db:
        return categorization.upsert_category_rule(
            db,
            match_type=match_type,
            pattern=pattern,
            category_name=category_name,
            account=account,
            direction=direction,
            min_amount_minor=min_amount_minor,
            max_amount_minor=max_amount_minor,
            priority=priority,
            rule_id=rule_id,
            dry_run=dry_run,
        )


@mcp_server.tool(annotations=_WRITE_IDEMPOTENT)
def upsert_category_rules(
    rules: list[CategoryRuleSpec],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Batch preview (dry_run=True) or save (dry_run=False) multiple focused one-merchant rules in a single call. Each rule should target one specific merchant (prefer 'substring' or 'exact')."""
    with app_db.SessionLocal() as db:
        return categorization.upsert_category_rules_batch(
            db,
            rules=[r.model_dump() for r in rules],
            dry_run=dry_run,
        )


@mcp_server.tool(annotations=_WRITE_DESTRUCTIVE)
def delete_category_rule(rule_id: str) -> dict[str, Any]:
    """Delete a category rule by UUID."""
    with app_db.SessionLocal() as db:
        return categorization.delete_category_rule(db, rule_id=rule_id)


@mcp_server.tool(annotations=_WRITE_IDEMPOTENT)
def set_transaction_category_override(
    transaction_ids: list[str],
    category_name: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Assign a per-transaction category override for one or more transaction UUIDs (takes precedence over rules without mutating core transaction data)."""
    with app_db.SessionLocal() as db:
        return categorization.set_transaction_category_override(
            db,
            transaction_ids=transaction_ids,
            category_name=category_name,
            reason=reason,
        )


@mcp_server.tool(annotations=_WRITE_DESTRUCTIVE)
def clear_transaction_category_override(transaction_ids: list[str]) -> dict[str, Any]:
    """Remove per-transaction category overrides so the transactions fall back to pattern rules."""
    with app_db.SessionLocal() as db:
        return categorization.clear_transaction_category_override(db, transaction_ids=transaction_ids)


def create_mcp_http_app():
    """Build the Streamable HTTP Starlette app suitable for LAN / TrueNAS hosting at /mcp."""
    return mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        host="0.0.0.0",
        stateless_http=True,
        json_response=True,
    )
