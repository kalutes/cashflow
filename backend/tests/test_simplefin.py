import base64
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

from app.services.simplefin import claim_setup_token, get_simplefin_access_url, parse_simplefin_response


def test_claim_setup_token_persists_access_url(db_session: Session) -> None:
    claim_url = "https://beta-bridge.simplefin.org/simplefin/claim/TESTTOKEN"
    access_url = "https://user123:pass456@beta-bridge.simplefin.org/simplefin"
    setup_token = base64.b64encode(claim_url.encode("utf-8")).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == claim_url
        return httpx.Response(200, text=access_url)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        claimed = claim_setup_token(db_session, setup_token, client=client)

    assert claimed == access_url
    assert get_simplefin_access_url(db_session) == access_url


def test_parse_simplefin_v2_payload_with_pending_and_partial_error() -> None:
    ts_dec15 = int(datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc).timestamp())
    raw = {
        "errlist": [
            {"code": "auth", "description": "First Tech Federal Credit Union requires MFA re-authentication"}
        ],
        "connections": [
            {"conn_id": "conn-c1", "name": "Capital One"},
            {"conn_id": "conn-ft", "name": "First Tech Federal Credit Union"},
        ],
        "accounts": [
            {
                "id": "acct-c1-venture",
                "conn_id": "conn-c1",
                "name": "Venture X Credit Card",
                "currency": "USD",
                "balance": "-450.25",
                "available-balance": "9549.75",
                "balance-date": ts_dec15,
                "transactions": [
                    {
                        "id": "tx-posted-1",
                        "posted": ts_dec15,
                        "amount": "-24.50",
                        "description": "TRADER JOE'S #123",
                        "payee": "Trader Joe's",
                    },
                    {
                        "id": "tx-pending-1",
                        "posted": 0,
                        "transacted_at": ts_dec15,
                        "amount": "-18.00",
                        "description": "BLUE BOTTLE COFFEE",
                        "pending": True,
                    },
                ],
            },
            {
                "id": "acct-ft-checking",
                "conn_id": "conn-ft",
                "name": "Dividend Rewards Checking",
                "currency": "USD",
                "balance": "5400.00",
                "balance-date": ts_dec15,
                "transactions": [],
            },
        ],
    }

    payload = parse_simplefin_response(raw, tz_name="America/Los_Angeles")
    assert payload.needs_reauth is True
    assert len(payload.institutions) == 2
    inst_by_id = {i.external_id: i for i in payload.institutions}
    assert inst_by_id["conn-c1"].status == "ok"
    assert inst_by_id["conn-ft"].status == "needs_reauth"

    acct_by_id = {a.external_id: a for a in payload.accounts}
    assert acct_by_id["acct-c1-venture"].account_type == "credit_card"
    assert acct_by_id["acct-ft-checking"].account_type == "checking"

    bal_by_id = {b.account_external_id: b for b in payload.balances}
    assert bal_by_id["acct-c1-venture"].balance_minor == -45025
    assert bal_by_id["acct-ft-checking"].balance_minor == 540000

    assert len(payload.transactions) == 2
    by_id = {t.external_id: t for t in payload.transactions}
    assert by_id["tx-posted-1"].status == "posted"
    assert by_id["tx-posted-1"].amount_minor == -2450
    assert by_id["tx-pending-1"].status == "pending"
    assert by_id["tx-pending-1"].posted_date is None
