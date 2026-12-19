from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import FxRate
from app.schemas import (
    NormalizedAccount,
    NormalizedBalance,
    NormalizedInstitution,
    NormalizedSyncPayload,
    NormalizedTransaction,
)
from app.services.ingestion import ingest_sync_payload


def _seed_ledger(db: Session) -> None:
    db.add(
        FxRate(
            rate_date=date(2026, 10, 1),
            base_currency="USD",
            quote_currency="JPY",
            rate=Decimal("150.000000"),
            source="test",
        )
    )
    db.commit()

    payload = NormalizedSyncPayload(
        provider="moneyforward",
        institutions=[
            NormalizedInstitution(provider="moneyforward", external_id="mf-bank", name="MUFG Bank", region="JP"),
            NormalizedInstitution(provider="moneyforward", external_id="mf-rak", name="楽天カード", region="JP"),
        ],
        accounts=[
            NormalizedAccount(
                provider="moneyforward",
                institution_external_id="mf-bank",
                external_id="acct-mufg",
                name="MUFG Bank",
                account_type="checking",
                currency="JPY",
            ),
            NormalizedAccount(
                provider="moneyforward",
                institution_external_id="mf-rak",
                external_id="acct-rak",
                name="楽天カード",
                account_type="credit_card",
                currency="JPY",
            ),
        ],
        balances=[
            NormalizedBalance(
                account_external_id="acct-mufg",
                as_of_date=date(2026, 12, 18),
                as_of_at=datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc),
                balance_minor=500000,
                currency="JPY",
            )
        ],
        transactions=[
            NormalizedTransaction(
                account_external_id="acct-rak",
                provider="moneyforward",
                external_id="tx-1",
                transacted_date=date(2026, 10, 10),
                posted_date=date(2026, 10, 10),
                amount_minor=-500,
                currency="JPY",
                raw_description="ファミリーマート テストテン",
                merchant="ファミリーマート テストテン",
            ),
            NormalizedTransaction(
                account_external_id="acct-rak",
                provider="moneyforward",
                external_id="tx-2",
                transacted_date=date(2026, 11, 10),
                posted_date=date(2026, 11, 10),
                amount_minor=-700,
                currency="JPY",
                raw_description="楽天ＳＰ　ファミリーマート",
                merchant="楽天ＳＰ　ファミリーマート",
            ),
            NormalizedTransaction(
                account_external_id="acct-rak",
                provider="moneyforward",
                external_id="tx-3",
                transacted_date=date(2026, 10, 31),
                posted_date=date(2026, 10, 31),
                amount_minor=-4500,
                currency="JPY",
                raw_description="ドコモご利用料金11月分",
                merchant="ドコモご利用料金11月分",
            ),
            NormalizedTransaction(
                account_external_id="acct-rak",
                provider="moneyforward",
                external_id="tx-4",
                transacted_date=date(2026, 11, 30),
                posted_date=date(2026, 11, 30),
                amount_minor=-4500,
                currency="JPY",
                raw_description="ドコモご利用料金12月分",
                merchant="ドコモご利用料金12月分",
            ),
            NormalizedTransaction(
                account_external_id="acct-rak",
                provider="moneyforward",
                external_id="tx-5",
                transacted_date=date(2026, 11, 15),
                posted_date=date(2026, 11, 15),
                amount_minor=-12000,
                currency="JPY",
                raw_description="AMAZON.CO.JP",
                merchant="AMAZON.CO.JP",
            ),
            NormalizedTransaction(
                account_external_id="acct-rak",
                provider="moneyforward",
                external_id="tx-6",
                transacted_date=date(2026, 11, 20),
                posted_date=date(2026, 11, 20),
                amount_minor=-3000,
                currency="JPY",
                raw_description="AMAZON.CO.JP",
                merchant="AMAZON.CO.JP",
            ),
            NormalizedTransaction(
                account_external_id="acct-mufg",
                provider="moneyforward",
                external_id="tx-7",
                transacted_date=date(2026, 11, 25),
                posted_date=date(2026, 11, 25),
                amount_minor=350000,
                currency="JPY",
                raw_description="キユウヨ",
                merchant="キユウヨ",
            ),
        ],
    )
    ingest_sync_payload(db, payload)


