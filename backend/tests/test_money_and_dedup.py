from datetime import date
from decimal import Decimal

from app.services.money import (
    clean_merchant,
    compute_dedup_hash,
    convert_minor_to_usd_and_jpy,
    decimal_str_to_minor,
    minor_to_major,
)


def test_decimal_str_to_minor_exact() -> None:
    assert decimal_str_to_minor("-42.19", "USD") == -4219
    assert decimal_str_to_minor("$1,234.50", "USD") == 123450
    assert decimal_str_to_minor("-1,500円", "JPY") == -1500
    assert decimal_str_to_minor("¥250,000", "JPY") == 250000
    assert minor_to_major(-4219, "USD") == Decimal("-42.19")
    assert minor_to_major(-1500, "JPY") == Decimal("-1500")


def test_fx_conversion_both_directions() -> None:
    rate = Decimal("150.00")
    usd, jpy = convert_minor_to_usd_and_jpy(-1000, "USD", rate)  # -$10.00
    assert usd == Decimal("-10.00")
    assert jpy == Decimal("-1500")

    usd2, jpy2 = convert_minor_to_usd_and_jpy(-15000, "JPY", rate)  # -¥15,000
    assert usd2 == Decimal("-100.00")
    assert jpy2 == Decimal("-15000")


def test_japanese_fullwidth_normalization_and_dedup_hash() -> None:
    assert clean_merchant("　ＳＴＡＲＢＵＣＫＳ　ＣＯＦＦＥＥ　") == "STARBUCKS COFFEE"
    h1 = compute_dedup_hash("acct-1", date(2026, 12, 10), -580, "セブン−イレブン　渋谷店")
    h2 = compute_dedup_hash("acct-1", date(2026, 12, 10), -580, "セブン-イレブン 渋谷店")
    assert h1 == h2
