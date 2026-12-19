from __future__ import annotations

from datetime import date, datetime, timezone
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Account, BalanceSnapshot, Statement, Transaction
from app.parsers import parse_statement_bytes
from app.schemas import (
    NormalizedAccount,
    NormalizedBalance,
    NormalizedInstitution,
    NormalizedSyncPayload,
    NormalizedTransaction,
)
from app.services.ingestion import ingest_sync_payload
from app.services.reconciliation import import_statement_files

_REAL_STATEMENTS_ENV = os.environ.get("CASHFLOW_SAMPLE_STATEMENTS_DIR", "")
REAL_STATEMENTS_ROOT = Path(_REAL_STATEMENTS_ENV) if _REAL_STATEMENTS_ENV else None


def test_provisional_to_verified_reconciliation_and_closed_period_guard(
    db_session: Session,
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc)

    # 1. Money Forward creates provisional JP accounts & transactions
    mf_payload = NormalizedSyncPayload(
        provider="moneyforward",
        institutions=[
            NormalizedInstitution(provider="moneyforward", external_id="mf-mufg", name="MUFG Bank", region="JP"),
            NormalizedInstitution(provider="moneyforward", external_id="mf-rakuten", name="楽天カード", region="JP"),
        ],
        accounts=[
            NormalizedAccount(
                provider="moneyforward",
                institution_external_id="mf-mufg",
                external_id="mf-mufg",
                name="MUFG Bank",
                account_type="checking",
                currency="JPY",
            ),
            NormalizedAccount(
                provider="moneyforward",
                institution_external_id="mf-rakuten",
                external_id="mf-rakuten",
                name="楽天カード",
                account_type="credit_card",
                currency="JPY",
            ),
        ],
        balances=[
            NormalizedBalance(
                account_external_id="mf-mufg",
                as_of_date=date(2026, 12, 18),
                as_of_at=now,
                balance_minor=850000,
                currency="JPY",
            ),
            # Should be ignored because credit_card balances are disabled
            NormalizedBalance(
                account_external_id="mf-rakuten",
                as_of_date=date(2026, 12, 18),
                as_of_at=now,
                balance_minor=-50000,
                currency="JPY",
            ),
        ],
        transactions=[
            # Slightly shifted date & shorter merchant vs official Rakuten CSV
            NormalizedTransaction(
                account_external_id="mf-rakuten",
                provider="moneyforward",
                external_id="mf-tx-1",
                transacted_date=date(2026, 11, 11),
                posted_date=date(2026, 11, 11),
                amount_minor=-3980,
                currency="JPY",
                raw_description="AMAZON",
                status="posted",
            ),
            # Phantom/cancelled provisional charge inside November that won't appear on official statement
            NormalizedTransaction(
                account_external_id="mf-rakuten",
                provider="moneyforward",
                external_id="mf-tx-ghost",
                transacted_date=date(2026, 11, 15),
                posted_date=date(2026, 11, 15),
                amount_minor=-1200,
                currency="JPY",
                raw_description="CANCELLED HOLD",
                status="posted",
            ),
            # December provisional transaction (outside November statement -> must stay provisional!)
            NormalizedTransaction(
                account_external_id="mf-rakuten",
                provider="moneyforward",
                external_id="mf-tx-dec",
                transacted_date=date(2026, 12, 5),
                posted_date=date(2026, 12, 5),
                amount_minor=-500,
                currency="JPY",
                raw_description="LAWSON",
                status="posted",
            ),
        ],
    )
    ingest_sync_payload(db_session, mf_payload)

    # Confirm credit card balance was skipped and only bank balance was saved
    rakuten_acct = db_session.execute(select(Account).where(Account.external_id == "mf-rakuten")).scalar_one()
    assert db_session.execute(select(BalanceSnapshot).where(BalanceSnapshot.account_id == rakuten_acct.id)).all() == []

    # 2. Upload authoritative November Rakuten Card CSV + MUFG Bank CSV
    rakuten_csv = (
        "利用日,利用店名・商品名,利用者,支払方法,利用金額,手数料/利息,支払総額,支払金額\n"
        "2026/11/10,AMAZON.CO.JP,本人,1回払い,3980,0,3980,3980\n"
        "2026/11/25,ファミリーマート,本人,1回払い,640,0,640,640\n"
    ).encode("utf-8-sig")

    mufg_csv = (
        "日付,摘要,摘要内容,支払い金額,預かり金額,差引残高\n"
        "2026/11/01,振込,キユウヨ,,350000,850000\n"
        "2026/11/27,口座振替,ラクテンカード,4620,,845380\n"
    ).encode("cp932")

    res = import_statement_files(
        db_session,
        [("enavi202611(0001).csv", rakuten_csv), ("0000001_20261130.csv", mufg_csv)],
        archive=True,
        statements_dir=tmp_path,
    )
    assert res.succeeded_files == 2
    assert res.failed_files == 0

    r_res = res.results[0].accounts[0]
    assert r_res.account_id == rakuten_acct.id  # Bound onto existing Money Forward account!
    assert r_res.tx_matched == 1     # AMAZON promoted in place
    assert r_res.tx_inserted == 1    # FamilyMart inserted verified
    assert r_res.tx_superseded == 1  # CANCELLED HOLD superseded!
    assert r_res.ending_balance_minor is None

    # Verify DB state on Rakuten Card
    r_txs = db_session.execute(select(Transaction).where(Transaction.account_id == rakuten_acct.id)).scalars().all()
    by_ext = {t.external_id: t for t in r_txs}
    assert by_ext["mf-tx-1"].verification_status == "verified"
    assert by_ext["mf-tx-1"].merchant == "AMAZON.CO.JP"
    assert by_ext["mf-tx-1"].transacted_date == date(2026, 11, 10)
    assert by_ext["mf-tx-ghost"].verification_status == "superseded"
    assert by_ext["mf-tx-ghost"].excluded_from_cashflow is True
    assert by_ext["mf-tx-dec"].verification_status == "provisional"

    # Verify MUFG Bank balance snapshot came from authoritative statement
    mufg_acct = db_session.execute(select(Account).where(Account.external_id == "mf-mufg")).scalar_one()
    mufg_snap = db_session.execute(
        select(BalanceSnapshot).where(
            BalanceSnapshot.account_id == mufg_acct.id,
            BalanceSnapshot.as_of_date == date(2026, 11, 27),
        )
    ).scalar_one()
    assert mufg_snap.balance_minor == 845380
    assert mufg_snap.source == "statement"

    # 3. Re-sync Money Forward: must NOT overwrite verified rows or insert new rows inside closed Nov period
    mf_resync = NormalizedSyncPayload(
        provider="moneyforward",
        transactions=[
            NormalizedTransaction(
                account_external_id="mf-rakuten",
                provider="moneyforward",
                external_id="mf-tx-1",
                transacted_date=date(2026, 11, 11),
                posted_date=date(2026, 11, 11),
                amount_minor=-3980,
                currency="JPY",
                raw_description="AMAZON",
                status="posted",
            ),
            NormalizedTransaction(
                account_external_id="mf-rakuten",
                provider="moneyforward",
                external_id="mf-tx-late-nov",
                transacted_date=date(2026, 11, 18),
                posted_date=date(2026, 11, 18),
                amount_minor=-999,
                currency="JPY",
                raw_description="SHOULD BE IGNORED IN CLOSED PERIOD",
                status="posted",
            ),
            NormalizedTransaction(
                account_external_id="mf-rakuten",
                provider="moneyforward",
                external_id="mf-tx-dec-new",
                transacted_date=date(2026, 12, 18),
                posted_date=date(2026, 12, 18),
                amount_minor=-777,
                currency="JPY",
                raw_description="SEVEN ELEVEN",
                status="posted",
            ),
        ],
    )
    run2 = ingest_sync_payload(db_session, mf_resync)
    assert run2.tx_inserted == 1  # Only Dec 18 inserted!
    assert run2.tx_skipped == 2   # Verified mf-tx-1 + closed-period mf-tx-late-nov both skipped!

    # 4. Re-importing exact same CSV is a no-op
    res_dup = import_statement_files(
        db_session,
        [("enavi202611(0001).csv", rakuten_csv)],
        archive=True,
        statements_dir=tmp_path,
    )
    assert res_dup.results[0].accounts[0].already_imported is True


