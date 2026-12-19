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

_ACCT_NUM_RE = re.compile(r"お客さま口座番号[：:]\s*([0-9\-]+)")
_PERIOD_RE = re.compile(r"日付指定[：:]\s*(.+?)\s*[～〜~]\s*(.+)")
_OUT_DATE_RE = re.compile(r"出力日時[：:]\s*(令和.+?日|平成.+?日|昭和.+?日|\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2})")


class JpPostCsvParser:
    name = "jp_post_csv"

    def can_parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> bool:
        if is_pdf_bytes(raw_bytes):
            return False
        text = decode_csv_text(raw_bytes, text_cache)
        return (
            "お客さま口座情報" in text
            or ("取引日" in text and ("入出金明細ＩＤ" in text or "入出金明細ID" in text))
            or ("ゆうちょ" in text and "現在高" in text)
        )

    def parse(self, raw_bytes: bytes, filename: str, text_cache: dict[str, str]) -> list[ParsedStatement]:
        text = decode_csv_text(raw_bytes, text_cache)
        rows = read_csv_rows(text)

        account_number: str | None = None
        header_balance: int | None = None
        period_start: date | None = None
        period_end: date | None = None
        statement_date: date | None = None
        header_idx = -1

        for i, row in enumerate(rows[:15]):
            line_str = ",".join(row)

            acc_m = _ACCT_NUM_RE.search(line_str)
            if acc_m:
                account_number = acc_m.group(1)

            if "現在高" in line_str:
                for cell in row:
                    cleaned = cell.replace(",", "").replace("円", "").replace("¥", "").strip()
                    if re.fullmatch(r"-?\d+", cleaned):
                        header_balance = int(cleaned)
                        break

            per_m = _PERIOD_RE.search(line_str)
            if per_m:
                period_start = parse_flexible_date(per_m.group(1))
                period_end = parse_flexible_date(per_m.group(2))

            out_m = _OUT_DATE_RE.search(line_str)
            if out_m:
                statement_date = parse_flexible_date(out_m.group(1))

            if any("取引日" in c or "入出金明細ＩＤ" in c or "入出金明細ID" in c for c in row):
                header_idx = i
                break

        if header_idx == -1:
            raise ValueError("Could not locate JP Post Bank CSV transaction table header")

        txs: list[ParsedStatementTx] = []
        latest_running_bal: int | None = None
        latest_tx_date: date | None = None
        earliest_tx_date: date | None = None

        for row in rows[header_idx + 1 :]:
            if len(row) < 4:
                continue
            raw_date = row[0]
            ext_id = row[1].strip() if len(row) > 1 else ""
            raw_in = row[2] if len(row) > 2 else ""
            raw_out = row[3] if len(row) > 3 else ""
            raw_type = row[4] if len(row) > 4 else ""
            raw_desc = row[5] if len(row) > 5 else ""
            raw_bal = row[6] if len(row) > 6 else ""

            if not raw_date or (not raw_in and not raw_out and not raw_type and not raw_desc):
                continue
            tx_date = parse_flexible_date(raw_date)
            if tx_date is None:
                continue

            in_minor = abs(decimal_str_to_minor(raw_in, "JPY")) if raw_in else 0
            out_minor = abs(decimal_str_to_minor(raw_out, "JPY")) if raw_out else 0
            # Standard convention: Negative = Outflow, Positive = Inflow
            amount_minor = -out_minor if out_minor > 0 else in_minor

            norm_type = normalize_japanese_text(raw_type)
            norm_desc = normalize_japanese_text(raw_desc)
            if norm_desc and norm_type:
                merchant = f"{norm_desc} ({norm_type})"
            else:
                merchant = norm_desc or norm_type or "JP Post Transaction"

            bal_minor = decimal_str_to_minor(raw_bal, "JPY") if raw_bal else None
            if bal_minor is not None and (latest_tx_date is None or tx_date >= latest_tx_date):
                latest_running_bal = bal_minor

            if earliest_tx_date is None or tx_date < earliest_tx_date:
                earliest_tx_date = tx_date
            if latest_tx_date is None or tx_date > latest_tx_date:
                latest_tx_date = tx_date

            txs.append(
                ParsedStatementTx(
                    transacted_date=tx_date,
                    posted_date=tx_date,
                    amount_minor=amount_minor,
                    currency="JPY",
                    raw_description=f"{raw_type} {raw_desc}".strip() or merchant,
                    merchant=merchant,
                    external_id=f"jppost-{ext_id}" if ext_id else None,
                    raw_payload={
                        "type": norm_type,
                        "description": norm_desc,
                        "running_balance_minor": bal_minor,
                    },
                )
            )

        p_start = period_start or earliest_tx_date or statement_date
        p_end = period_end or latest_tx_date or statement_date
        stmt_d = statement_date or p_end
        if p_start is None or p_end is None or stmt_d is None:
            raise ValueError("JP Post Bank CSV contained no valid dates or transactions")

        digits_only = re.sub(r"\D", "", account_number or "")
        last4 = digits_only[-4:] if len(digits_only) >= 4 else None
        ending_bal = header_balance if header_balance is not None else latest_running_bal

        return [
            ParsedStatement(
                parser_name=self.name,
                statement_key="jp-post",
                institution_name="ゆうちょ銀行 (JP Post Bank)",
                account_name="JP Post Bank",
                region="JP",
                account_type="checking",
                currency="JPY",
                account_number_last4=last4,
                ending_balance_minor=ending_bal,
                statement_date=stmt_d,
                period_start=p_start,
                period_end=p_end,
                transactions=txs,
            )
        ]
