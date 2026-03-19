"""Replay/backtest service powered by real Alpaca market data."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

from codex_trader.adapters.alpaca.client import AlpacaGateway, build_option_symbol
from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import (
    Bias,
    Candle,
    OptionContract,
    OptionQuote,
    OptionRight,
    ReplayResult,
)
from codex_trader.services.replay import ReplayService
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.trend_pullback import TrendPullbackStrategy
from codex_trader.utils.time import session_bounds_utc


@dataclass(frozen=True)
class BacktestRun:
    """One executed backtest session."""

    session_date: date
    contract_symbol: str
    bias: str
    replay: ReplayResult
    entry_time_utc: datetime
    entry_price: float
    reason: str


class RealDataBacktestService:
    """Run single-session backtests with real stock and option bars."""

    def __init__(
        self,
        gateway: AlpacaGateway,
        repository: TradingRepository,
        risk: RiskConfig,
    ) -> None:
        self._gateway = gateway
        self._repository = repository
        self._risk = risk
        self._strategy = TrendPullbackStrategy()

    def run_session(self, underlying: str, session_date: date) -> BacktestRun:
        """Run a real-data backtest for one session."""
        session_start, session_end = session_bounds_utc(session_date)
        stock_bars = self._gateway.fetch_stock_bars(
            symbol=underlying,
            start=session_start,
            end=session_end,
        )
        return _run_backtest_session(
            underlying=underlying,
            session_date=session_date,
            stock_bars=stock_bars,
            repository=self._repository,
            risk=self._risk,
            strategy=self._strategy,
            option_bar_loader=self._gateway.fetch_option_bars,
        )


class StoredDataBacktestService:
    """Run single-session backtests using locally persisted bars."""

    def __init__(
        self,
        repository: TradingRepository,
        risk: RiskConfig,
    ) -> None:
        self._repository = repository
        self._risk = risk
        self._strategy = TrendPullbackStrategy()

    def run_session(self, underlying: str, session_date: date) -> BacktestRun:
        """Run a backtest from stored session data."""
        stock_bars = self._repository.load_underlying_bars(
            symbol=underlying,
            session_date=session_date,
        )
        return _run_backtest_session(
            underlying=underlying,
            session_date=session_date,
            stock_bars=stock_bars,
            repository=self._repository,
            risk=self._risk,
            strategy=self._strategy,
            option_bar_loader=lambda symbol, _start, _end: self._repository.load_option_bars(
                symbol=symbol,
                session_date=session_date,
            ),
        )


def _run_backtest_session(
    underlying: str,
    session_date: date,
    stock_bars: list[Candle],
    repository: TradingRepository,
    risk: RiskConfig,
    strategy: TrendPullbackStrategy,
    option_bar_loader: Callable[[str, datetime, datetime], list[Candle]],
) -> BacktestRun:
    """Run one session backtest with externally supplied bar loaders."""
    session_start, session_end = session_bounds_utc(session_date)
    if not stock_bars:
        raise ValueError(f"No underlying bars returned for {underlying} on {session_date}.")

    entry = strategy.find_entry(symbol=underlying, candles=stock_bars)
    if entry is None:
        raise ValueError(f"No qualifying entry signal found for {underlying} on {session_date}.")

    bias, entry_candle, reason = entry
    option_right = OptionRight.CALL if bias is Bias.BULLISH else OptionRight.PUT
    contract_symbol, option_bars = _select_contract(
        underlying=underlying,
        session_date=session_date,
        underlying_price=entry_candle.close,
        option_right=option_right,
        start=max(entry_candle.timestamp, session_start),
        end=session_end,
        option_bar_loader=option_bar_loader,
    )
    if not option_bars:
        raise ValueError(f"No option bars found for selected contract {contract_symbol}.")

    entry_bar = option_bars[0]
    entry_price = entry_bar.close
    stop_price = round(entry_price * 0.7, 2)
    quantity = _determine_quantity(
        entry_price=entry_price,
        stop_price=stop_price,
        risk=risk,
    )
    replay_service = ReplayService(risk)
    replay = replay_service.run_position_replay(
        contract=OptionContract(
            symbol=contract_symbol,
            underlying=underlying,
            expiration=session_date.isoformat(),
            strike=_extract_strike_from_symbol(contract_symbol),
            right=option_right,
        ),
        entry_price=entry_price,
        quantity=quantity,
        stop_price=stop_price,
        quotes=_bars_to_quotes(option_bars),
    )
    repository.save_replay_result(
        run_label=session_date.isoformat(),
        result=replay,
    )
    return BacktestRun(
        session_date=session_date,
        contract_symbol=contract_symbol,
        bias=bias.value,
        replay=replay,
        entry_time_utc=entry_candle.timestamp,
        entry_price=entry_price,
        reason=reason,
    )


def _select_contract(
    underlying: str,
    session_date: date,
    underlying_price: float,
    option_right: OptionRight,
    start: datetime,
    end: datetime,
    option_bar_loader: Callable[[str, datetime, datetime], list[Candle]],
) -> tuple[str, list[Candle]]:
    base_strike = round(underlying_price)
    if option_right is OptionRight.CALL:
        strike_candidates = [base_strike, base_strike + 1, base_strike + 2, base_strike - 1]
    else:
        strike_candidates = [base_strike, base_strike - 1, base_strike - 2, base_strike + 1]

    for strike in strike_candidates:
        symbol = build_option_symbol(
            underlying=underlying,
            expiration=session_date,
            right=option_right,
            strike=float(strike),
        )
        option_bars = option_bar_loader(symbol, start, end)
        if option_bars:
            filtered_bars = [bar for bar in option_bars if start <= bar.timestamp <= end]
            if filtered_bars:
                return symbol, filtered_bars

    raise ValueError(
        f"Unable to find option bars for {underlying} {session_date} {option_right.value}."
    )


def _bars_to_quotes(option_bars: list) -> list[OptionQuote]:
    quotes: list[OptionQuote] = []
    for candle in option_bars:
        spread = max(candle.close * 0.01, 0.02)
        quotes.append(
            OptionQuote(
                symbol=candle.symbol,
                timestamp=candle.timestamp.astimezone(UTC),
                bid_price=round(max(candle.close - spread, 0.01), 2),
                ask_price=round(candle.close + spread, 2),
            )
        )
    return quotes


def _extract_strike_from_symbol(symbol: str) -> float:
    return int(symbol[-8:]) / 1000.0


def _determine_quantity(
    entry_price: float,
    stop_price: float,
    risk: RiskConfig,
) -> int:
    capital_quantity = int(risk.max_position_capital // (entry_price * 100))
    simulated_spread = max(stop_price * 0.01, 0.02)
    expected_stop_fill = max(stop_price - simulated_spread, 0.01)
    per_contract_risk = max((entry_price - expected_stop_fill) * 100, 1.0)
    risk_quantity = int(risk.max_daily_loss // per_contract_risk)
    quantity = min(capital_quantity, risk_quantity)
    if quantity <= 0:
        raise ValueError(
            f"Entry price {entry_price:.2f} exceeds configured risk/capital constraints."
        )
    return quantity
