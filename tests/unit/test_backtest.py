from datetime import date, timedelta
from pathlib import Path

from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import Candle, OptionContract, OptionRight
from codex_trader.services.backtest import (
    StoredDataBacktestService,
    _determine_quantity,
    _select_contract,
    _trade_risk_budget,
)
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.trend_pullback import StrategyConfig
from codex_trader.utils.time import session_bounds_utc


def test_determine_quantity_respects_loss_budget_with_spread_buffer() -> None:
    quantity = _determine_quantity(
        entry_price=1.77,
        stop_price=1.24,
        risk=RiskConfig(max_daily_loss=500.0, max_position_capital=2100.0),
    )

    expected_stop_fill = 1.24 - max(1.24 * 0.01, 0.02)
    realized_risk = (1.77 - expected_stop_fill) * 100 * quantity

    assert realized_risk <= 500.0


def test_stored_data_backtest_replays_seeded_session(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_date = date(2026, 3, 18)
    session_start, _ = session_bounds_utc(session_date)

    stock_bars: list[dict[str, float | str]] = []
    for index in range(120):
        timestamp = session_start + timedelta(minutes=index)
        close = 560.0 + (index * 0.05)
        volume = 100.0 if index < 48 else 140.0
        stock_bars.append(
            {
                "timestamp_utc": timestamp.isoformat(),
                "open": close - 0.04,
                "high": close + 0.08,
                "low": close - 0.06,
                "close": close,
                "volume": volume,
            }
        )
    repository.save_underlying_bars(symbol="SPY", timeframe="1Min", bars=stock_bars)

    contract = OptionContract(
        symbol="SPY260318C00562000",
        underlying="SPY",
        expiration="2026-03-18",
        strike=562.0,
        right=OptionRight.CALL,
    )
    option_bars = [
        Candle(
            symbol=contract.symbol,
            timestamp=session_start + timedelta(minutes=48 + index),
            open=price - 0.03,
            high=price + 0.05,
            low=price - 0.05,
            close=price,
            volume=50 + index,
        )
        for index, price in enumerate([1.00, 1.06, 1.12, 1.22, 1.46, 1.61, 1.58, 1.52, 1.40])
    ]
    repository.save_option_bars(contract=contract, timeframe="1Min", bars=option_bars)

    service = StoredDataBacktestService(
        repository=repository,
        risk=RiskConfig(),
        strategy_config=StrategyConfig(require_historical_level_retest=False),
    )
    result = service.run_session(underlying="SPY", session_date=session_date)

    assert result.contract_symbol == contract.symbol
    assert result.bias == "bullish"
    assert result.replay.realized_pnl > 0
    assert result.replay.trades >= 2


def test_trade_risk_budget_splits_daily_loss_across_trade_limit() -> None:
    assert _trade_risk_budget(RiskConfig(max_trades_per_day=3, max_daily_loss=500.0)) == 166.67


def test_select_contract_prefers_premium_near_target() -> None:
    session_date = date(2026, 3, 18)
    session_start, session_end = session_bounds_utc(session_date)
    bars_by_symbol = {
        "SPY260318C00560000": [
            Candle(
                symbol="SPY260318C00560000",
                timestamp=session_start + timedelta(minutes=60),
                open=3.1,
                high=3.3,
                low=3.0,
                close=3.2,
                volume=10.0,
            )
        ],
        "SPY260318C00561000": [
            Candle(
                symbol="SPY260318C00561000",
                timestamp=session_start + timedelta(minutes=60),
                open=1.7,
                high=1.8,
                low=1.6,
                close=1.75,
                volume=10.0,
            )
        ],
    }

    selected_symbol, _ = _select_contract(
        underlying="SPY",
        session_date=session_date,
        underlying_price=560.2,
        option_right=OptionRight.CALL,
        start=session_start + timedelta(minutes=48),
        end=session_end,
        option_bar_loader=lambda symbol, _start, _end: bars_by_symbol.get(symbol, []),
        target_option_premium=1.75,
        min_option_premium=0.8,
        max_option_premium=2.8,
    )

    assert selected_symbol == "SPY260318C00561000"
