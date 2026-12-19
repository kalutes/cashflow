from __future__ import annotations

from app.parsers.base import ParsedStatement, StatementParser
from app.parsers.capital_one_pdf import CapitalOnePdfParser
from app.parsers.first_tech_pdf import FirstTechPdfParser
from app.parsers.jp_post_csv import JpPostCsvParser
from app.parsers.mufg_bank_csv import MufgBankCsvParser
from app.parsers.mufg_card_csv import MufgCardCsvParser
from app.parsers.rakuten_card_csv import RakutenCardCsvParser

PARSERS: list[StatementParser] = [
    CapitalOnePdfParser(),
    FirstTechPdfParser(),
    JpPostCsvParser(),
    MufgBankCsvParser(),
    MufgCardCsvParser(),
    RakutenCardCsvParser(),
]


def parse_statement_bytes(raw_bytes: bytes, filename: str) -> tuple[str, list[ParsedStatement]]:
    """Auto-detect institution format and parse PDF or CSV statement bytes."""
    text_cache: dict[str, str] = {}
    for parser in PARSERS:
        if parser.can_parse(raw_bytes, filename, text_cache):
            parsed = parser.parse(raw_bytes, filename, text_cache)
            return parser.name, parsed
    raise ValueError(f"Unsupported statement format for file {filename!r}")
