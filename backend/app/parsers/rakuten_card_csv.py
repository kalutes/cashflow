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

_CARD4_IN_NAME_RE = re.compile(r"\((\d{4})\)")


class RakutenCardCsvParser:
    name = "rakuten_card_csv"

    def can_parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> bool:
        if is_pdf_bytes(raw_bytes):
            return False
        text = decode_csv_text(raw_bytes, text_cache)
        return (
            "利用日" in text
            and ("利用店名・商品名" in text or "利用店名" in text)
            and any(k in text for k in ("支払総額", "新規サイン", "手数料/利息", "利用金額"))
        )

    def parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> list[ParsedStatement]:
        text = decode_csv_text(raw_bytes, text_cache)
        rows = read_csv_rows(text)

        header_idx = -1
        col_date, col_merchant, col_user, col_pay_method = 0, 1, 2, 3
        col_amount, col_fee, col_total, col_billing = 4, 5, 6, 7

        for i, row in enumerate(rows[:10]):
            if any("利用日" in c for c in row) and any("利用店名" in c for c in row):
                header_idx = i
                for j, h in enumerate(row):
                    if "利用日" in h:
                        col_date = j
                    elif "利用店名" in h or "商品名" in h:
                        col_merchant = j
                    elif "利用者" in h:
                        col_user = j
                    elif "支払方法" in h:
                        col_pay_method = j
                    elif "利用金額" in h:
                        col_amount = j
                    elif "手数料" in h or "利息" in h:
                        col_fee = j
                    elif "支払総額" in h:
                        col_total = j
                    elif "支払金額" in h:
                        col_billing = j
                break

        if header_idx == -1:
            raise ValueError("Could not locate Rakuten Card CSV header row")

        card4_m = _CARD4_IN_NAME_RE.search(filename)
        last4 = card4_m.group(1) if card4_m else None

        txs: list[ParsedStatementTx] = []
        period_start: date | None = None
        period_end: date | None = None

        for row in rows[header_idx + 1 :]:
            if len(row) < 2:
                continue
            raw_date = row[col_date] if col_date < len(row) else ""
            raw_merchant = row[col_merchant] if col_merchant < len(row) else ""
            if not raw_date and not raw_merchant:
                continue
            tx_date = parse_flexible_date(raw_date)
            if tx_date is None:
                continue

            raw_user = row[col_user] if col_user < len(row) else ""
            raw_pay_method = row[col_pay_method] if col_pay_method < len(row) else ""
            raw_amount = row[col_amount] if col_amount < len(row) else ""
            raw_fee = row[col_fee] if col_fee < len(row) else ""
            raw_total = row[col_total] if col_total < len(row) else ""
            raw_billing = row[col_billing] if col_billing < len(row) else ""

            charge_yen = decimal_str_to_minor(raw_total or raw_amount or "0", "JPY")
            # Positive charge in Rakuten CSV -> negative outflow in our ledger
            amount_minor = -charge_yen

            if period_start is None or tx_date < period_start:
                period_start = tx_date
            if period_end is None or tx_date > period_end:
                period_end = tx_date

            merchant = normalize_japanese_text(raw_merchant) or "Rakuten Card Transaction"
            norm_user = normalize_japanese_text(raw_user)
            txs.append(
                ParsedStatementTx(
                    transacted_date=tx_date,
                    posted_date=tx_date,
                    amount_minor=amount_minor,
                    currency="JPY",
                    raw_description=raw_merchant.strip() or merchant,
                    merchant=merchant,
                    kind="expense" if amount_minor < 0 else "income",
                    raw_spender=norm_user or None,
                    raw_payload={
                        "user": norm_user,
                        "payment_method": normalize_japanese_text(raw_pay_method),
                        "fee_minor": decimal_str_to_minor(raw_fee, "JPY") if raw_fee else 0,
                        "billing_minor": decimal_str_to_minor(raw_billing, "JPY") if raw_billing else 0,
                        "card_last4": last4,
                    },
                )
            )

        if period_start is None or period_end is None:
            raise ValueError("Rakuten Card CSV contained no valid transactions")

        return [
            ParsedStatement(
                parser_name=self.name,
                statement_key="rakuten-card",
                institution_name="楽天カード",
                account_name="楽天カード",
                region="JP",
                account_type="credit_card",
                currency="JPY",
                account_number_last4=last4,
                ending_balance_minor=None,  # Bank-only balances
                statement_date=period_end,
                period_start=period_start,
                period_end=period_end,
                transactions=txs,
            )
        ]
