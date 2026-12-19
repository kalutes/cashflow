from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, sync_playwright

from collector.parser import (
    detect_login_or_challenge_page,
    parse_accounts_page,
    parse_cf_page,
    parse_portfolio_balances,
)
from collector.session import STORAGE_STATE_FILE

logger = logging.getLogger(__name__)

MF_BASE_URL = "https://moneyforward.com"
HEADLESS = os.environ.get("MF_HEADLESS", "true").lower() != "false"
REQUEST_DELAY_MS = int(os.environ.get("MF_REQUEST_DELAY_MS", "1500"))


def _open_context(playwright: Any, state_file: Path) -> tuple[Any, BrowserContext]:
    browser = playwright.chromium.launch(headless=HEADLESS)
    kwargs: dict[str, Any] = {
        "locale": "ja-JP",
        "timezone_id": "Asia/Tokyo",
        "viewport": {"width": 1366, "height": 900},
    }
    if state_file.exists():
        kwargs["storage_state"] = str(state_file)
    context = browser.new_context(**kwargs)
    return browser, context


def _persist_context_state(context: BrowserContext, state_file: Path) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".json.tmp")
    context.storage_state(path=str(tmp))
    tmp.replace(state_file)


def _goto_and_check_auth(page: Page, path: str) -> tuple[str, str | None]:
    page.goto(f"{MF_BASE_URL}{path}", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(REQUEST_DELAY_MS)
    html = page.content()
    auth_err = detect_login_or_challenge_page(page.url, html)
    return html, auth_err


def run_refresh_pass(state_file: Path = STORAGE_STATE_FILE) -> dict[str, Any]:
    """Pass 1: Trigger Money Forward ME upstream account refreshes (needed on Free tier)."""
    if not state_file.exists():
        return {"status": "needs_reauth", "triggered": 0, "error": "No Money Forward session cookies uploaded yet"}

    with sync_playwright() as p:
        browser, context = _open_context(p, state_file)
        try:
            page = context.new_page()
            _html, auth_err = _goto_and_check_auth(page, "/accounts")
            if auth_err:
                return {"status": "needs_reauth", "triggered": 0, "error": auth_err}

            # Look for per-account update buttons/links on /accounts
            selectors = [
                'table#account-table input[type="submit"][value*="更新"]',
                'table#account-table a[href*="update"]',
                'a[data-disable-with*="更新"]',
                'button:has-text("更新")',
            ]
            triggered = 0
            for sel in selectors:
                loc = page.locator(sel)
                count = loc.count()
                if count > 0:
                    for i in range(count):
                        try:
                            btn = loc.nth(i)
                            if btn.is_visible() and btn.is_enabled():
                                btn.click(timeout=5000)
                                triggered += 1
                                page.wait_for_timeout(REQUEST_DELAY_MS)
                        except Exception as exc:
                            logger.warning("Refresh click %d failed: %s", i, exc)
                    break

            _persist_context_state(context, state_file)
            return {"status": "ok", "triggered": triggered}
        finally:
            context.close()
            browser.close()


def run_scrape_pass(
    months_back: int = 2,
    trigger_refresh: bool = False,
    state_file: Path = STORAGE_STATE_FILE,
) -> dict[str, Any]:
    """Pass 2: Extract institutions, balances (/accounts + /bs/portfolio), and transactions (/cf)."""
    if not state_file.exists():
        return {
            "provider": "moneyforward",
            "institutions": [],
            "accounts": [],
            "balances": [],
            "transactions": [],
            "errors": [{"code": "no_session", "description": "No Money Forward session cookies uploaded yet"}],
            "needs_reauth": True,
        }

    now = datetime.now(timezone.utc)
    with sync_playwright() as p:
        browser, context = _open_context(p, state_file)
        try:
            page = context.new_page()

            # 1. /accounts
            accounts_html, auth_err = _goto_and_check_auth(page, "/accounts")
            if auth_err:
                return {
                    "provider": "moneyforward",
                    "institutions": [],
                    "accounts": [],
                    "balances": [],
                    "transactions": [],
                    "errors": [{"code": "needs_reauth", "description": auth_err}],
                    "needs_reauth": True,
                }

            if trigger_refresh:
                for sel in ('table#account-table input[type="submit"][value*="更新"]', 'table#account-table a[href*="update"]'):
                    loc = page.locator(sel)
                    if loc.count() > 0:
                        for i in range(loc.count()):
                            try:
                                if loc.nth(i).is_visible():
                                    loc.nth(i).click(timeout=5000)
                                    page.wait_for_timeout(REQUEST_DELAY_MS)
                            except Exception:
                                pass
                        break
                page.wait_for_timeout(5000)
                accounts_html, auth_err = _goto_and_check_auth(page, "/accounts")
                if auth_err:
                    return {
                        "provider": "moneyforward",
                        "institutions": [],
                        "accounts": [],
                        "balances": [],
                        "transactions": [],
                        "errors": [{"code": "needs_reauth", "description": auth_err}],
                        "needs_reauth": True,
                    }

            institutions, accounts, balances, name_to_ext_id = parse_accounts_page(accounts_html, as_of_dt=now)

            # 2. /bs/portfolio (enriches balances for credit card liabilities + bank deposits)
            try:
                portfolio_html, port_auth_err = _goto_and_check_auth(page, "/bs/portfolio")
                if not port_auth_err:
                    port_balances = parse_portfolio_balances(portfolio_html, name_to_ext_id, as_of_dt=now)
                    bal_by_acct = {b["account_external_id"]: b for b in balances}
                    for pb in port_balances:
                        bal_by_acct[pb["account_external_id"]] = pb
                    balances = list(bal_by_acct.values())
            except Exception as exc:
                logger.warning("Portfolio balance enrichment skipped: %s", exc)

            # 3. /cf across current + previous months
            cf_html, cf_auth_err = _goto_and_check_auth(page, "/cf")
            if cf_auth_err:
                return {
                    "provider": "moneyforward",
                    "institutions": institutions,
                    "accounts": accounts,
                    "balances": balances,
                    "transactions": [],
                    "errors": [{"code": "needs_reauth", "description": cf_auth_err}],
                    "needs_reauth": True,
                }

            # Money Forward persists the last viewed /cf month in the session cookie.
            # Always jump back to "今月" (.fc-button-today) so scrapes never drift backward.
            today_btn = page.locator(".fc-button-today").first
            if today_btn.count() > 0 and today_btn.is_visible():
                cls = today_btn.get_attribute("class") or ""
                if "disabled" not in cls.lower():
                    today_btn.click(timeout=10000)
                    page.wait_for_timeout(REQUEST_DELAY_MS + 1000)
                    cf_html = page.content()

            all_txs: list[dict[str, Any]] = []
            inst_by_id = {i["external_id"]: i for i in institutions}
            acct_by_id = {a["external_id"]: a for a in accounts}

            for month_idx in range(max(months_back, 1)):
                if month_idx > 0:
                    prev_btn = page.locator(".fc-button-prev, .js-prev-month").first
                    if prev_btn.count() == 0 or not prev_btn.is_visible():
                        break
                    prev_btn.click(timeout=10000)
                    page.wait_for_timeout(REQUEST_DELAY_MS + 1000)
                    cf_html = page.content()

                txs, disc_insts, disc_accts = parse_cf_page(cf_html, name_to_ext_id)
                all_txs.extend(txs)
                for di in disc_insts:
                    inst_by_id.setdefault(di["external_id"], di)
                for da in disc_accts:
                    acct_by_id.setdefault(da["external_id"], da)

            # Reset Money Forward's server-side /cf view back to current month
            if months_back > 1 and today_btn.count() > 0 and today_btn.is_visible():
                try:
                    today_btn.click(timeout=5000)
                    page.wait_for_timeout(800)
                except Exception:
                    pass

            _persist_context_state(context, state_file)

            errors: list[dict[str, Any]] = []
            for inst in inst_by_id.values():
                if inst["status"] != "ok" and inst.get("last_error"):
                    errors.append({"code": inst["status"], "description": inst["last_error"]})

            return {
                "provider": "moneyforward",
                "institutions": list(inst_by_id.values()),
                "accounts": list(acct_by_id.values()),
                "balances": balances,
                "transactions": all_txs,
                "errors": errors,
                "needs_reauth": False,
            }
        finally:
            context.close()
            browser.close()
