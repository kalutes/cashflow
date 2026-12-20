from __future__ import annotations

import re
from datetime import date

from app.parsers.base import (
    ParsedStatement,
    ParsedStatementTx,
    extract_pdf_text,
    is_pdf_bytes,
)
from app.services.money import clean_merchant, decimal_str_to_minor

_MONTH_MAP = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}

_CYCLE_RE = re.compile(
    r"([A-Za-z]{3})\s+(\d{1,2}),\s+(\d{4})\s*-\s*([A-Za-z]{3})\s+(\d{1,2}),\s+(\d{4})"
)
_ENDING_RE = re.compile(r"(?:ending in|Account ending in)\s*(\d{4})", re.IGNORECASE)
_HASH4_RE = re.compile(r"#(\d{4}):")
_USER_SECTION_RE = re.compile(
    r"^\s*([A-Z\s.'-]+?)\s+#(\d{4}):\s*(Payments,\s*Credits\s*and\s*Adjustments|Transactions)"
)
_PAYMENT_LINE_RE = re.compile(
    r"^\s*([A-Za-z]{3}\s+\d{1,2})\s+([A-Za-z]{3}\s+\d{1,2})\s+(.+?)\s+-\s*\$([0-9,]+\.\d{2})\s*$"
)
_TX_LINE_RE = re.compile(
    r"^\s*([A-Za-z]{3}\s+\d{1,2})\s+([A-Za-z]{3}\s+\d{1,2})\s+(.+?)\s+(-?\s*\$[0-9,]+\.\d{2})\s*$"
)
_FEE_LINE_RE = re.compile(
    r"^\s*([A-Za-z]{3}\s+\d{1,2})\s+([A-Za-z]{3}\s+\d{1,2})\s+(.+?)\s+\$([0-9,]+\.\d{2})\s*$"
)
_FX_RATE_RE = re.compile(r"^([0-9.]+)\s+Exchange Rate", re.IGNORECASE)


