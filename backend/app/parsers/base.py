from __future__ import annotations

import csv
import io
import re
import subprocess
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal, Protocol

from app.schemas import AccountType, Currency, TxKind

_ERA_DATE_RE = re.compile(r"(令和|平成|昭和)\s*(\d+|元)\s*年\s*(\d+)\s*月\s*(\d+)\s*日")
_SEP_DATE_RE = re.compile(r"^(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})")
_KANJI_DATE_RE = re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日")
_MDY_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})")


@dataclass
class ParsedStatementTx:
    transacted_date: date
    posted_date: date | None
    amount_minor: int  # Standard convention: Negative = Outflow/Expense, Positive = Inflow/Income
    currency: Currency
    raw_description: str
    merchant: str
    kind: TxKind | None = None
    external_id: str | None = None
    raw_spender: str | None = None
    raw_payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedStatement:
    parser_name: str
    statement_key: str  # Canonical slug, e.g. 'capital-one-venture-x', 'first-tech-checking', 'mufg-bank'
    institution_name: str
    account_name: str
    region: Literal["US", "JP"]
    account_type: AccountType
    currency: Currency
    statement_date: date
    period_start: date
    period_end: date
    account_number_last4: str | None = None
    ending_balance_minor: int | None = None  # Bank accounts only (checking/savings); None for credit cards
    transactions: list[ParsedStatementTx] = field(default_factory=list)


class StatementParser(Protocol):
    name: str

    def can_parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> bool: ...

    def parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> list[ParsedStatement]: ...


def is_pdf_bytes(raw_bytes: bytes) -> bool:
    return len(raw_bytes) >= 5 and raw_bytes[:5] == b"%PDF-"


def extract_pdf_text(raw_bytes: bytes, text_cache: dict[str, str], first_page_only: bool = False) -> str:
    """Extract layout-preserved text from PDF bytes via poppler `pdftotext` over stdin/stdout (no temp files)."""
    cache_key = "pdf_page1" if first_page_only else "pdf_full"
    if cache_key in text_cache:
        return text_cache[cache_key]
    if not first_page_only and "pdf_full" in text_cache:
        return text_cache["pdf_full"]

    cmd = ["pdftotext", "-layout"]
    if first_page_only:
        cmd.extend(["-l", "1"])
    cmd.extend(["-", "-"])

    proc = subprocess.run(cmd, input=raw_bytes, capture_output=True, check=False, timeout=30)
    if proc.returncode != 0:
        raise ValueError(f"pdftotext failed: {proc.stderr.decode('utf-8', errors='replace').strip()}")
    text = proc.stdout.decode("utf-8", errors="replace")
    text_cache[cache_key] = text
    return text


def decode_csv_text(raw_bytes: bytes, text_cache: dict[str, str]) -> str:
    if "csv_text" in text_cache:
        return text_cache["csv_text"]
    text: str | None = None
    for enc in ("utf-8-sig", "utf-8", "cp932", "shift_jis"):
        try:
            decoded = raw_bytes.decode(enc)
            if "\ufffd" not in decoded:
                text = decoded
                break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode("utf-8", errors="replace")
    text_cache["csv_text"] = text
    return text


def read_csv_rows(text: str) -> list[list[str]]:
    reader = csv.reader(io.StringIO(text))
    rows: list[list[str]] = []
    for row in reader:
        cleaned = [cell.strip() for cell in row]
        if any(cleaned):
            rows.append(cleaned)
    return rows


def parse_flexible_date(raw: str) -> date | None:
    s = (raw or "").strip()
    if not s:
        return None
    m_era = _ERA_DATE_RE.search(s)
    if m_era:
        era, y_str, m_str, d_str = m_era.groups()
        y = 1 if y_str == "元" else int(y_str)
        offset = {"令和": 2018, "平成": 1988, "昭和": 1925}[era]
        return date(offset + y, int(m_str), int(d_str))
    if re.fullmatch(r"\d{8}", s):
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    m_sep = _SEP_DATE_RE.match(s)
    if m_sep:
        return date(int(m_sep.group(1)), int(m_sep.group(2)), int(m_sep.group(3)))
    m_kanji = _KANJI_DATE_RE.match(s)
    if m_kanji:
        return date(int(m_kanji.group(1)), int(m_kanji.group(2)), int(m_kanji.group(3)))
    m_mdy = _MDY_DATE_RE.match(s)
    if m_mdy:
        return date(int(m_mdy.group(3)), int(m_mdy.group(1)), int(m_mdy.group(2)))
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None
