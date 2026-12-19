from datetime import date
from decimal import Decimal

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.schemas import (
    NormalizedAccount,
    NormalizedInstitution,
    NormalizedSyncPayload,
    NormalizedTransaction,
)
from app.services.cashflow import compute_monthly_cashflow
from app.services.fx import FxLookupCache, sync_fx_rates
from app.services.ingestion import ingest_sync_payload


def test_fx_sync_nearest_prior_rate_and_monthly_cashflow(
    db_session: Session,
    api_client: TestClient,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "base": "USD",
                "rates": {
                    "2026-12-04": {"JPY": 150.0},  # Friday
                    "2026-12-11": {"JPY": 155.0},  # Next Friday
                },
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = sync_fx_rates(db_session, start_date=date(2026, 12, 1), client=client)
    assert run.status == "success"
    assert run.tx_inserted == 2

    # Saturday Dec 5 should resolve to Friday Dec 4's rate (150.0)
    cache = FxLookupCache(db_session)
    assert cache.rate_on_or_before(date(2026, 12, 5)) == Decimal("150.0")
    assert cache.rate_on_or_before(date(2026, 12, 14)) == Decimal("155.0")

    payload = NormalizedSyncPayload(
        provider="manual",
        institutions=[
            NormalizedInstitution(provider="manual", external_id="us", name="US Bank", region="US"),
            NormalizedInstitution(provider="manual", external_id="jp", name="JP Bank", region="JP"),
        ],
        accounts=[
            NormalizedAccount(
                provider="manual",
                institution_external_id="us",
                external_id="us-1",
                name="US Checking",
                account_type="checking",
                currency="USD",
            ),
            NormalizedAccount(
                provider="manual",
                institution_external_id="jp",
                external_id="jp-1",
                name="JP Checking",
                account_type="checking",
                currency="JPY",
            ),
        ],
        transactions=[
            # Income $1,000 on Dec 5 (rate 150 -> ¥150,000)
            NormalizedTransaction(
                account_external_id="us-1",
                provider="manual",
                external_id="u1",
                transacted_date=date(2026, 12, 5),
                posted_date=date(2026, 12, 5),
                amount_minor=100000,
                currency="USD",
                raw_description="PAYROLL",
                status="posted",
            ),
            # Expense ¥31,000 on Dec 14 (rate 155 -> -$200.00)
            NormalizedTransaction(
                account_external_id="jp-1",
                provider="manual",
                external_id="j1",
                transacted_date=date(2026, 12, 14),
                posted_date=date(2026, 12, 14),
                amount_minor=-31000,
                currency="JPY",
                raw_description="スーパー",
                status="posted",
            ),
            # Transfer (must be excluded from cashflow)
            NormalizedTransaction(
                account_external_id="jp-1",
                provider="manual",
                external_id="j2",
                transacted_date=date(2026, 12, 14),
                posted_date=date(2026, 12, 14),
                amount_minor=-50000,
                currency="JPY",
                raw_description="振替",
                is_transfer=True,
                status="posted",
            ),
        ],
    )
    ingest_sync_payload(db_session, payload)

    cf = compute_monthly_cashflow(db_session)
    assert len(cf.by_month_unified) == 1
    dec = cf.by_month_unified[0]
    assert dec["month"] == "2026-12"
    assert dec["income_usd"] == Decimal("1000.00")
    assert dec["expense_usd"] == Decimal("-200.00")
    assert dec["net_usd"] == Decimal("800.00")
    assert dec["income_jpy"] == Decimal("150000")
    assert dec["expense_jpy"] == Decimal("-31000")
    assert dec["net_jpy"] == Decimal("119000")

    # Verify REST API endpoint works end-to-end
    resp = api_client.get("/api/cashflow/monthly")
    assert resp.status_code == 200
    body = resp.json()
    assert body["by_month_unified"][0]["month"] == "2026-12"
