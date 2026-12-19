from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

JST = ZoneInfo("Asia/Tokyo")

_YEN_RE = re.compile(r"([+−△▲-]?)\s*([0-9,]+)\s*円?")
_DATE_FULL_RE = re.compile(r"(\d{4})[/年.-](\d{1,2})[/月.-](\d{1,2})")
_DATE_MD_RE = re.compile(r"(\d{1,2})/(\d{1,2})")
_ACCOUNT_SHOW_ID_RE = re.compile(r"/accounts/show(?:_manual)?/([^/?#]+)")
_TX_ID_RE = re.compile(r"(\d+)")

_CC_KEYWORDS = (
    "カード",
    "クレジット",
    "credit",
    "card",
    "visa",
    "mastercard",
    "jcb",
    "amex",
    "楽天カード",
    "paypayカード",
    "mufgカード",
    "三菱ufjカード",
    "ニコス",
)

_REAUTH_STATUS_HINTS = ("認証", "再設定", "パスワード", "ログイン", "ワンタイム", "期限切れ", "再連携")
_ERROR_STATUS_HINTS = ("エラー", "失敗", "取得できません", "メンテナンス", "異常")


def normalize_name(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "")).strip()


def slug_id(prefix: str, name: str) -> str:
    norm = normalize_name(name).lower()
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{digest}"


def parse_yen_int(raw: str) -> int | None:
    """Parse Japanese yen strings like '-1,500円', '△3,200円', '+250,000円' into signed int yen."""
    norm = unicodedata.normalize("NFKC", raw or "").replace("\u2212", "-").replace("−", "-").strip()
    if not norm or norm in ("-", "―", "—"):
        return None
    m = _YEN_RE.search(norm)
    if not m:
        return None
    sign_str, digits = m.group(1), m.group(2)
    val = int(digits.replace(",", ""))
    if sign_str in ("-", "△", "▲"):
        return -val
    return val


def guess_jp_account_type(name: str, section_hint: str = "") -> str:
    low = f"{normalize_name(name)} {section_hint}".lower()
    if any(k in low for k in _CC_KEYWORDS) or "liability" in low or "負債" in low:
        return "credit_card"
    if "定期" in low or "貯蓄" in low or "savings" in low:
        return "savings"
    if "財布" in low or "現金" in low or "cash" in low:
        return "cash"
    return "checking"


def detect_login_or_challenge_page(url: str, html: str) -> str | None:
    """Return a reason string if Money Forward redirected to login / 2FA / CAPTCHA."""
    low_url = (url or "").lower()
    if any(p in low_url for p in ("id.moneyforward.com", "/sign_in", "/users/sign_in", "/two_factor", "/mfa")):
        return f"Redirected to Money Forward authentication page ({url})"
    low_html = (html or "").lower()
    if "recaptcha" in low_html and "sign_in" in low_html:
        return "Money Forward login/CAPTCHA challenge detected"
    if "メールアドレスでログイン" in html or "確認コードを入力" in html or "ワンタイムパスワード" in html:
        return "Money Forward login or 2FA verification required"
    return None