class CapitalOnePdfParser:
    name = "capital_one_pdf"

    def can_parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> bool:
        if not is_pdf_bytes(raw_bytes):
            return False
        try:
            header = extract_pdf_text(raw_bytes, text_cache, first_page_only=True)
        except ValueError:
            return False
        has_brand = any(k in header for k in ("Capital One", "capitalone.com", "CAPITAL ONE", "Venture"))
        has_stmt = any(k in header for k in ("ending in", "Billing Cycle", "Payment Information"))
        return has_brand and has_stmt

    def parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> list[ParsedStatement]:
        text = extract_pdf_text(raw_bytes, text_cache, first_page_only=False)

        ending_m = _ENDING_RE.search(text) or _HASH4_RE.search(text)
        base_last4 = ending_m.group(1) if ending_m else None

        is_venture_one = "VentureOne" in text or "VENTUREONE" in text
        if is_venture_one:
            statement_key = "capital-one-venture-one"
            acct_name = f"Capital One VentureOne (..{base_last4})" if base_last4 else "Capital One VentureOne"
        else:
            statement_key = "capital-one-venture-x"
            acct_name = f"Capital One Venture X (..{base_last4})" if base_last4 else "Capital One Venture X"

        cycle_m = _CYCLE_RE.search(text)
        if not cycle_m:
            raise ValueError("Could not find Capital One billing cycle in PDF")

        s_mon_s, s_day_s, s_yr_s, e_mon_s, e_day_s, e_yr_s = cycle_m.groups()
        start_year, end_year = int(s_yr_s), int(e_yr_s)
        start_month = _MONTH_MAP.get(s_mon_s, 1)
        end_month = _MONTH_MAP.get(e_mon_s, 1)
        period_start = date(start_year, start_month, int(s_day_s))
        period_end = date(end_year, end_month, int(e_day_s))

        def resolve_md(mmm_dd: str) -> date:
            parts = mmm_dd.strip().split()
            m = _MONTH_MAP.get(parts[0], end_month)
            d = int(parts[1])
            yr = end_year
            if start_year != end_year and m >= start_month:
                yr = start_year
            return date(yr, m, d)

        lines = text.splitlines()
        current_user: str | None = None
        current_card_last4 = base_last4
        section = "NONE"
        txs: list[ParsedStatementTx] = []

        for idx, line in enumerate(lines):
            user_m = _USER_SECTION_RE.match(line)
            if user_m:
                raw_user, card4, sec_type = user_m.groups()
                first_token = raw_user.strip().split()[0] if raw_user.strip() else "Primary"
                current_user = first_token.capitalize()
                current_card_last4 = card4
                section = "PAYMENTS" if sec_type.startswith("Payments") else "TRANSACTIONS"
                continue

            if re.match(r"^\s*Fees\s*$", line, re.IGNORECASE):
                section = "FEES"
                continue
            if any(
                marker in line
                for marker in (
                    "Total Fees for This Period",
                    "Total Transactions for This Period",
                    "Interest Charged",
                    "Interest Charge Calculation",
                    "Account Notifications",
                )
            ):
                section = "NONE"
                continue

            if section == "PAYMENTS":
                pm = _PAYMENT_LINE_RE.match(line)
                if pm:
                    t_md, p_md, raw_desc, raw_amt = pm.groups()
                    # Payment/credit onto card -> positive inflow in our ledger
                    amount_minor = abs(decimal_str_to_minor(raw_amt, "USD"))
                    cleaned = clean_merchant(raw_desc)
                    is_payment = "payment" in cleaned.lower() or "autopay" in cleaned.lower()
                    txs.append(
                        ParsedStatementTx(
                            transacted_date=resolve_md(t_md),
                            posted_date=resolve_md(p_md),
                            amount_minor=amount_minor,
                            currency="USD",
                            raw_description=raw_desc.strip(),
                            merchant=cleaned,
                            kind="cc_payment" if is_payment else "income",
                            raw_spender=current_user,
                            raw_payload={
                                "section": "payments",
                                "authorized_user": current_user,
                                "card_last4": current_card_last4,
                            },
                        )
                    )
                    continue

            if section == "TRANSACTIONS":
                tm = _TX_LINE_RE.match(line)
                if tm:
                    t_md, p_md, raw_desc, raw_amt = tm.groups()
                    is_refund = "-" in raw_amt
                    mag = abs(decimal_str_to_minor(raw_amt.replace("-", ""), "USD"))
                    # Purchase -> negative outflow; refund -> positive inflow
                    amount_minor = mag if is_refund else -mag
                    cleaned = clean_merchant(raw_desc)

                    fx_meta: dict[str, object] = {}
                    if idx + 3 < len(lines):
                        n1 = lines[idx + 1].strip()
                        n2 = lines[idx + 2].strip()
                        n3 = lines[idx + 3].strip()
                        if n1.startswith("$") and "Exchange Rate" in n3:
                            rate_m = _FX_RATE_RE.match(n3)
                            fx_meta = {
                                "foreign_amount": n1.lstrip("$"),
                                "foreign_currency": n2,
                                "exchange_rate": rate_m.group(1) if rate_m else None,
                            }

                    txs.append(
                        ParsedStatementTx(
                            transacted_date=resolve_md(t_md),
                            posted_date=resolve_md(p_md),
                            amount_minor=amount_minor,
                            currency="USD",
                            raw_description=raw_desc.strip(),
                            merchant=cleaned,
                            kind="income" if is_refund else "expense",
                            raw_spender=current_user,
                            raw_payload={
                                "section": "transactions",
                                "authorized_user": current_user,
                                "card_last4": current_card_last4,
                                **fx_meta,
                            },
                        )
                    )
                    continue

            if section == "FEES":
                fm = _FEE_LINE_RE.match(line)
                if fm:
                    t_md, p_md, raw_desc, raw_amt = fm.groups()
                    amount_minor = -abs(decimal_str_to_minor(raw_amt, "USD"))
                    txs.append(
                        ParsedStatementTx(
                            transacted_date=resolve_md(t_md),
                            posted_date=resolve_md(p_md),
                            amount_minor=amount_minor,
                            currency="USD",
                            raw_description=raw_desc.strip(),
                            merchant=clean_merchant(raw_desc),
                            kind="expense",
                            raw_spender=current_user,
                            raw_payload={
                                "section": "fees",
                                "authorized_user": current_user or "Primary",
                                "card_last4": base_last4,
                            },
                        )
                    )

        return [
            ParsedStatement(
                parser_name=self.name,
                statement_key=statement_key,
                institution_name="Capital One",
                account_name=acct_name,
                region="US",
                account_type="credit_card",
                currency="USD",
                account_number_last4=base_last4,
                ending_balance_minor=None,  # Bank-only balances
                statement_date=period_end,
                period_start=period_start,
                period_end=period_end,
                transactions=txs,
            )
        ]
