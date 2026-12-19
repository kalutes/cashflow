from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Account, Transaction
from app.schemas import (
    NormalizedAccount,
    NormalizedBalance,
    NormalizedInstitution,
    NormalizedSyncPayload,
    NormalizedTransaction,
)
from app.services.ingestion import ingest_sync_payload


def _seed_us_and_jp_payload() -> tuple[NormalizedSyncPayload, NormalizedSyncPayload]:
    now = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)
    us = NormalizedSyncPayload(
        provider="simplefin",
        institutions=[
            NormalizedInstitution(provider="simplefin", external_id="ft", name="First Tech FCU", region="US"),
            NormalizedInstitution(provider="simplefin", external_id="c1", name="Capital One", region="US"),
        ],
        accounts=[
            NormalizedAccount(
                provider="simplefin",
                institution_external_id="ft",
                external_id="ft-chk",
                name="First Tech Checking",
                account_type="checking",
                currency="USD",
            ),
            NormalizedAccount(
                provider="simplefin",
                institution_external_id="c1",
                external_id="c1-cc",
                name="Capital One Venture",
                account_type="credit_card",
                currency="USD",
            ),
        ],
        balances=[
            NormalizedBalance(
                account_external_id="ft-chk",
                as_of_date=date(2026, 12, 16),
                as_of_at=now,
                balance_minor=500000,
                currency="USD",
            ),
            NormalizedBalance(
                account_external_id="c1-cc",
                as_of_date=date(2026, 12, 16),
                as_of_at=now,
                balance_minor=-125000,
                currency="USD",
            ),
        ],
        transactions=[
            # Pending restaurant charge on Capital One
            NormalizedTransaction(
                account_external_id="c1-cc",
                provider="simplefin",
                external_id="c1-pend-1",
                transacted_date=date(2026, 12, 10),
                amount_minor=-4000,
                currency="USD",
                raw_description="SUSHI BAR EXAMPLE",
                merchant="Sushi Bar",
                status="pending",
            ),
            # Posted Capital One transaction whose ID will rotate later
            NormalizedTransaction(
                account_external_id="c1-cc",
                provider="simplefin",
                external_id="c1-old-id",
                transacted_date=date(2026, 12, 5),
                posted_date=date(2026, 12, 5),
                amount_minor=-6500,
                currency="USD",
                raw_description="TRADER JOES #42",
                status="posted",
            ),
            # Credit card payment pair: First Tech -> Capital One
            NormalizedTransaction(
                account_external_id="ft-chk",
                provider="simplefin",
                external_id="ft-cc-pay",
                transacted_date=date(2026, 12, 12),
                posted_date=date(2026, 12, 12),
                amount_minor=-125000,
                currency="USD",
                raw_description="CAPITAL ONE AUTOPAY",
                status="posted",
            ),
            NormalizedTransaction(
                account_external_id="c1-cc",
                provider="simplefin",
                external_id="c1-cc-pay",
                transacted_date=date(2026, 12, 13),
                posted_date=date(2026, 12, 13),
                amount_minor=125000,
                currency="USD",
                raw_description="PAYMENT THANK YOU",
                status="posted",
            ),
        ],
    )

    jp = NormalizedSyncPayload(
        provider="moneyforward",
        institutions=[
            NormalizedInstitution(provider="moneyforward", external_id="mufg", name="三菱UFJ銀行", region="JP"),
            NormalizedInstitution(provider="moneyforward", external_id="rakuten", name="楽天カード", region="JP"),
        ],
        accounts=[
            NormalizedAccount(
                provider="moneyforward",
                institution_external_id="mufg",
                external_id="mufg",
                name="三菱UFJ銀行",
                account_type="checking",
                currency="JPY",
            ),
            NormalizedAccount(
                provider="moneyforward",
                institution_external_id="rakuten",
                external_id="rakuten",
                name="楽天カード",
                account_type="credit_card",
                currency="JPY",
            ),
        ],
        transactions=[
            NormalizedTransaction(
                account_external_id="mufg",
                provider="moneyforward",
                external_id="mf-tx-100",
                transacted_date=date(2026, 12, 27),
                posted_date=date(2026, 12, 27),
                amount_minor=-82400,
                currency="JPY",
                raw_description="ラクテンカードサービス",
                status="posted",
            ),
            NormalizedTransaction(
                account_external_id="rakuten",
                provider="moneyforward",
                external_id="mf-tx-101",
                transacted_date=date(2026, 12, 27),
                posted_date=date(2026, 12, 27),
                amount_minor=82400,
                currency="JPY",
                raw_description="カード引き落とし",
                status="posted",
            ),
        ],
    )
    return us, jp


def test_pending_promotion_rotated_id_dedup_and_cc_pairing(db_session: Session) -> None:
    us, jp = _seed_us_and_jp_payload()
    run1 = ingest_sync_payload(db_session, us)
    assert run1.status == "success"
    assert run1.tx_inserted == 4

    run_jp = ingest_sync_payload(db_session, jp)
    assert run_jp.tx_inserted == 2

    # Verify both US and JP credit card payments were automatically paired & excluded from cashflow
    cc_pays = db_session.execute(select(Transaction).where(Transaction.kind == "cc_payment")).scalars().all()
    assert len(cc_pays) == 4
    assert all(tx.excluded_from_cashflow for tx in cc_pays)
    assert all(tx.transfer_pair_id is not None for tx in cc_pays)

    # Second US sync: pending sushi charge posts with 20% tip & new ID, Trader Joe's ID rotates!
    us_followup = NormalizedSyncPayload(
        provider="simplefin",
        transactions=[
            NormalizedTransaction(
                account_external_id="c1-cc",
                provider="simplefin",
                external_id="c1-posted-with-tip",
                transacted_date=date(2026, 12, 11),
                posted_date=date(2026, 12, 11),
                amount_minor=-4800,  # +20% tip
                currency="USD",
                raw_description="SUSHI BAR EXAMPLE US",
                merchant="Sushi Bar",
                status="posted",
            ),
            NormalizedTransaction(
                account_external_id="c1-cc",
                provider="simplefin",
                external_id="c1-rotated-new-id",
                transacted_date=date(2026, 12, 5),
                posted_date=date(2026, 12, 5),
                amount_minor=-6500,
                currency="USD",
                raw_description="TRADER JOES #42",
                status="posted",
            ),
        ],
    )
    run2 = ingest_sync_payload(db_session, us_followup)
    assert run2.tx_inserted == 0
    assert run2.tx_updated == 2

    c1_acct = db_session.execute(select(Account).where(Account.external_id == "c1-cc")).scalar_one()
    c1_txs = db_session.execute(select(Transaction).where(Transaction.account_id == c1_acct.id)).scalars().all()
    assert len(c1_txs) == 3  # No duplicates!
    sushi = next(t for t in c1_txs if "sushi" in t.merchant.lower())
    assert sushi.status == "posted"
    assert sushi.amount_minor == -4800
    assert sushi.external_id == "c1-posted-with-tip"
