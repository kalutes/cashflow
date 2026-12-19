from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse, urlunparse
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import ConnectorState, SyncRun, utcnow
from app.schemas import (
    AccountType,
    NormalizedAccount,
    NormalizedBalance,
    NormalizedInstitution,
    NormalizedSyncPayload,
    NormalizedTransaction,
)
from app.services.ingestion import ingest_sync_payload
from app.services.money import decimal_str_to_minor

_REAUTH_ERROR_HINTS = ("reauth", "mfa", "login", "credential", "password", "auth", "connection")


def get_simplefin_access_url(db: Session) -> str | None:
    state = db.get(ConnectorState, "simplefin")
    if state and state.config_json.get("access_url"):
        return str(state.config_json["access_url"]).strip()
    if settings.simplefin_access_url:
        return settings.simplefin_access_url.strip()
    return None


def claim_setup_token(
    db: Session,
    setup_token: str,
    client: httpx.Client | None = None,
) -> str:
    """Exchange a one-time Base64 SimpleFIN Setup Token for a permanent Access URL and persist it."""
    try:
        claim_url = base64.b64decode(setup_token.strip()).decode("utf-8").strip()
    except Exception as exc:
        raise ValueError("Invalid Base64 SimpleFIN Setup Token") from exc

    if not claim_url.startswith("https://"):
        raise ValueError("Decoded SimpleFIN claim URL must use HTTPS")

    owns_client = client is None
    http = client or httpx.Client(timeout=settings.simplefin_timeout_seconds)
    try:
        resp = http.post(claim_url)
        resp.raise_for_status()
        access_url = resp.text.strip()
    finally:
        if owns_client:
            http.close()

    if not access_url.startswith("https://"):
        raise ValueError("SimpleFIN did not return a valid HTTPS Access URL")

    state = db.get(ConnectorState, "simplefin")
    if state is None:
        state = ConnectorState(provider="simplefin", config_json={"access_url": access_url}, cursor_json={})
        db.add(state)
    else:
        cfg = dict(state.config_json or {})
        cfg["access_url"] = access_url
        state.config_json = cfg
        state.updated_at = utcnow()
    db.commit()
    return access_url


def _split_basic_auth_url(access_url: str) -> tuple[str, tuple[str, str] | None]:
    parsed = urlparse(access_url)
    if parsed.username is not None:
        auth = (parsed.username, parsed.password or "")
        netloc = parsed.hostname or ""
        if parsed.port:
            netloc = f"{netloc}:{parsed.port}"
        clean_url = urlunparse(parsed._replace(netloc=netloc))
        return clean_url.rstrip("/"), auth
    return access_url.rstrip("/"), None


def _guess_account_type(inst_name: str, acct_name: str) -> AccountType:
    acct_low = acct_name.lower()
    if any(k in acct_low for k in ("checking", "share draft")):
        return "checking"
    if any(k in acct_low for k in ("savings", "money market", "share savings", "mma")):
        return "savings"
    if any(
        k in acct_low
        for k in ("credit", "card", "visa", "mastercard", "amex", "venture", "savor", "quicksilver")
    ):
        return "credit_card"
    # Fallback to institution name only for explicit card issuers (avoid matching "Credit Union")
    inst_low = inst_name.lower()
    if "credit card" in inst_low:
        return "credit_card"
    return "checking"


def _epoch_to_local_date(epoch: int | None, tz: ZoneInfo, fallback_dt: datetime) -> datetime:
    if epoch and epoch > 0:
        return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(tz)
    return fallback_dt.astimezone(tz)


