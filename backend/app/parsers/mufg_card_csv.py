from __future__ import annotations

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


class MufgCardCsvParser:
    name = "mufg_card_csv"

    def can_parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> bool:
        if is_pdf_bytes(raw_bytes):
            return False
        text = decode_csv_text(raw_bytes, text_cache)
        return (
            ("確定情報" in text and "お支払日" in text)
            or ("ご利用店名（海外ご利用店名" in text and "ご利用金額（円）" in text)
            or ("ご利用店名" in text and "支払回数" in text and "お支払日" in text)
        )

    def parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> list[ParsedStatement]:
        text = decode_csv_text(raw_bytes, text_cache)
        rows = read_csv_rows(text)

        header_idx = -1
        col_status, col_bill, col_merchant, col_swipe, col_pay_type, col_amount, col_notes = 0, 1, 2, 3, 4, 6, 7
        for i, row in enumerate(rows[:10]):
            if any("確定情報" in c or "ご利用店名" in c for c in row):
                header_idx = i
                for j, h in enumerate(row):
                    if "確定情報" in h:
                        col_status = j
                    elif "お支払日" in h or "支払日" in h:
                        col_bill = j
                    elif "ご利用店名" in h or "利用店名" in h:
                        col_merchant = j
                    elif "ご利用日" in h or "利用日" in h:
                        col_swipe = j
                    elif "支払回数" in h or "支払区分" in h:
                        col_pay_type = j
                    elif "ご利用金額" in h or "利用金額" in h:
                        col_amount = j
                    elif "現地通貨" in h or "備考" in h:
                        col_notes = j
                break

        if header_idx == -1:
            raise ValueError("Could not locate MUFG Card CSV header row")

        txs: list[ParsedStatementTx] = []
        period_start: date | None = None
        period_end: date | None = None
        billing_date: date | None = None

        for row in rows[header_idx + 1 :]:
            if len(row) < 3:
                continue
            raw_merchant = row[col_merchant] if col_merchant < len(row) else ""
            # Skip cardholder banner row e.g. 【SURNAME FIRSTNAME 様】
            if raw_merchant.startswith("【") and raw_merchant.endswith("様】"):
                continue

            raw_swipe = row[col_swipe] if col_swipe < len(row) else ""
            raw_bill = row[col_bill] if col_bill < len(row) else ""
            raw_amt = row[col_amount] if col_amount < len(row) else ""
            raw_status = row[col_status] if col_status < len(row) else ""
            raw_pay_type = row[col_pay_type] if col_pay_type < len(row) else ""
            raw_notes = row[col_notes] if col_notes < len(row) else ""

            amt_val = decimal_str_to_minor(raw_amt, "JPY") if raw_amt else 0
            if not raw_swipe and not raw_bill and amt_val == 0:
                continue

            tx_date = parse_flexible_date(raw_swipe) or parse_flexible_date(raw_bill)
            if tx_date is None:
                continue
            bill_d = parse_flexible_date(raw_bill)
            if bill_d and (billing_date is None or bill_d > billing_date):
                billing_date = bill_d

            if period_start is None or tx_date < period_start:
                period_start = tx_date
            if period_end is None or tx_date > period_end:
                period_end = tx_date

            # Positive charge in MUFG Card CSV -> negative outflow in our ledger
            amount_minor = -amt_val
            merchant = normalize_japanese_text(raw_merchant) or "MUFG Card Transaction"
            txs.append(
                ParsedStatementTx(
                    transacted_date=tx_date,
                    posted_date=tx_date,
                    amount_minor=amount_minor,
                    currency="JPY",
                    raw_description=raw_merchant.strip() or merchant,
                    merchant=merchant,
                    kind="expense" if amount_minor < 0 else "income",
                    raw_payload={
                        "billing_date": bill_d.isoformat() if bill_d else None,
                        "payment_terms": normalize_japanese_text(raw_pay_type),
                        "status": normalize_japanese_text(raw_status),
                        "notes": normalize_japanese_text(raw_notes),
                    },
                )
            )

        if period_start is None or period_end is None:
            raise ValueError("MUFG Card CSV contained no valid transactions")

        return [
            ParsedStatement(
                parser_name=self.name,
                statement_key="mufg-card",
                institution_name="MUFGカード",
                account_name="MUFGカード",
                region="JP",
                account_type="credit_card",
                currency="JPY",
                ending_balance_minor=None,  # Bank-only balances
                statement_date=billing_date or period_end,
                period_start=period_start,
                period_end=period_end,
                transactions=txs,
            )
        ]
