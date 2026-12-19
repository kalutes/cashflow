from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

CURRENCY_EXPONENTS: dict[str, int] = {
    "USD": 2,
    "JPY": 0,
}

_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_NOISE_RE = re.compile(r"[^\w\u3040-\u30ff\u4e00-\u9fff]+", re.UNICODE)
_KATAKANA_DASH_RE = re.compile(r"([\u30A0-\u30FF\u3040-\u309F])[-˗֊‐‑‒–—―⁻₋−－]")


def normalize_japanese_text(text: str) -> str:
    """Normalize full-width ASCII, half-width Katakana, and Katakana prolonged sound marks."""
    if not text:
        return ""
    nfkc = unicodedata.normalize("NFKC", text)
    nfkc = _KATAKANA_DASH_RE.sub(r"\1ー", nfkc)
    return _WHITESPACE_RE.sub(" ", nfkc).strip()


def decimal_str_to_minor(raw: str | int | Decimal, currency: str) -> int:
    """Convert a decimal string (e.g. '-42.19' USD or '-1,500' JPY) to exact integer minor units."""
    exp = CURRENCY_EXPONENTS[currency]
    cleaned = str(raw).strip().replace(",", "").replace("¥", "").replace("$", "").replace("円", "")
    if not cleaned:
        return 0
    dec = Decimal(cleaned)
    scale = Decimal(10) ** exp
    return int((dec * scale).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def minor_to_major(amount_minor: int, currency: str) -> Decimal:
    """Convert integer minor units back to a quantized Decimal in major units."""
    exp = CURRENCY_EXPONENTS[currency]
    scale = Decimal(10) ** exp
    quant = Decimal("0.01") if exp == 2 else Decimal("1")
    return (Decimal(amount_minor) / scale).quantize(quant, rounding=ROUND_HALF_UP)


def convert_minor_to_usd_and_jpy(
    amount_minor: int,
    currency: str,
    usd_jpy_rate: Decimal | None,
) -> tuple[Decimal | None, Decimal | None]:
    """Return (amount_usd, amount_jpy) given a USD->JPY exchange rate (e.g. 154.25)."""
    major = minor_to_major(amount_minor, currency)
    if currency == "USD":
        usd_val = major
        jpy_val = (major * usd_jpy_rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP) if usd_jpy_rate else None
        return usd_val, jpy_val
    if currency == "JPY":
        jpy_val = major
        usd_val = (major / usd_jpy_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if usd_jpy_rate else None
        return usd_val, jpy_val
    return None, None


def normalize_description(text: str) -> str:
    """Normalize Japanese full-width/half-width characters and whitespace for matching/dedup."""
    return normalize_japanese_text(text).lower()


def clean_merchant(text: str) -> str:
    """Produce a tidy display merchant string without destroying Japanese/English legibility."""
    return normalize_japanese_text(text) or "(Unknown)"


def compute_dedup_hash(
    account_id: str,
    tx_date: date,
    amount_minor: int,
    raw_description: str,
) -> str:
    """Deterministic SHA-256 fingerprint for deduplicating rotated external IDs or CSV overlaps."""
    norm = _PUNCT_NOISE_RE.sub("", normalize_description(raw_description))
    key = f"{account_id}|{tx_date.isoformat()}|{amount_minor}|{norm}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