def _mcp_rpc(client: TestClient, method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers={"Accept": "application/json, text/event-stream"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "error" not in body, body
    return body["result"]


def _mcp_call(client: TestClient, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
    result = _mcp_rpc(client, "tools/call", {"name": tool_name, "arguments": arguments or {}})
    assert not result.get("isError"), result
    if "structuredContent" in result and result["structuredContent"] is not None:
        sc = result["structuredContent"]
        return sc.get("result", sc)
    import json

    return json.loads(result["content"][0]["text"])


def test_mcp_streamable_http_categorization_and_analytics(
    db_session: Session,
    api_client: TestClient,
) -> None:
    _seed_ledger(db_session)

    # 1. MCP initialize & tools/list over Streamable HTTP at /mcp
    init = _mcp_rpc(
        api_client,
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest-client", "version": "0.1.0"},
        },
    )
    assert init["serverInfo"]["name"] == "cashflow"

    tools_res = _mcp_rpc(api_client, "tools/list")
    tool_names = {t["name"] for t in tools_res["tools"]}
    assert {
        "get_financial_overview",
        "get_monthly_cashflow",
        "get_spending_breakdown",
        "compare_periods",
        "detect_recurring_charges",
        "search_transactions",
        "list_categories",
        "upsert_category",
        "list_uncategorized_merchants",
        "upsert_category_rule",
        "set_transaction_category_override",
        "clear_transaction_category_override",
    }.issubset(tool_names)

    # 2. Check uncategorized merchants
    uncat = _mcp_call(api_client, "list_uncategorized_merchants", {"limit": 20})
    assert uncat["uncategorized_transactions"] == 7

    # 3. Create categories and preview/save pattern rules
    _mcp_call(api_client, "upsert_category", {"name": "Convenience", "group_name": "Food"})
    _mcp_call(api_client, "upsert_category", {"name": "Telecom", "group_name": "Utilities"})
    _mcp_call(api_client, "upsert_category", {"name": "Shopping", "group_name": "General"})
    _mcp_call(api_client, "upsert_category", {"name": "Electronics", "group_name": "General"})

    # Dry-run rule preview does not persist
    preview = _mcp_call(
        api_client,
        "upsert_category_rule",
        {"match_type": "substring", "pattern": "ファミリーマート", "category_name": "Convenience", "dry_run": True},
    )
    assert preview["dry_run"] is True
    assert preview["saved"] is False
    assert preview["matched_total"] == 2
    assert len(_mcp_call(api_client, "list_category_rules")) == 0

    # Save rules (including Japanese katakana/regex rule + general Amazon rule)
    saved_fm = _mcp_call(
        api_client,
        "upsert_category_rule",
        {"match_type": "substring", "pattern": "ﾌｧﾐﾘｰﾏｰﾄ", "category_name": "Convenience", "dry_run": False},
    )
    assert saved_fm["saved"] is True
    assert saved_fm["matched_total"] == 2

    saved_docomo = _mcp_call(
        api_client,
        "upsert_category_rule",
        {"match_type": "regex", "pattern": "ドコモご利用料金", "category_name": "Telecom", "dry_run": False},
    )
    assert saved_docomo["matched_total"] == 2

    _mcp_call(
        api_client,
        "upsert_category_rule",
        {"match_type": "substring", "pattern": "amazon", "category_name": "Shopping", "dry_run": False},
    )

    # 4. Apply a sparse per-transaction override on the 12,000 JPY Amazon order
    amazon_txs = _mcp_call(api_client, "search_transactions", {"query": "AMAZON"})
    assert amazon_txs["total_matching"] == 2
    big_amazon = next(t for t in amazon_txs["transactions"] if t["amount_native"] == -12000.0)
    assert big_amazon["category"] == "Shopping"

    ov = _mcp_call(
        api_client,
        "set_transaction_category_override",
        {"transaction_ids": [big_amazon["id"]], "category_name": "Electronics", "reason": "USB-C hub"},
    )
    assert ov["updated_count"] == 1

    # 5. Verify REST /api/transactions returns resolved category badges (override + rules)
    rest_txs = api_client.get("/api/transactions").json()
    by_id = {t["id"]: t for t in rest_txs}
    assert by_id[big_amazon["id"]]["category_name"] == "Electronics"
    assert by_id[big_amazon["id"]]["category_group"] == "General"
    # Core transaction facts remain untouched
    assert by_id[big_amazon["id"]]["amount_minor"] == -12000
    assert by_id[big_amazon["id"]]["merchant"] == "AMAZON.CO.JP"

    small_amazon = next(t for t in rest_txs if t["merchant"] == "AMAZON.CO.JP" and t["amount_minor"] == -3000)
    assert small_amazon["category_name"] == "Shopping"

    # 6. Verify analytics MCP tools
    breakdown = _mcp_call(
        api_client,
        "get_spending_breakdown",
        {"start_date": "2026-11-01", "end_date": "2026-11-30", "group_by": "category", "currency": "JPY"},
    )
    totals_by_cat = {row["label"]: row["total"] for row in breakdown["breakdown"]}
    assert totals_by_cat["Electronics"] == -12000.0
    assert totals_by_cat["Telecom"] == -4500.0
    assert totals_by_cat["Shopping"] == -3000.0
    assert totals_by_cat["Convenience"] == -700.0

    cmp = _mcp_call(
        api_client,
        "compare_periods",
        {
            "period_a_start": "2026-10-01",
            "period_a_end": "2026-10-31",
            "period_b_start": "2026-11-01",
            "period_b_end": "2026-11-30",
            "currency": "JPY",
        },
    )
    assert cmp["period_a"]["expense"] == -5000.0
    assert cmp["period_b"]["expense"] == -20200.0
    assert cmp["top_expense_category_changes"][0]["label"] == "Electronics"
    assert cmp["top_expense_category_changes"][0]["delta"] == 12000.0

    # Recurring detection groups ドコモご利用料金11月分 + 12月分 together as monthly!
    rec = _mcp_call(api_client, "detect_recurring_charges", {"months": 6, "currency": "JPY"})
    docomo_rec = next((c for c in rec["charges"] if "ドコモ" in c["merchant"]), None)
    assert docomo_rec is not None
    assert docomo_rec["cadence"] == "monthly"
    assert docomo_rec["category"] == "Telecom"
    assert docomo_rec["is_fixed_amount"] is True

    overview = _mcp_call(api_client, "get_financial_overview", {"currency": "JPY"})
    assert overview["total_bank_cash"] == 500000.0
    assert overview["categorization"]["categorized_transactions"] == 6
    assert overview["categorization"]["uncategorized_transactions"] == 1

    # 7. Mega-regex with > 3 '|' alternatives is rejected; batch upsert_category_rules works cleanly
    bad_res = _mcp_rpc(
        api_client,
        "tools/call",
        {
            "name": "upsert_category_rule",
            "arguments": {
                "match_type": "regex",
                "pattern": "(a|b|c|d|e)",
                "category_name": "Shopping",
                "dry_run": False,
            },
        },
    )
    assert bad_res.get("isError") is True

    batch = _mcp_call(
        api_client,
        "upsert_category_rules",
        {
            "rules": [
                {"match_type": "substring", "pattern": "キユウヨ", "category_name": "Shopping", "direction": "inflow"},
            ],
            "dry_run": False,
        },
    )
    assert batch["saved"] is True
    assert batch["created_count"] == 1
    assert batch["rules"][0]["matched_total"] == 1

    # 8. Category description & merge_categories (moves rules + overrides cleanly and deletes source)
    desc_cat = _mcp_call(
        api_client,
        "upsert_category",
        {"name": "Shopping", "group_name": "General", "description": "General retail, Amazon, and electronics"},
    )
    assert desc_cat["description"] == "General retail, Amazon, and electronics"

    merged = _mcp_call(
        api_client,
        "merge_categories",
        {"source_category": "Electronics", "target_category": "Shopping"},
    )
    assert merged["merged"] is True
    assert merged["overrides_moved"] == 1
    cat_names = {c["name"] for c in _mcp_call(api_client, "list_categories")}
    assert "Electronics" not in cat_names
    assert "Shopping" in cat_names
    # The overridden 12,000 JPY Amazon tx now resolves to Shopping
    rest_after = {t["id"]: t for t in api_client.get("/api/transactions").json()}
    assert rest_after[big_amazon["id"]]["category_name"] == "Shopping"
