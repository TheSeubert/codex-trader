"""Helpers for human-readable option contract display."""

from __future__ import annotations

import re
from datetime import datetime

OCC_SYMBOL_PATTERN = re.compile(r"\b([A-Z]{1,6}\d{6}[CP]\d{8})\b")


def format_option_symbol(symbol: str) -> str:
    """Convert an OCC option symbol into a compact human-readable label."""
    if len(symbol) < 15:
        return symbol

    raw_underlying = symbol[:-15]
    date_code = symbol[-15:-9]
    right = symbol[-9]
    strike_code = symbol[-8:]
    if not raw_underlying or right not in {"C", "P"} or not date_code.isdigit():
        return symbol
    try:
        expiration = datetime.strptime(date_code, "%y%m%d")
        strike = int(strike_code) / 1000.0
    except ValueError:
        return symbol

    strike_label = f"{strike:.3f}".rstrip("0").rstrip(".")
    return f"{raw_underlying} {strike_label}{right} {expiration.strftime('%d%b%y').upper()}"


def format_option_symbol_with_price(symbol: str, price: float | None) -> str:
    """Return a human-readable contract label, optionally with premium."""
    label = format_option_symbol(symbol)
    if price is None:
        return label
    return f"{label} {price:.2f}"


def format_option_text(value: str) -> str:
    """Replace OCC symbols inside freeform text with readable labels."""
    return OCC_SYMBOL_PATTERN.sub(lambda match: format_option_symbol(match.group(1)), value)
