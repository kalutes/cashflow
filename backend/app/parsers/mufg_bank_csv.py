from __future__ import annotations

import re
from datetime import date

from app.parsers.base import (
    ParsedStatement,
    ParsedStatementTx,
    decode_csv_text,
    is_pdf_bytes,
    parse_flexible_date,
    read_csv_rows,
)
from app.services.money import decimal_str_to_minor, normalize_japanese_text

_ACCT_PREFIX_RE = re.compile(r"^(\d{7})_")


class MufgBankCsvParser:
    name = "mufg_bank_csv"

    def can_parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> bool:
        if is_pdf_bytes(raw_bytes):
            return False
        text = decode_csv_text(raw_bytes, text_cache)
        has_out = any(k in text for k in ("支払い金額", "お支払金額", "支払金額"))
        has_in = any(k in text for k in ("預かり金額", "お預り金額", "預入金額"))
        return has_out and has_in and "差引残高" in text

    def parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> list[ParsedStatement]:
        text = decode_csv_text(raw_bytes, text_cache)
        rows = read_csv_rows(text)

        header_idx = -1
        col_date, col_type, col_desc, col_out, col_in, col_bal, col_memo = 0, 1, 2, 3, 4, 5, 6
        for i, row in enumerate(rows[:10]):
            if any("日付" in c for c in row) and any("差引残高" in c for c in row):
                header_idx = i
                for j, h in enumerate(row):
                    if "日付" in h:
                        col_date = j
                    elif h == "摘要":
                        col_type = j
                    elif "摘要内容" in h or "詳細" in h:
                        col_desc = j
                    elif "支払" in h or "払出" in h:
                        col_out = j
                    elif "預" in h or "入金" in h:
                        col_in = j
                    elif "残高" in h:
                        col_bal = j
                    elif "メモ" in h:
                        col_memo = j
                break

        if header_idx == -1:
            raise ValueError("Could not locate MUFG Bank CSV header row")

        txs: list[ParsedStatementTx] = []
        latest_balance_date: date | None = None
        latest_balance_minor: int | None = None
        period_start: date | None = None
        period_end: date | None = None

        for row in rows[header_idx + 1 :]:
            if len(row) < 4:
                continue
            tx_date = parse_flexible_date(row[col_date] if col_date < len(row) else "")
            if tx_date is None:
                continue

            raw_type = row[col_type] if col_type < len(row) else ""
            raw_desc = row[col_desc] if col_desc < len(row) else ""
            raw_out = row[col_out] if col_out < len(row) else ""
            raw_in = row[col_in] if col_in < len(row) else ""
            raw_bal = row[col_bal] if col_bal < len(row) else ""
            raw_memo = row[col_memo] if col_memo < len(row) else ""

            out_minor = abs(decimal_str_to_minor(raw_out, "JPY")) if raw_out else 0
            in_minor = abs(decimal_str_to_minor(raw_in, "JPY")) if raw_in else 0
            if out_minor == 0 and in_minor == 0 and not raw_type and not raw_desc:
                continue

            amount_minor = -out_minor if out_minor > 0 else in_minor
            norm_type = normalize_japanese_text(raw_type)
            norm_desc = normalize_japanese_text(raw_desc)
            norm_memo = normalize_japanese_text(raw_memo)

            if norm_desc and norm_type:
                merchant = f"{norm_desc} ({norm_type})"
            else:
                merchant = norm_desc or norm_type or "MUFG Bank Transaction"

            bal_minor = decimal_str_to_minor(raw_bal, "JPY") if raw_bal else None
            if bal_minor is not None and (latest_balance_date is None or tx_date >= latest_balance_date):
                latest_balance_date = tx_date
                latest_balance_minor = bal_minor

            if period_start is None or tx_date < period_start:
                period_start = tx_date
            if period_end is None or tx_date > period_end:
                period_end = tx_date

            txs.append(
                ParsedStatementTx(
                    transacted_date=tx_date,
                    posted_date=tx_date,
                    amount_minor=amount_minor,
                    currency="JPY",
                    raw_description=f"{raw_type} {raw_desc}".strip() or merchant,
                    merchant=merchant,
                    raw_payload={
                        "type": norm_type,
                        "description": norm_desc,
                        "memo": norm_memo,
                        "running_balance_minor": bal_minor,
                    },
                )
            )

        if period_start is None or period_end is None:
            raise ValueError("MUFG Bank CSV contained no valid transactions")

        acct_m = _ACCT_PREFIX_RE.match(filename)
        last4 = acct_m.group(1)[-4:] if acct_m else None

        return [
            ParsedStatement(
                parser_name=self.name,
                statement_key="mufg-bank",
                institution_name="MUFG Bank",
                account_name="MUFG Bank",
                region="JP",
                account_type="checking",
                currency="JPY",
                account_number_last4=last4,
                ending_balance_minor=latest_balance_minor,
                statement_date=period_end,
                period_start=period_start,
                period_end=period_end,
                transactions=txs,
            )
        ]
