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

_STMT_DATE_RE = re.compile(r"Statement Date:\s*(\d{2})/(\d{2})/(\d{4})")
_ACCT_NUM_RE = re.compile(r"Account Number:\s*(\d+)")
_SAVINGS_HDR_RE = re.compile(r"Membership Savings\s*(\d+)?", re.IGNORECASE)
_CHECKING_HDR_RE = re.compile(
    r"^\s*(?:Dividend Rewards Checking|Rewards Checking|Carefree Checking|Checking)(?:\s+(\d+))?",
    re.IGNORECASE,
)
_END_BAL_RE = re.compile(r"Ending Balance:\s*([0-9,]+\.\d{2})", re.IGNORECASE)
_START_BAL_RE = re.compile(r"(?:\d{2}/\d{2})?\s*Starting Balance\s*([0-9,]+\.\d{2})", re.IGNORECASE)
_SAVINGS_TX_RE = re.compile(
    r"^\s*(\d{2}/\d{2})\s+(?:(\d{2}/\d{2})\s+)?(.+?)\s+([-\d,]+\.\d{2})\s+([0-9,]+\.\d{2})\s*$"
)
_DEP_TX_RE = re.compile(r"^\s*(\d{2}/\d{2})\s+(?:(\d{2}/\d{2})\s+)?(.+?)\s+([0-9,]+\.\d{2})\s*$")
_DEB_TX_RE = re.compile(r"^\s*(\d{2}/\d{2})\s+(?:(\d{2}/\d{2})\s+)?(.+?)\s+([-\d,]+\.\d{2})\s*$")
_CHK_TX_RE = re.compile(r"^\s*(\d+)\s+(\d{2}/\d{2})\s+([0-9,]+\.\d{2})\s*$")