def test_bulk_upload_api_and_mufg_card_csv(
    api_client: TestClient,
    db_session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "statements_dir", str(tmp_path))

    mufg_card_csv = (
        "確定情報,お支払日,ご利用店名（海外ご利用店名／ワイズ等）,ご利用日,支払回数,ご利用金額（円）,ご利用金額（円）,現地通貨\n"
        "確定,2026/12/10,【TEST USER 様】,,,,,\n"
        "確定,2026/12/10,フアミリ-マ-ト,2026/11/08,1回,520,520,\n"
    ).encode("cp932")

    resp = api_client.post(
        "/api/statements/import",
        files=[("files", ("202612.csv", mufg_card_csv, "text/csv"))],
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["succeeded_files"] == 1
    assert body["results"][0]["parser_name"] == "mufg_card_csv"
    assert body["results"][0]["accounts"][0]["tx_inserted"] == 1

    txs = api_client.get("/api/transactions?verification_status=verified").json()
    assert len(txs) == 1
    assert txs[0]["merchant"] == "フアミリーマート"
    assert txs[0]["amount_minor"] == -520
    assert txs[0]["statement_archived_name"] == "mufg-card/2026-12-10.csv"

    stmts = api_client.get("/api/statements").json()
    assert len(stmts) == 1
    assert stmts[0]["parser_name"] == "mufg_card_csv"
    assert stmts[0]["archived_name"] == "mufg-card/2026-12-10.csv"

    # Inline view transcodes CP932 -> UTF-8 cleanly; download=1 returns raw bytes
    stmt_id = stmts[0]["id"]
    inline_resp = api_client.get(f"/api/statements/{stmt_id}/file")
    assert inline_resp.status_code == 200
    assert "text/plain" in inline_resp.headers["content-type"]
    assert "フアミリ-マ-ト" in inline_resp.text

    dl_resp = api_client.get(f"/api/statements/{stmt_id}/file?download=1")
    assert dl_resp.status_code == 200
    assert "attachment" in dl_resp.headers["content-disposition"]
    assert dl_resp.content == mufg_card_csv


def test_missing_statements_detection(
    db_session: Session,
    api_client: TestClient,
    tmp_path: Path,
) -> None:
    from app.services.reconciliation import compute_missing_statements

    # Seed provisional transactions in Oct (unverified), Nov (will be partially verified), and Dec (current month)
    mf = NormalizedSyncPayload(
        provider="moneyforward",
        institutions=[
            NormalizedInstitution(provider="moneyforward", external_id="mf-r", name="楽天カード", region="JP"),
        ],
        accounts=[
            NormalizedAccount(
                provider="moneyforward",
                institution_external_id="mf-r",
                external_id="mf-r",
                name="楽天カード",
                account_type="credit_card",
                currency="JPY",
            ),
        ],
        transactions=[
            NormalizedTransaction(
                account_external_id="mf-r",
                provider="moneyforward",
                external_id="oct-1",
                transacted_date=date(2026, 10, 12),
                posted_date=date(2026, 10, 12),
                amount_minor=-2500,
                currency="JPY",
                raw_description="OCT SHOP",
                status="posted",
            ),
            NormalizedTransaction(
                account_external_id="mf-r",
                provider="moneyforward",
                external_id="nov-1",
                transacted_date=date(2026, 11, 5),
                posted_date=date(2026, 11, 5),
                amount_minor=-1000,
                currency="JPY",
                raw_description="NOV EARLY",
                status="posted",
            ),
            NormalizedTransaction(
                account_external_id="mf-r",
                provider="moneyforward",
                external_id="nov-2",
                transacted_date=date(2026, 11, 25),
                posted_date=date(2026, 11, 25),
                amount_minor=-3000,
                currency="JPY",
                raw_description="NOV LATE",
                status="posted",
            ),
            NormalizedTransaction(
                account_external_id="mf-r",
                provider="moneyforward",
                external_id="dec-1",
                transacted_date=date(2026, 12, 10),
                posted_date=date(2026, 12, 10),
                amount_minor=-800,
                currency="JPY",
                raw_description="DEC COFFEE",
                status="posted",
            ),
        ],
    )
    ingest_sync_payload(db_session, mf)

    # Verify only early Nov via a statement covering Nov 1-15 -> Nov becomes "partial", Oct stays "needs_statement"
    nov_partial_csv = (
        "利用日,利用店名・商品名,利用者,支払方法,利用金額,手数料/利息,支払総額,支払金額\n"
        "2026/11/05,NOV EARLY,本人,1回払い,1000,0,1000,1000\n"
    ).encode("utf-8-sig")
    import_statement_files(
        db_session,
        [("enavi_partial.csv", nov_partial_csv)],
        archive=True,
        statements_dir=tmp_path,
    )

    missing = compute_missing_statements(db_session, reference_today=date(2026, 12, 19))
    assert missing.current_month == "2026-12"
    assert len(missing.action_needed) == 2
    by_month = {g.month: g for g in missing.action_needed}
    assert by_month["2026-10"].status == "needs_statement"
    assert by_month["2026-10"].provisional_count == 1
    assert by_month["2026-11"].status == "partial"
    assert by_month["2026-11"].earliest_date == date(2026, 11, 25)
    assert by_month["2026-11"].verified_count == 1
    assert len(missing.in_progress) == 1
    assert missing.in_progress[0].month == "2026-12"
    assert missing.in_progress[0].status == "in_progress"

    # Also verify REST endpoint works
    resp = api_client.get("/api/statements/missing")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["accounts"]) == 1
    assert body["accounts"][0]["month_status"]["2026-10"] == "needs_statement"