def parse_accounts_page(
    html: str,
    as_of_dt: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """Parse Money Forward ME /accounts page.

    Returns (institutions, accounts, balances, name_to_account_ext_id).
    """
    now = (as_of_dt or datetime.now(timezone.utc)).astimezone(JST)
    soup = BeautifulSoup(html, "lxml")

    institutions: list[dict[str, Any]] = []
    accounts: list[dict[str, Any]] = []
    balances: list[dict[str, Any]] = []
    name_to_ext_id: dict[str, str] = {}

    # Money Forward renders linked institutions in table#account-table or section.accounts tables
    rows = soup.select("table#account-table tbody tr, table.account-table tbody tr, tr.account")
    if not rows:
        # Fallback: scan any table row containing an /accounts/show link
        rows = [
            tr
            for tr in soup.select("tr")
            if tr.select_one('a[href*="/accounts/show"]') is not None
        ]

    seen_ids: set[str] = set()
    for tr in rows:
        link = tr.select_one('a[href*="/accounts/show"]')
        if link is None:
            continue
        href = str(link.get("href") or "")
        m = _ACCOUNT_SHOW_ID_RE.search(href)
        ext_id = f"mf-{m.group(1)}" if m else slug_id("mf-inst", link.get_text(" ", strip=True))
        if ext_id in seen_ids:
            continue
        seen_ids.add(ext_id)

        name = normalize_name(link.get_text(" ", strip=True))
        if not name:
            continue

        row_text = normalize_name(tr.get_text(" ", strip=True))
        # Inspect status cell/badge
        status_el = tr.select_one(".account-status, .status, td.status, .error, .alert")
        status_text = normalize_name(status_el.get_text(" ", strip=True)) if status_el else row_text

        status = "ok"
        last_error: str | None = None
        if any(h in status_text for h in _REAUTH_STATUS_HINTS):
            status = "needs_reauth"
            last_error = f"Money Forward upstream connection requires re-auth: {name}"
        elif any(h in status_text for h in _ERROR_STATUS_HINTS):
            status = "error"
            last_error = f"Money Forward upstream sync error: {name}"

        acct_type = guess_jp_account_type(name)
        institutions.append(
            {
                "provider": "moneyforward",
                "external_id": ext_id,
                "name": name,
                "region": "JP",
                "status": status,
                "last_error": last_error,
            }
        )
        accounts.append(
            {
                "provider": "moneyforward",
                "institution_external_id": ext_id,
                "external_id": ext_id,
                "name": name,
                "account_type": acct_type,
                "currency": "JPY",
            }
        )
        name_to_ext_id[name] = ext_id

        # Extract balance for bank accounts only (skip credit cards)
        if acct_type != "credit_card":
            bal_el = tr.select_one("td.number, td.amount, td.balance, .total-amount")
            bal_yen = parse_yen_int(bal_el.get_text(" ", strip=True)) if bal_el else None
            if bal_yen is None:
                for td in tr.select("td"):
                    txt = td.get_text(" ", strip=True)
                    if "円" in txt:
                        bal_yen = parse_yen_int(txt)
                        if bal_yen is not None:
                            break
            if bal_yen is not None:
                balances.append(
                    {
                        "account_external_id": ext_id,
                        "as_of_date": now.date().isoformat(),
                        "as_of_at": now.astimezone(timezone.utc).isoformat(),
                        "balance_minor": bal_yen,
                        "available_minor": None,
                        "currency": "JPY",
                    }
                )

    return institutions, accounts, balances, name_to_ext_id


def parse_portfolio_balances(
    html: str,
    name_to_ext_id: dict[str, str],
    as_of_dt: datetime | None = None,
) -> list[dict[str, Any]]:
    """Optionally enrich/override balances from Money Forward /bs/portfolio (deposits + liabilities)."""
    now = (as_of_dt or datetime.now(timezone.utc)).astimezone(JST)
    soup = BeautifulSoup(html, "lxml")
    out: list[dict[str, Any]] = []

    section_specs = [
        ("#portfolio_det_depo table tbody tr", False),  # Bank deposits only (no credit card liabilities)
    ]
    for selector, is_liability in section_specs:
        for tr in soup.select(selector):
            tds = tr.select("td")
            if len(tds) < 2:
                continue
            row_cells = [normalize_name(td.get_text(" ", strip=True)) for td in tds]
            # Find matching known account name in any cell
            matched_ext_id: str | None = None
            for cell in row_cells:
                if cell in name_to_ext_id:
                    matched_ext_id = name_to_ext_id[cell]
                    break
                for known_name, ext_id in name_to_ext_id.items():
                    if known_name in cell or cell in known_name:
                        matched_ext_id = ext_id
                        break
                if matched_ext_id:
                    break
            if not matched_ext_id:
                continue

            bal_yen: int | None = None
            for cell in row_cells:
                if "円" in cell:
                    bal_yen = parse_yen_int(cell)
                    if bal_yen is not None:
                        break
            if bal_yen is None:
                continue
            if is_liability and bal_yen > 0:
                bal_yen = -bal_yen

            out.append(
                {
                    "account_external_id": matched_ext_id,
                    "as_of_date": now.date().isoformat(),
                    "as_of_at": now.astimezone(timezone.utc).isoformat(),
                    "balance_minor": bal_yen,
                    "available_minor": None,
                    "currency": "JPY",
                }
            )
    return out


def _extract_cf_period(soup: BeautifulSoup, fallback_year: int, fallback_month: int) -> tuple[int, int]:
    """Read the displayed YYYY/MM header on /cf (e.g., '2026/12/01 - 2026/12/31')."""
    header = soup.select_one(".fc-header-title h2, .fc-header-title, h2.month-title, .date_range")
    if header:
        text = normalize_name(header.get_text(" ", strip=True))
        m = _DATE_FULL_RE.search(text)
        if m:
            return int(m.group(1)), int(m.group(2))
    return fallback_year, fallback_month


def _resolve_cf_date(raw_date: str, period_year: int, period_month: int) -> date | None:
    norm = normalize_name(raw_date)
    m_full = _DATE_FULL_RE.search(norm)
    if m_full:
        return date(int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3)))
    m_md = _DATE_MD_RE.search(norm)
    if m_md:
        month, day = int(m_md.group(1)), int(m_md.group(2))
        year = period_year
        # Handle Dec/Jan wrap-around if custom billing cutoff spans year boundary
        if period_month == 1 and month == 12:
            year -= 1
        elif period_month == 12 and month == 1:
            year += 1
        return date(year, month, day)
    return None