class FirstTechPdfParser:
    name = "first_tech_pdf"

    def can_parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> bool:
        if not is_pdf_bytes(raw_bytes):
            return False
        try:
            header = extract_pdf_text(raw_bytes, text_cache, first_page_only=True)
        except ValueError:
            return False
        return "First Tech" in header or "firsttechfed.com" in header

    def parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> list[ParsedStatement]:
        text = extract_pdf_text(raw_bytes, text_cache, first_page_only=False)

        date_m = _STMT_DATE_RE.search(text)
        if not date_m:
            raise ValueError("Could not find First Tech Statement Date in PDF")

        stmt_m, stmt_d, stmt_y = int(date_m.group(1)), int(date_m.group(2)), int(date_m.group(3))
        statement_date = date(stmt_y, stmt_m, stmt_d)

        acct_m = _ACCT_NUM_RE.search(text)
        base_acct_num = acct_m.group(1) if acct_m else None

        def resolve_mmdd(mmdd: str) -> date:
            m_s, d_s = mmdd.split("/")
            m, d = int(m_s), int(d_s)
            yr = stmt_y
            if stmt_m == 1 and m == 12:
                yr -= 1
            elif stmt_m == 12 and m == 1:
                yr += 1
            return date(yr, m, d)

        lines = text.splitlines()
        section = "NONE"
        checking_acct_num = base_acct_num
        savings_acct_num = base_acct_num

        savings_start_bal: int | None = None
        savings_end_bal: int | None = None
        checking_end_bal: int | None = None

        savings_txs: list[ParsedStatementTx] = []
        checking_txs: list[ParsedStatementTx] = []

        for raw_line in lines:
            line = raw_line.rstrip()

            if not re.match(r"^\s*\d{2}/\d{2}", line):
                sav_h = _SAVINGS_HDR_RE.search(line)
                if sav_h:
                    if sav_h.group(1):
                        savings_acct_num = sav_h.group(1)
                    section = "SAVINGS"
                    continue

                chk_h = _CHECKING_HDR_RE.match(line)
                if chk_h:
                    if chk_h.group(1):
                        checking_acct_num = chk_h.group(1)
                    section = "NONE"

                end_bal_m = _END_BAL_RE.search(line)
                if end_bal_m:
                    checking_end_bal = decimal_str_to_minor(end_bal_m.group(1), "USD")

                if "DEPOSITS" in line and (section == "NONE" or section.startswith("CHECKING")):
                    section = "CHECKING_DEPOSITS"
                    continue
                if ("MISCELLANEOUS DEBITS" in line or "WITHDRAWALS" in line) and (
                    section == "NONE" or section.startswith("CHECKING")
                ):
                    section = "CHECKING_DEBITS"
                    continue
                if "CHECKS PAID" in line and (section == "NONE" or section.startswith("CHECKING")):
                    section = "CHECKING_CHECKS"
                    continue
                if any(
                    stop in line
                    for stop in (
                        "Total Deposits:",
                        "Total Miscellaneous Debits:",
                        "Truth in Savings Disclosure:",
                        "YOUR BILLING RIGHTS",
                    )
                ):
                    if section.startswith("CHECKING"):
                        section = "NONE"

            if section == "SAVINGS":
                sb_m = _START_BAL_RE.search(line)
                if sb_m:
                    savings_start_bal = decimal_str_to_minor(sb_m.group(1), "USD")
                    continue
                tx_m = _SAVINGS_TX_RE.match(line)
                if tx_m:
                    t_md, p_md, raw_desc, raw_amt, raw_bal = tx_m.groups()
                    amt_minor = decimal_str_to_minor(raw_amt, "USD")  # Positive=deposit, negative=withdrawal
                    bal_minor = decimal_str_to_minor(raw_bal, "USD")
                    savings_end_bal = bal_minor
                    tx_date = resolve_mmdd(t_md)
                    savings_txs.append(
                        ParsedStatementTx(
                            transacted_date=tx_date,
                            posted_date=resolve_mmdd(p_md) if p_md else tx_date,
                            amount_minor=amt_minor,
                            currency="USD",
                            raw_description=raw_desc.strip(),
                            merchant=clean_merchant(raw_desc),
                            raw_payload={"section": "savings", "running_balance_minor": bal_minor},
                        )
                    )
                    continue

            if section == "CHECKING_DEPOSITS":
                dm = _DEP_TX_RE.match(line)
                if dm:
                    t_md, p_md, raw_desc, raw_amt = dm.groups()
                    amt_minor = abs(decimal_str_to_minor(raw_amt, "USD"))
                    tx_date = resolve_mmdd(t_md)
                    checking_txs.append(
                        ParsedStatementTx(
                            transacted_date=tx_date,
                            posted_date=resolve_mmdd(p_md) if p_md else tx_date,
                            amount_minor=amt_minor,
                            currency="USD",
                            raw_description=raw_desc.strip(),
                            merchant=clean_merchant(raw_desc),
                            raw_payload={"section": "checking_deposits"},
                        )
                    )
                    continue

            if section == "CHECKING_DEBITS":
                wm = _DEB_TX_RE.match(line)
                if wm:
                    t_md, p_md, raw_desc, raw_amt = wm.groups()
                    amt_minor = -abs(decimal_str_to_minor(raw_amt, "USD"))
                    tx_date = resolve_mmdd(t_md)
                    checking_txs.append(
                        ParsedStatementTx(
                            transacted_date=tx_date,
                            posted_date=resolve_mmdd(p_md) if p_md else tx_date,
                            amount_minor=amt_minor,
                            currency="USD",
                            raw_description=raw_desc.strip(),
                            merchant=clean_merchant(raw_desc),
                            raw_payload={"section": "checking_debits"},
                        )
                    )
                    continue

            if section == "CHECKING_CHECKS":
                cm = _CHK_TX_RE.match(line)
                if cm:
                    chk_no, t_md, raw_amt = cm.groups()
                    amt_minor = -abs(decimal_str_to_minor(raw_amt, "USD"))
                    tx_date = resolve_mmdd(t_md)
                    desc = f"Check #{chk_no}"
                    checking_txs.append(
                        ParsedStatementTx(
                            transacted_date=tx_date,
                            posted_date=tx_date,
                            amount_minor=amt_minor,
                            currency="USD",
                            raw_description=desc,
                            merchant=desc,
                            raw_payload={"section": "checks_paid", "check_number": chk_no},
                        )
                    )

        def period_bounds(txs: list[ParsedStatementTx]) -> tuple[date, date]:
            # First Tech monthly statements run from the 1st of statement month through statement_date
            default_start = date(statement_date.year, statement_date.month, 1)
            if not txs:
                return default_start, statement_date
            min_d = min(t.transacted_date for t in txs)
            max_d = max(t.transacted_date for t in txs)
            return min(min_d, default_start), max(max_d, statement_date)

        results: list[ParsedStatement] = []
        if checking_txs or checking_end_bal is not None:
            p_start, p_end = period_bounds(checking_txs)
            results.append(
                ParsedStatement(
                    parser_name=self.name,
                    statement_key="first-tech-checking",
                    institution_name="First Tech Federal Credit Union",
                    account_name="First Tech Rewards Checking",
                    region="US",
                    account_type="checking",
                    currency="USD",
                    account_number_last4=checking_acct_num[-4:] if checking_acct_num else None,
                    ending_balance_minor=checking_end_bal,
                    statement_date=statement_date,
                    period_start=p_start,
                    period_end=p_end,
                    transactions=checking_txs,
                )
            )

        if savings_txs or savings_end_bal is not None or savings_start_bal is not None:
            p_start, p_end = period_bounds(savings_txs)
            results.append(
                ParsedStatement(
                    parser_name=self.name,
                    statement_key="first-tech-savings",
                    institution_name="First Tech Federal Credit Union",
                    account_name="First Tech Membership Savings",
                    region="US",
                    account_type="savings",
                    currency="USD",
                    account_number_last4=savings_acct_num[-4:] if savings_acct_num else None,
                    ending_balance_minor=savings_end_bal if savings_end_bal is not None else savings_start_bal,
                    statement_date=statement_date,
                    period_start=p_start,
                    period_end=p_end,
                    transactions=savings_txs,
                )
            )

        return results