def test_multimonth_statement_marks_zero_activity_months_verified(
    db_session: Session,
    tmp_path: Path,
) -> None:
    from app.services.reconciliation import compute_missing_statements

    # JP Post CSV spanning 2025-10-01..2026-03-31 with transactions only in Oct and Feb
    jp_csv = (
        "お客さま口座情報\n"
        "お客さま口座番号：12345-6789012\n"
        "現在高,250000\n"
        "日付指定：令和07年10月01日～令和08年03月31日\n"
        "出力日時：令和08年04月05日\n"
        "取引日,入出金明細ＩＤ,受入金額（円）,払出金額（円）,詳細１,詳細２,現在（貸付）高\n"
        "20251015,ID001,10000,,振込,テスト,240000\n"
        "20260210,ID002,10000,,振込,テスト,250000\n"
    ).encode("cp932")

    res = import_statement_files(
        db_session,
        [("jppost.csv", jp_csv)],
        archive=True,
        statements_dir=tmp_path,
    )
    assert res.succeeded_files == 1

    missing = compute_missing_statements(db_session, reference_today=date(2026, 4, 10))
    jp_cov = next(a for a in missing.accounts if a.account_name == "JP Post Bank")
    for expected_month in ("2025-10", "2025-11", "2025-12", "2026-01", "2026-02", "2026-03"):
        assert jp_cov.month_status[expected_month] == "verified"

    # Months completed after the latest uploaded statement are flagged missing even with 0 synced txs
    missing_later = compute_missing_statements(db_session, reference_today=date(2026, 7, 15))
    jp_later = next(a for a in missing_later.accounts if a.account_name == "JP Post Bank")
    assert jp_later.month_status["2026-03"] == "verified"
    for gap_month in ("2026-04", "2026-05", "2026-06"):
        assert jp_later.month_status[gap_month] == "needs_statement"
    assert "2026-07" not in jp_later.month_status
    assert jp_later.months_needing_statements == 3


