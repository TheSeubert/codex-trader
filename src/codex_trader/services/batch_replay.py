"""Batch replay utilities for stored-session backtests."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

from codex_trader.config.settings import DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS, RiskConfig
from codex_trader.services.backtest import (
    BacktestConfig,
    DailyBacktestResult,
    StoredDataBacktestService,
)
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.levels import LevelDetectionConfig


class SessionBacktester(Protocol):
    """Protocol for services that can replay one stored trading session."""

    def run_multi_trade_session(self, underlying: str, session_date: date) -> DailyBacktestResult:
        """Replay one symbol/session and return the aggregated result."""


@dataclass(frozen=True)
class SkippedSession:
    """A session that could not be replayed."""

    session_date: date
    symbol: str
    reason: str


@dataclass(frozen=True)
class DailyBatchSummary:
    """Aggregated replay totals for one trading day."""

    session_date: date
    symbol_results: tuple[DailyBacktestResult, ...]
    realized_pnl: float
    trades: int
    wins: int
    losses: int

    @property
    def traded_symbols(self) -> tuple[str, ...]:
        """Return symbols that produced at least one trade."""
        return tuple(result.symbol for result in self.symbol_results if result.trades)


@dataclass(frozen=True)
class SymbolBatchSummary:
    """Aggregated replay totals for one symbol across a date range."""

    symbol: str
    session_results: tuple[DailyBacktestResult, ...]
    realized_pnl: float
    trades: int
    wins: int
    losses: int
    traded_days: int
    positive_days: int
    negative_days: int
    flat_days: int

    @property
    def average_daily_pnl(self) -> float:
        """Return the average P&L per observed session."""
        if not self.session_results:
            return 0.0
        return round(self.realized_pnl / len(self.session_results), 2)


@dataclass(frozen=True)
class BatchReplayResult:
    """A full replay batch across multiple symbols and sessions."""

    date_from: date
    date_to: date
    symbols: tuple[str, ...]
    daily_summaries: tuple[DailyBatchSummary, ...]
    symbol_summaries: tuple[SymbolBatchSummary, ...]
    skipped_sessions: tuple[SkippedSession, ...]
    realized_pnl: float
    trades: int
    wins: int
    losses: int
    positive_days: int
    negative_days: int
    flat_days: int

    @property
    def trading_days(self) -> int:
        """Return the number of weekdays included in the batch."""
        return len(self.daily_summaries)


class BatchReplayService:
    """Run stored-data session replays across a date range."""

    def __init__(
        self,
        repository: TradingRepository | None = None,
        risk: RiskConfig | None = None,
        *,
        backtest_config: BacktestConfig | None = None,
        historical_lookback_days: int | None = None,
        level_config: LevelDetectionConfig | None = None,
        session_backtester: SessionBacktester | None = None,
    ) -> None:
        if session_backtester is None:
            if repository is None or risk is None:
                raise ValueError(
                    "repository and risk are required when no session_backtester is provided."
                )
            session_backtester = StoredDataBacktestService(
                repository=repository,
                risk=risk,
                backtest_config=backtest_config,
                historical_lookback_days=(
                    historical_lookback_days
                    if historical_lookback_days is not None
                    else DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS
                ),
                level_config=level_config,
            )
        self._session_backtester = session_backtester

    def run_date_range(
        self,
        *,
        symbols: Sequence[str],
        date_from: date,
        date_to: date,
    ) -> BatchReplayResult:
        """Replay stored sessions for the requested symbols and dates."""
        if date_from > date_to:
            raise ValueError("date_from must be on or before date_to.")

        normalized_symbols = tuple(dict.fromkeys(symbols))
        daily_summaries: list[DailyBatchSummary] = []
        skipped_sessions: list[SkippedSession] = []
        symbol_results: dict[str, list[DailyBacktestResult]] = defaultdict(list)

        for session_date in _iter_weekdays(date_from, date_to):
            session_results: list[DailyBacktestResult] = []
            for symbol in normalized_symbols:
                try:
                    result = self._session_backtester.run_multi_trade_session(
                        underlying=symbol,
                        session_date=session_date,
                    )
                except ValueError as exc:
                    skipped_sessions.append(
                        SkippedSession(
                            session_date=session_date,
                            symbol=symbol,
                            reason=str(exc),
                        )
                    )
                    continue

                session_results.append(result)
                symbol_results[symbol].append(result)

            if session_results:
                daily_summaries.append(_summarize_day(session_date, session_results))

        symbol_summaries = tuple(
            _summarize_symbol(symbol, symbol_results.get(symbol, ()))
            for symbol in normalized_symbols
        )
        realized_pnl = round(sum(day.realized_pnl for day in daily_summaries), 2)
        trades = sum(day.trades for day in daily_summaries)
        wins = sum(day.wins for day in daily_summaries)
        losses = sum(day.losses for day in daily_summaries)
        positive_days = sum(1 for day in daily_summaries if day.realized_pnl > 0)
        negative_days = sum(1 for day in daily_summaries if day.realized_pnl < 0)
        flat_days = sum(1 for day in daily_summaries if day.realized_pnl == 0)

        return BatchReplayResult(
            date_from=date_from,
            date_to=date_to,
            symbols=normalized_symbols,
            daily_summaries=tuple(daily_summaries),
            symbol_summaries=symbol_summaries,
            skipped_sessions=tuple(skipped_sessions),
            realized_pnl=realized_pnl,
            trades=trades,
            wins=wins,
            losses=losses,
            positive_days=positive_days,
            negative_days=negative_days,
            flat_days=flat_days,
        )


def _iter_weekdays(date_from: date, date_to: date) -> Iterable[date]:
    """Yield weekdays in the inclusive date range."""
    session_date = date_from
    while session_date <= date_to:
        if session_date.weekday() < 5:
            yield session_date
        session_date += timedelta(days=1)


def _summarize_day(
    session_date: date,
    session_results: Sequence[DailyBacktestResult],
) -> DailyBatchSummary:
    realized_pnl = round(sum(result.realized_pnl for result in session_results), 2)
    trades = sum(len(result.trades) for result in session_results)
    wins = sum(result.wins for result in session_results)
    losses = sum(result.losses for result in session_results)
    return DailyBatchSummary(
        session_date=session_date,
        symbol_results=tuple(session_results),
        realized_pnl=realized_pnl,
        trades=trades,
        wins=wins,
        losses=losses,
    )


def _summarize_symbol(
    symbol: str,
    session_results: Sequence[DailyBacktestResult],
) -> SymbolBatchSummary:
    realized_pnl = round(sum(result.realized_pnl for result in session_results), 2)
    trades = sum(len(result.trades) for result in session_results)
    wins = sum(result.wins for result in session_results)
    losses = sum(result.losses for result in session_results)
    traded_days = sum(1 for result in session_results if result.trades)
    positive_days = sum(1 for result in session_results if result.realized_pnl > 0)
    negative_days = sum(1 for result in session_results if result.realized_pnl < 0)
    flat_days = sum(1 for result in session_results if result.realized_pnl == 0)
    return SymbolBatchSummary(
        symbol=symbol,
        session_results=tuple(session_results),
        realized_pnl=realized_pnl,
        trades=trades,
        wins=wins,
        losses=losses,
        traded_days=traded_days,
        positive_days=positive_days,
        negative_days=negative_days,
        flat_days=flat_days,
    )
