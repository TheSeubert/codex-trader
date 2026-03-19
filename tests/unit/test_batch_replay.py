from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

import pytest

from codex_trader.domain.models import ReplayResult
from codex_trader.services.backtest import BacktestRun, DailyBacktestResult
from codex_trader.services.batch_replay import BatchReplayService


@dataclass
class StubSessionBacktester:
    responses: dict[tuple[str, date], DailyBacktestResult | ValueError]

    def run_multi_trade_session(self, underlying: str, session_date: date) -> DailyBacktestResult:
        result = self.responses[(underlying, session_date)]
        if isinstance(result, ValueError):
            raise result
        return result


def _trade_run(
    *,
    session_date: date,
    symbol: str,
    pnl: float,
    wins: int = 1,
    losses: int = 0,
) -> BacktestRun:
    timestamp = datetime(2026, 3, 18, 14, 30, tzinfo=UTC)
    return BacktestRun(
        session_date=session_date,
        contract_symbol=f"{symbol}260318C00000000",
        bias="bullish",
        replay=ReplayResult(
            symbol=symbol,
            trades=1,
            wins=wins,
            losses=losses,
            realized_pnl=pnl,
            average_pnl=pnl,
            max_win=max(pnl, 0.0),
            max_loss=min(pnl, 0.0),
        ),
        entry_time_utc=timestamp,
        exit_time_utc=timestamp,
        entry_price=1.25,
        reason="test setup",
        closing_reason="test close",
        score=10.0,
    )


def _daily_result(
    *,
    session_date: date,
    symbol: str,
    trade_pnls: tuple[float, ...],
) -> DailyBacktestResult:
    trades = tuple(
        _trade_run(
            session_date=session_date,
            symbol=symbol,
            pnl=pnl,
            wins=1 if pnl > 0 else 0,
            losses=1 if pnl <= 0 else 0,
        )
        for pnl in trade_pnls
    )
    return DailyBacktestResult(
        session_date=session_date,
        symbol=symbol,
        trades=trades,
        realized_pnl=round(sum(trade_pnls), 2),
        wins=sum(1 for pnl in trade_pnls if pnl > 0),
        losses=sum(1 for pnl in trade_pnls if pnl <= 0),
    )


def test_batch_replay_aggregates_daily_and_symbol_results() -> None:
    first_day = date(2026, 3, 10)
    second_day = date(2026, 3, 11)
    service = BatchReplayService(
        session_backtester=StubSessionBacktester(
            responses={
                ("SPY", first_day): _daily_result(
                    session_date=first_day,
                    symbol="SPY",
                    trade_pnls=(120.0, -40.0),
                ),
                ("QQQ", first_day): _daily_result(
                    session_date=first_day,
                    symbol="QQQ",
                    trade_pnls=(75.0,),
                ),
                ("SPY", second_day): _daily_result(
                    session_date=second_day,
                    symbol="SPY",
                    trade_pnls=(),
                ),
                ("QQQ", second_day): _daily_result(
                    session_date=second_day,
                    symbol="QQQ",
                    trade_pnls=(-55.0,),
                ),
            }
        )
    )

    result = service.run_date_range(
        symbols=("SPY", "QQQ"),
        date_from=first_day,
        date_to=second_day,
    )

    assert result.realized_pnl == 100.0
    assert result.trades == 4
    assert result.wins == 2
    assert result.losses == 2
    assert result.positive_days == 1
    assert result.negative_days == 1
    assert result.flat_days == 0

    first_summary, second_summary = result.daily_summaries
    assert first_summary.realized_pnl == 155.0
    assert first_summary.traded_symbols == ("SPY", "QQQ")
    assert second_summary.realized_pnl == -55.0
    assert second_summary.traded_symbols == ("QQQ",)

    spy_summary, qqq_summary = result.symbol_summaries
    assert spy_summary.symbol == "SPY"
    assert spy_summary.realized_pnl == 80.0
    assert spy_summary.traded_days == 1
    assert spy_summary.average_daily_pnl == 40.0
    assert qqq_summary.symbol == "QQQ"
    assert qqq_summary.realized_pnl == 20.0
    assert qqq_summary.positive_days == 1
    assert qqq_summary.negative_days == 1


def test_batch_replay_skips_weekends_and_records_failures() -> None:
    friday = date(2026, 3, 13)
    monday = date(2026, 3, 16)
    service = BatchReplayService(
        session_backtester=StubSessionBacktester(
            responses={
                ("SPY", friday): _daily_result(
                    session_date=friday,
                    symbol="SPY",
                    trade_pnls=(45.0,),
                ),
                ("QQQ", friday): ValueError("missing bars"),
                ("SPY", monday): _daily_result(
                    session_date=monday,
                    symbol="SPY",
                    trade_pnls=(),
                ),
                ("QQQ", monday): _daily_result(
                    session_date=monday,
                    symbol="QQQ",
                    trade_pnls=(10.0,),
                ),
            }
        )
    )

    result = service.run_date_range(
        symbols=("SPY", "QQQ"),
        date_from=friday,
        date_to=monday,
    )

    assert result.trading_days == 2
    assert result.realized_pnl == 55.0
    assert len(result.skipped_sessions) == 1
    assert result.skipped_sessions[0].session_date == friday
    assert result.skipped_sessions[0].symbol == "QQQ"
    assert result.skipped_sessions[0].reason == "missing bars"


def test_batch_replay_rejects_inverted_date_ranges() -> None:
    service = BatchReplayService(session_backtester=StubSessionBacktester(responses={}))

    with pytest.raises(ValueError, match="date_from must be on or before date_to"):
        service.run_date_range(
            symbols=("SPY",),
            date_from=date(2026, 3, 18),
            date_to=date(2026, 3, 17),
        )
