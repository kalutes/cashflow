from __future__ import annotations

import logging
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings
from app.db import SessionLocal
from app.services.fx import sync_fx_rates
from app.services.moneyforward import sync_moneyforward, trigger_moneyforward_refresh
from app.services.simplefin import get_simplefin_access_url, sync_simplefin

logger = logging.getLogger(__name__)


def _job_fx_sync() -> None:
    with SessionLocal() as db:
        try:
            sync_fx_rates(db, trigger="scheduled")
        except Exception:
            logger.exception("Scheduled FX sync failed")


def _job_simplefin_sync() -> None:
    with SessionLocal() as db:
        if not get_simplefin_access_url(db):
            logger.info("Skipping scheduled SimpleFIN sync (not configured)")
            return
        try:
            sync_simplefin(db, lookback_days=45, include_pending=True, trigger="scheduled")
        except Exception:
            logger.exception("Scheduled SimpleFIN sync failed")


def _job_mf_refresh() -> None:
    try:
        res = trigger_moneyforward_refresh()
        logger.info("Scheduled Money Forward refresh pass completed: %s", res)
    except Exception:
        logger.exception("Scheduled Money Forward refresh pass failed")


def _job_mf_scrape() -> None:
    with SessionLocal() as db:
        try:
            sync_moneyforward(db, months_back=2, trigger_refresh=False, trigger="scheduled")
        except Exception:
            logger.exception("Scheduled Money Forward scrape pass failed")


def build_scheduler() -> BackgroundScheduler:
    tz = ZoneInfo(settings.sync_timezone)
    scheduler = BackgroundScheduler(timezone=tz)

    # Pass 1: trigger Money Forward ME Free account refreshes at 05:30 local
    scheduler.add_job(
        _job_mf_refresh,
        CronTrigger(hour=5, minute=30, timezone=tz),
        id="mf_refresh_pass",
        replace_existing=True,
        max_instances=1,
    )
    # Pass 2: scrape Money Forward ME balances + transactions at 06:00 local
    scheduler.add_job(
        _job_mf_scrape,
        CronTrigger(hour=6, minute=0, timezone=tz),
        id="mf_scrape_pass",
        replace_existing=True,
        max_instances=1,
    )
    # US SimpleFIN poll once daily at 06:00 local
    scheduler.add_job(
        _job_simplefin_sync,
        CronTrigger(hour=6, minute=0, timezone=tz),
        id="simplefin_daily",
        replace_existing=True,
        max_instances=1,
    )
    # Daily ECB USD/JPY FX rate update at 06:05 local
    scheduler.add_job(
        _job_fx_sync,
        CronTrigger(hour=6, minute=5, timezone=tz),
        id="fx_daily",
        replace_existing=True,
        max_instances=1,
    )
    return scheduler
