from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Account, ConnectorState, FxRate, Institution, Transaction
from app.services.reconciliation import import_statement_files
from app.services.spenders import ensure_spender_schema_and_backfill


def test_spender_tracking_aliases_solo_defaults_and_mcp(
    api_client: TestClient,
    db_session: Session,
    tmp_path: Path,
) -> None:
    db_session.add(
        FxRate(
            rate_date=date(2026, 11, 1),
            base_currency="USD",
            quote_currency="JPY",
            rate=Decimal("150.000000"),
            source="test",
        )
    )
    db_session.commit()

    # 1. Import multi-user Rakuten Card CSV (本人 + 家族) and single-user MUFG Bank CSV
    rakuten_csv = (
        "利用日,利用店名・商品名,利用者,支払方法,利用金額,手数料/利息,支払総額,支払金額\n"
        "2026/11/05,SUPERMARKET A,本人,1回払い,4000,0,4000,4000\n"
        "2026/11/06,CAFE B,家族,1回払い,1200,0,1200,1200\n"
    ).encode("utf-8-sig")
    mufg_csv = (
        "日付,摘要,摘要内容,支払い金額,預かり金額,差引残高\n"
        "2026/11/10,口座振替,電気,8000,,500000\n"
    ).encode("cp932")

    res = import_statement_files(
        db_session,
        [("enavi202611(0001).csv", rakuten_csv), ("0000001_20261130.csv", mufg_csv)],
        archive=True,
        statements_dir=tmp_path,
    )
    assert res.succeeded_files == 2

    accounts = {a["statement_key"]: a for a in api_client.get("/api/accounts").json()}
    rak = accounts["rakuten-card"]
    mufg = accounts["mufg-bank"]

    # Multi-user card leaves default_spender empty and exposes observed raw spenders
    assert rak["default_spender"] is None
    assert rak["observed_raw_spenders"] == ["家族", "本人"]
    assert rak["spender_aliases"] == {}

    # Single-user bank account defaults to "Me"
    assert mufg["default_spender"] == "Me"
    assert mufg["observed_raw_spenders"] == []

    # Transactions default to raw statement values on multi-user card and "Me" on solo account
    txs = {t["merchant"]: t for t in api_client.get("/api/transactions").json()}
    assert txs["SUPERMARKET A"]["spender"] == "本人"
    assert txs["SUPERMARKET A"]["raw_spender"] == "本人"
    assert txs["CAFE B"]["spender"] == "家族"
    assert txs["CAFE B"]["raw_spender"] == "家族"
    assert txs["電気 (口座振替)"]["spender"] == "Me"

    # 2. Rename statement users via PATCH /api/accounts/{id}
    patch_rak = api_client.patch(
        f"/api/accounts/{rak['id']}",
        json={"default_spender": None, "spender_aliases": {"本人": "Me", "家族": "Partner"}},
    )
    assert patch_rak.status_code == 200
    assert patch_rak.json()["spender_aliases"] == {"本人": "Me", "家族": "Partner"}

    # Immediately reflected on REST API & spender filter
    partner_txs = api_client.get("/api/transactions?spender=Partner").json()
    assert len(partner_txs) == 1
    assert partner_txs[0]["merchant"] == "CAFE B"
    assert partner_txs[0]["spender"] == "Partner"
    assert partner_txs[0]["raw_spender"] == "家族"

    me_txs = api_client.get("/api/transactions?spender=Me").json()
    assert {t["merchant"] for t in me_txs} == {"SUPERMARKET A", "電気 (口座振替)"}

    # 3. Verify MCP get_spending_breakdown(group_by="spender") and search_transactions(spender=...)
    mcp_headers = {"Accept": "application/json, text/event-stream"}
    bd_resp = api_client.post(
        "/mcp",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "get_spending_breakdown",
                "arguments": {
                    "start_date": "2026-11-01",
                    "end_date": "2026-11-30",
                    "group_by": "spender",
                    "currency": "JPY",
                },
            },
        },
    )
    assert bd_resp.status_code == 200
    bd_data = bd_resp.json()["result"]["structuredContent"]
    if "result" in bd_data:
        bd_data = bd_data["result"]
    totals = {row["label"]: row["total"] for row in bd_data["breakdown"]}
    assert totals["Me"] == -12000.0
    assert totals["Partner"] == -1200.0

    # 4. Clearing default_spender on solo account works and leaves it untagged
    clear_mufg = api_client.patch(
        f"/api/accounts/{mufg['id']}",
        json={"default_spender": None, "spender_aliases": {}},
    )
    assert clear_mufg.status_code == 200
    assert clear_mufg.json()["default_spender"] is None

    untagged = api_client.get("/api/transactions?spender=__untagged__").json()
    assert len(untagged) == 1
    assert untagged[0]["merchant"] == "電気 (口座振替)"


def test_startup_backfill_extracts_raw_spender_and_seeds_solo_defaults_once(db_session: Session) -> None:
    inst = Institution(provider="statement", external_id="inst-c1", name="Capital One", region="US")
    db_session.add(inst)
    db_session.flush()

    shared_card = Account(
        institution_id=inst.id,
        provider="statement",
        external_id="c1-vx",
        statement_key="capital-one-venture-x",
        name="Capital One Venture X",
        display_name="Capital One Venture X",
        account_type="credit_card",
        currency="USD",
        default_spender=None,
    )
    solo_bank = Account(
        institution_id=inst.id,
        provider="statement",
        external_id="ft-chk",
        statement_key="first-tech-checking",
        name="First Tech Checking",
        display_name="First Tech Checking",
        account_type="checking",
        currency="USD",
        default_spender=None,
    )
    db_session.add_all([shared_card, solo_bank])
    db_session.flush()

    # Simulate legacy rows imported before raw_spender column existed
    db_session.add_all(
        [
            Transaction(
                account_id=shared_card.id,
                provider="statement",
                dedup_hash="h1",
                transacted_date=date(2026, 11, 1),
                amount_minor=-2500,
                currency="USD",
                raw_description="COFFEE A",
                merchant="Coffee A",
                verification_status="verified",
                raw_spender=None,
                raw_payload={"authorized_user": "Alex", "card_last4": "0001"},
            ),
            Transaction(
                account_id=shared_card.id,
                provider="statement",
                dedup_hash="h2",
                transacted_date=date(2026, 11, 2),
                amount_minor=-1800,
                currency="USD",
                raw_description="COFFEE B",
                merchant="Coffee B",
                verification_status="verified",
                raw_spender=None,
                raw_payload={"authorized_user": "Sam", "card_last4": "0002"},
            ),
        ]
    )
    db_session.commit()

    ensure_spender_schema_and_backfill(db_session.get_bind(), db_session)

    txs = {
        t.merchant: t
        for t in db_session.execute(select(Transaction).where(Transaction.account_id == shared_card.id)).scalars().all()
    }
    assert txs["Coffee A"].raw_spender == "Alex"
    assert txs["Coffee B"].raw_spender == "Sam"

    db_session.refresh(shared_card)
    db_session.refresh(solo_bank)
    assert shared_card.default_spender is None
    assert solo_bank.default_spender == "Me"
    assert db_session.get(ConnectorState, "spender_defaults_v1") is not None

    # User clears solo_bank.default_spender -> subsequent startup does NOT overwrite it back to "Me"
    solo_bank.default_spender = None
    db_session.commit()
    ensure_spender_schema_and_backfill(db_session.get_bind(), db_session)
    db_session.refresh(solo_bank)
    assert solo_bank.default_spender is None