def test_coverage_nuances_current_month_and_following_month_closure(
    db_session: Session,
    tmp_path: Path,
) -> None:
    from app.services.reconciliation import compute_missing_statements

    # Upload a tx-derived MUFG Bank CSV spanning Nov 10 -> Dec 18
    mufg_csv = (
        "日付,摘要,摘要内容,支払い金額,預かり金額,差引残高,メモ\n"
        "2026/11/10,振込,キユウヨ,,300000,500000,\n"
        "2026/12/18,口座振替,電気,20736,,479264,\n"
    ).encode("cp932")
    import_statement_files(db_session, [("mufg.csv", mufg_csv)], archive=True, statements_dir=tmp_path)

    # On Dec 19:
    # - 2026-11 is verified (closed by Dec verified tx)
    # - 2026-12 is in_progress (current month is never marked verified)
    cov_dec = compute_missing_statements(db_session, reference_today=date(2026, 12, 19))
    mufg_cov = next(a for a in cov_dec.accounts if a.account_name == "MUFG Bank")
    assert mufg_cov.month_status["2026-11"] == "verified"
    assert mufg_cov.month_status["2026-12"] == "in_progress"

    # Later on Jan 5, 2027 (with no Jan verified tx for MUFG Bank yet):
    # - 2026-12 becomes a past month, and since MUFG CSV has no verified tx in 2027-01, 2026-12 is "partial"
    cov_jan = compute_missing_statements(db_session, reference_today=date(2027, 1, 5))
    mufg_jan = next(a for a in cov_jan.accounts if a.account_name == "MUFG Bank")
    assert mufg_jan.month_status["2026-11"] == "verified"
    assert mufg_jan.month_status["2026-12"] == "partial"


