from __future__ import annotations

from codex_trader.utils.options import (
    format_option_symbol,
    format_option_symbol_with_price,
    format_option_text,
)


def test_format_option_symbol_converts_occ_for_humans() -> None:
    assert format_option_symbol("SPY260319C00658000") == "SPY 658C 19MAR26"
    assert format_option_symbol("IWM260319P00245500") == "IWM 245.5P 19MAR26"


def test_format_option_symbol_with_price_appends_premium() -> None:
    assert format_option_symbol_with_price("SPY260319C00658000", 0.89) == "SPY 658C 19MAR26 0.89"


def test_format_option_symbol_falls_back_for_non_occ_text() -> None:
    assert format_option_symbol("SPY") == "SPY"


def test_format_option_text_rewrites_occ_inside_sentences() -> None:
    assert format_option_text("Selected SPY260319C00658000 x1") == "Selected SPY 658C 19MAR26 x1"
