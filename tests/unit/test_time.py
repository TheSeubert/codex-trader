from datetime import UTC, date, datetime

from codex_trader.utils.time import current_market_date


def test_current_market_date_uses_eastern_time() -> None:
    assert current_market_date(datetime(2026, 3, 20, 3, 30, tzinfo=UTC)) == date(2026, 3, 19)
