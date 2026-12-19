from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import FxRate, SyncRun, utcnow

FRANKFURTER_BASE_URL = "https://api.frankfurter.dev/v1"


def upsert_fx_rates(
    db: Session,
    rates_by_date: dict[date, Decimal],
    base_currency: str = "USD",
    quote_currency: str = "JPY",
    source: str = "frankfurter",
) -> tuple[int, int]:
    """Upsert daily FX rates. Returns (inserted, updated)."""
    inserted = 0
    updated = 0
    for rate_date, rate_val in sorted(rates_by_date.items()):
        existing = db.get(FxRate, (rate_date, base_currency, quote_currency))
        if existing is None:
            db.add(
                FxRate(
                    rate_date=rate_date,
                    base_currency=base_currency,
                    quote_currency=quote_currency,
                    rate=rate_val,
                    source=source,
                )
            )
            inserted += 1
        elif existing.rate != rate_val:
            existing.rate = rate_val
            existing.source = source
            updated += 1
    return inserted, updated


def sync_fx_rates(
    db: Session,
    start_date: date | None = None,
    trigger: str = "manual",
    client: httpx.Client | None = None,
) -> SyncRun:
    """Fetch USD->JPY daily rates from Frankfurter (ECB). Backfills from 2024-01-01 if table is empty."""
    run = SyncRun(provider="fx", trigger=trigger, status="running")
    db.add(run)
    db.commit()

    try:
        if start_date is None:
            latest = db.execute(
                select(FxRate.rate_date)
                .where(FxRate.base_currency == "USD", FxRate.quote_currency == "JPY")
                .order_by(desc(FxRate.rate_date))
                .limit(1)
            ).scalar_one_or_none()
            if latest is None:
                start_date = date(2024, 1, 1)
            else:
                # Re-fetch last 7 days to catch any late ECB revisions
                start_date = latest - timedelta(days=7)

        url = f"{FRANKFURTER_BASE_URL}/{start_date.isoformat()}.."
        params = {"base": "USD", "symbols": "JPY"}

        owns_client = client is None
        http = client or httpx.Client(timeout=settings.fx_timeout_seconds)
        try:
            resp = http.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
        finally:
            if owns_client:
                http.close()

        rates_by_date: dict[date, Decimal] = {}
        raw_rates = data.get("rates", {})
        # Time-series response: {"rates": {"2026-01-02": {"JPY": 155.12}, ...}}
        # Single-day fallback: {"date": "2026-01-02", "rates": {"JPY": 155.12}}
        if "JPY" in raw_rates and not isinstance(raw_rates["JPY"], dict):
            rates_by_date[date.fromisoformat(data["date"])] = Decimal(str(raw_rates["JPY"]))
        else:
            for d_str, pair in raw_rates.items():
                if isinstance(pair, dict) and "JPY" in pair:
                    rates_by_date[date.fromisoformat(d_str)] = Decimal(str(pair["JPY"]))

        inserted, updated = upsert_fx_rates(db, rates_by_date)
        run.status = "success"
        run.tx_inserted = inserted
        run.tx_updated = updated
        run.finished_at = utcnow()
        db.commit()
        return run
    except Exception as exc:
        run.status = "failed"
        run.error_summary = str(exc)
        run.finished_at = utcnow()
        db.commit()
        raise


class FxLookupCache:
    """In-memory sorted lookup for nearest-prior-date USD/JPY rates (handles weekends/holidays)."""

    def __init__(self, db: Session) -> None:
        rows = db.execute(
            select(FxRate.rate_date, FxRate.rate)
            .where(FxRate.base_currency == "USD", FxRate.quote_currency == "JPY")
            .order_by(FxRate.rate_date.asc())
        ).all()
        self._dates: list[date] = [r[0] for r in rows]
        self._rates: list[Decimal] = [r[1] for r in rows]

    @property
    def latest(self) -> Decimal | None:
        return self._rates[-1] if self._rates else None

    def rate_on_or_before(self, target_date: date) -> Decimal | None:
        if not self._dates:
            return None
        # Binary search for rightmost rate_date <= target_date
        lo, hi = 0, len(self._dates) - 1
        idx = -1
        while lo <= hi:
            mid = (lo + hi) // 2
            if self._dates[mid] <= target_date:
                idx = mid
                lo = mid + 1
            else:
                hi = mid - 1
        if idx >= 0:
            return self._rates[idx]
        # If transaction predates our earliest FX rate, fall back to earliest available rate
        return self._rates[0]