def parse_cf_page(
    html: str,
    name_to_ext_id: dict[str, str],
    fallback_date: date | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Money Forward ME /cf transaction list HTML.

    Returns (transactions, discovered_institutions, discovered_accounts).
    """
    ref = fallback_date or datetime.now(JST).date()
    soup = BeautifulSoup(html, "lxml")
    period_year, period_month = _extract_cf_period(soup, ref.year, ref.month)

    transactions: list[dict[str, Any]] = []
    discovered_institutions: list[dict[str, Any]] = []
    discovered_accounts: list[dict[str, Any]] = []
    seen_discovered: set[str] = set()

    rows = soup.select("table#cf-detail-table tbody tr.transaction_list, tr.transaction_list")
    for tr in rows:
        # Extract stable Money Forward transaction ID
        tx_id: str | None = None
        row_id_attr = str(tr.get("id") or "")
        if row_id_attr:
            m_id = _TX_ID_RE.search(row_id_attr)
            if m_id:
                tx_id = f"mf-tx-{m_id.group(1)}"
        if tx_id is None:
            data_id = tr.get("data-id") or tr.get("data-transaction-id")
            if data_id:
                tx_id = f"mf-tx-{data_id}"
        if tx_id is None:
            hidden_id = tr.select_one('input[name="user_asset_act[id]"]')
            if hidden_id and hidden_id.get("value"):
                tx_id = f"mf-tx-{hidden_id['value']}"

        # Date
        date_el = tr.select_one("td.date")
        if date_el is None:
            continue
        tx_date = _resolve_cf_date(date_el.get_text(" ", strip=True), period_year, period_month)
        if tx_date is None:
            continue

        # Description / Merchant
        content_el = tr.select_one("td.content")
        raw_desc = normalize_name(content_el.get_text(" ", strip=True)) if content_el else ""
        if not raw_desc:
            raw_desc = "(Money Forward)"

        # Amount
        amount_el = tr.select_one("td.amount")
        if amount_el is None:
            continue
        amount_text = normalize_name(amount_el.get_text(" ", strip=True))
        amount_yen = parse_yen_int(amount_text)
        if amount_yen is None:
            continue

        # Transfer detection
        row_classes = " ".join(tr.get("class") or [])
        is_transfer = (
            "transfer" in row_classes.lower()
            or "振替" in amount_text
            or tr.select_one(".icon-transfer, .btn-transfer, a.transfer") is not None
        )

        # Institution / Account cell
        acct_el = tr.select_one("td.note, td.institution, td.account")
        acct_name = normalize_name(acct_el.get_text(" ", strip=True)) if acct_el else ""
        if not acct_name:
            # Some Money Forward themes put the institution in the 4th <td> (index 3)
            tds = tr.select("td")
            if len(tds) >= 5:
                acct_name = normalize_name(tds[4].get_text(" ", strip=True))

        acct_ext_id = name_to_ext_id.get(acct_name)
        if acct_ext_id is None:
            # Fuzzy substring match against known accounts
            for known_name, ext_id in name_to_ext_id.items():
                if known_name and acct_name and (known_name in acct_name or acct_name in known_name):
                    acct_ext_id = ext_id
                    break
        if acct_ext_id is None:
            fallback_name = acct_name or "Money Forward Unassigned"
            acct_ext_id = slug_id("mf-acct", fallback_name)
            name_to_ext_id[fallback_name] = acct_ext_id
            if acct_ext_id not in seen_discovered:
                seen_discovered.add(acct_ext_id)
                acct_type = guess_jp_account_type(fallback_name)
                discovered_institutions.append(
                    {
                        "provider": "moneyforward",
                        "external_id": acct_ext_id,
                        "name": fallback_name,
                        "region": "JP",
                        "status": "ok",
                        "last_error": None,
                    }
                )
                discovered_accounts.append(
                    {
                        "provider": "moneyforward",
                        "institution_external_id": acct_ext_id,
                        "external_id": acct_ext_id,
                        "name": fallback_name,
                        "account_type": acct_type,
                        "currency": "JPY",
                    }
                )

        # Category (large / middle)
        lctg = tr.select_one("td.lctg")
        mctg = tr.select_one("td.mctg")
        cat_parts = [
            normalize_name(el.get_text(" ", strip=True))
            for el in (lctg, mctg)
            if el is not None and normalize_name(el.get_text(" ", strip=True))
        ]
        source_cat = " / ".join(cat_parts) if cat_parts else None

        transactions.append(
            {
                "account_external_id": acct_ext_id,
                "provider": "moneyforward",
                "external_id": tx_id,
                "transacted_date": tx_date.isoformat(),
                "posted_date": tx_date.isoformat(),
                "amount_minor": amount_yen,
                "currency": "JPY",
                "raw_description": raw_desc,
                "merchant": raw_desc,
                "status": "posted",
                "is_transfer": is_transfer,
                "source_category": source_cat,
                "raw_payload": {
                    "mf_id": tx_id,
                    "date_raw": normalize_name(date_el.get_text(" ", strip=True)),
                    "amount_raw": amount_text,
                    "account_name": acct_name,
                    "source_category": source_cat,
                    "is_transfer": is_transfer,
                },
            }
        )

    return transactions, discovered_institutions, discovered_accounts
