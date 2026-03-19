from datetime import UTC, date, datetime
from pathlib import Path

from codex_trader.domain.models import Candle, OptionContract, OptionRight
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository


def test_repository_loads_one_session_of_underlying_and_option_bars(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)

    repository.save_underlying_bars(
        symbol="SPY",
        timeframe="1Min",
        bars=[
            {
                "timestamp_utc": datetime(2026, 3, 18, 13, 30, tzinfo=UTC).isoformat(),
                "open": 560.0,
                "high": 561.0,
                "low": 559.5,
                "close": 560.5,
                "volume": 1000.0,
            }
        ],
    )
    contract = OptionContract(
        symbol="SPY260318C00560000",
        underlying="SPY",
        expiration="2026-03-18",
        strike=560.0,
        right=OptionRight.CALL,
    )
    repository.save_option_bars(
        contract=contract,
        timeframe="1Min",
        bars=[
            Candle(
                symbol=contract.symbol,
                timestamp=datetime(2026, 3, 18, 14, 0, tzinfo=UTC),
                open=1.0,
                high=1.1,
                low=0.95,
                close=1.05,
                volume=25.0,
            )
        ],
    )

    stock_bars = repository.load_underlying_bars(symbol="SPY", session_date=date(2026, 3, 18))
    option_bars = repository.load_option_bars(
        symbol=contract.symbol,
        session_date=date(2026, 3, 18),
    )

    assert len(stock_bars) == 1
    assert stock_bars[0].close == 560.5
    assert len(option_bars) == 1
    assert option_bars[0].close == 1.05