def parse_simplefin_response(
    data: dict[str, Any],
    tz_name: str | None = None,
) -> NormalizedSyncPayload:
    """Normalize a SimpleFIN Protocol v1/v2 /accounts response into our internal contract."""
    us_tz = ZoneInfo(tz_name or settings.us_local_timezone)
    now_utc = utcnow()

    raw_errors: list[dict[str, Any]] = []
    # Protocol v2 uses `errlist`; v1 uses `errors`
    for err in data.get("errlist") or []:
        if isinstance(err, dict):
            raw_errors.append(err)
        else:
            raw_errors.append({"code": "unknown", "description": str(err)})
    for err in data.get("errors") or []:
        raw_errors.append({"code": "v1_error", "description": str(err)})

    connections_by_id: dict[str, dict[str, Any]] = {}
    for conn in data.get("connections") or []:
        cid = str(conn.get("conn_id") or "")
        if cid:
            connections_by_id[cid] = conn

    inst_map: dict[str, NormalizedInstitution] = {}
    accounts_out: list[NormalizedAccount] = []
    balances_out: list[NormalizedBalance] = []
    transactions_out: list[NormalizedTransaction] = []

    needs_reauth = False
    error_text_all = " ".join(str(e.get("description") or "") for e in raw_errors).lower()

    for acct in data.get("accounts") or []:
        currency = str(acct.get("currency") or "USD").upper()
        if currency not in ("USD", "JPY"):
            continue

        acct_id = str(acct["id"])
        acct_name = str(acct.get("name") or acct_id)

        # Resolve institution from v2 `connections` or v1 `org`
        conn_id = str(acct.get("conn_id") or "")
        org = acct.get("org") or {}
        conn = connections_by_id.get(conn_id, {})

        inst_ext_id = (
            conn_id
            or str(org.get("id") or org.get("domain") or org.get("sfin-url") or org.get("name") or "simplefin-unknown")
        )
        inst_name = str(conn.get("name") or org.get("name") or org.get("domain") or "Unknown US Institution")

        # Check if any error mentions this institution
        inst_status = "ok"
        inst_error: str | None = None
        for err in raw_errors:
            desc = str(err.get("description") or "")
            if inst_name.lower() in desc.lower() or (conn_id and conn_id in desc):
                inst_error = desc
                if any(h in desc.lower() for h in _REAUTH_ERROR_HINTS):
                    inst_status = "needs_reauth"
                    needs_reauth = True
                else:
                    inst_status = "error"

        if inst_ext_id not in inst_map:
            inst_map[inst_ext_id] = NormalizedInstitution(
                provider="simplefin",
                external_id=inst_ext_id,
                name=inst_name,
                region="US",
                status=inst_status,  # type: ignore[arg-type]
                last_error=inst_error,
            )

        acct_type = _guess_account_type(inst_name, acct_name)
        accounts_out.append(
            NormalizedAccount(
                provider="simplefin",
                institution_external_id=inst_ext_id,
                external_id=acct_id,
                name=acct_name,
                account_type=acct_type,
                currency=currency,  # type: ignore[arg-type]
            )
        )

        # Balance snapshot
        bal_epoch = acct.get("balance-date")
        bal_dt_local = _epoch_to_local_date(bal_epoch, us_tz, now_utc)
        bal_minor = decimal_str_to_minor(acct.get("balance", "0"), currency)
        avail_raw = acct.get("available-balance")
        avail_minor = decimal_str_to_minor(avail_raw, currency) if avail_raw is not None else None

        balances_out.append(
            NormalizedBalance(
                account_external_id=acct_id,
                as_of_date=bal_dt_local.date(),
                as_of_at=bal_dt_local.astimezone(timezone.utc),
                balance_minor=bal_minor,
                available_minor=avail_minor,
                currency=currency,  # type: ignore[arg-type]
            )
        )

        # Transactions
        for tx in acct.get("transactions") or []:
            tx_id = str(tx.get("id") or "").strip() or None
            posted_epoch = int(tx.get("posted") or 0)
            transacted_epoch = int(tx.get("transacted_at") or 0)
            is_pending = bool(tx.get("pending")) or posted_epoch == 0

            tx_dt_local = _epoch_to_local_date(
                transacted_epoch or posted_epoch,
                us_tz,
                now_utc,
            )
            posted_date = (
                _epoch_to_local_date(posted_epoch, us_tz, now_utc).date()
                if posted_epoch > 0 and not is_pending
                else None
            )

            raw_desc = str(tx.get("description") or tx.get("payee") or "").strip()
            payee = str(tx.get("payee") or "").strip() or None
            amount_minor = decimal_str_to_minor(tx.get("amount", "0"), currency)

            transactions_out.append(
                NormalizedTransaction(
                    account_external_id=acct_id,
                    provider="simplefin",
                    external_id=tx_id,
                    transacted_date=tx_dt_local.date(),
                    posted_date=posted_date,
                    amount_minor=amount_minor,
                    currency=currency,  # type: ignore[arg-type]
                    raw_description=raw_desc or (payee or "(No description)"),
                    merchant=payee or raw_desc or "(No description)",
                    status="pending" if is_pending else "posted",
                    raw_payload=tx,
                )
            )

    if raw_errors and not needs_reauth and any(h in error_text_all for h in _REAUTH_ERROR_HINTS):
        needs_reauth = True

    return NormalizedSyncPayload(
        provider="simplefin",
        institutions=list(inst_map.values()),
        accounts=accounts_out,
        balances=balances_out,
        transactions=transactions_out,
        errors=raw_errors,
        needs_reauth=needs_reauth,
    )


def sync_simplefin(
    db: Session,
    lookback_days: int = 45,
    include_pending: bool = True,
    trigger: str = "manual",
    client: httpx.Client | None = None,
) -> SyncRun:
    access_url = get_simplefin_access_url(db)
    if not access_url:
        raise ValueError("SimpleFIN is not configured. Claim a Setup Token via POST /api/sync/simplefin/claim first.")

    base_url, auth = _split_basic_auth_url(access_url)
    start_dt = utcnow() - timedelta(days=min(max(lookback_days, 1), 90))
    params: dict[str, Any] = {
        "version": 2,
        "start-date": int(start_dt.timestamp()),
    }
    if include_pending:
        params["pending"] = 1

    owns_client = client is None
    http = client or httpx.Client(timeout=settings.simplefin_timeout_seconds)
    try:
        resp = http.get(f"{base_url}/accounts", params=params, auth=auth)
        if resp.status_code == 403:
            payload = NormalizedSyncPayload(
                provider="simplefin",
                errors=[{"code": "http_403", "description": "SimpleFIN access URL revoked or unauthorized"}],
                needs_reauth=True,
            )
            return ingest_sync_payload(db, payload, trigger=trigger)
        resp.raise_for_status()
        data = resp.json()
    finally:
        if owns_client:
            http.close()

    payload = parse_simplefin_response(data)
    run = ingest_sync_payload(db, payload, trigger=trigger)

    state = db.get(ConnectorState, "simplefin")
    if state is None:
        state = ConnectorState(provider="simplefin", config_json={}, cursor_json={})
        db.add(state)
    cursor = dict(state.cursor_json or {})
    cursor["last_sync_at"] = utcnow().isoformat()
    state.cursor_json = cursor
    state.updated_at = utcnow()
    db.commit()
    return run