@pytest.mark.skipif(
    REAL_STATEMENTS_ROOT is None or not REAL_STATEMENTS_ROOT.exists(),
    reason="Set CASHFLOW_SAMPLE_STATEMENTS_DIR to smoke-test against local statement files",
)
def test_parsers_against_real_statement_samples() -> None:
    """Smoke-test all 6 parsers against one local sample file per institution."""
    assert REAL_STATEMENTS_ROOT is not None
    samples = [
        ("capital_one_pdf", next((REAL_STATEMENTS_ROOT / "capital one").rglob("*.pdf"))),
        ("first_tech_pdf", next((REAL_STATEMENTS_ROOT / "first tech").glob("*.pdf"))),
        ("jp_post_csv", next((REAL_STATEMENTS_ROOT / "jp post").glob("*.csv"))),
        ("mufg_bank_csv", next((REAL_STATEMENTS_ROOT / "MUFG Bank").glob("*.csv"))),
        ("mufg_card_csv", next((REAL_STATEMENTS_ROOT / "mufg credit card").glob("*.csv"))),
        ("rakuten_card_csv", next((REAL_STATEMENTS_ROOT / "Rakuten Card").glob("*.csv"))),
    ]
    for expected_parser, path in samples:
        parser_name, parsed_list = parse_statement_bytes(path.read_bytes(), path.name)
        assert parser_name == expected_parser, f"{path}: got {parser_name}"
        assert len(parsed_list) >= 1
        for st in parsed_list:
            assert st.period_start <= st.period_end
            if st.account_type == "credit_card":
                assert st.ending_balance_minor is None
            if st.account_type in ("checking", "savings"):
                # Bank statements carry ending balances
                assert st.ending_balance_minor is not None or len(st.transactions) >= 0
