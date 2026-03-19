from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import Bias, Candle, ReplayResult
from codex_trader.reporting.summary import render_portfolio_range_summary
from codex_trader.services.portfolio_backtest import (
    SETUPS,
    PortfolioCandidate,
    PortfolioRun,
    StoredPortfolioBacktestService,
    _find_candidate,
    _score_candidate,
)


@dataclass
class FakeRepository:
    saved_runs: list[tuple[str, ReplayResult]]

    def load_underlying_bars(self, symbol: str, session_date: date) -> list[Candle]:
        return [
            Candle(
                symbol=symbol,
                timestamp=datetime(2026, 3, 13, 14, 30, tzinfo=UTC),
                open=100.0,
                high=101.0,
                low=99.0,
                close=100.5,
                volume=1000.0,
            )
        ]

    def save_replay_result(self, run_label: str, result: ReplayResult) -> None:
        self.saved_runs.append((run_label, result))


def test_score_candidate_prefers_iwm_confirmed_on_bearish_low_premium() -> None:
    qqq_early = PortfolioCandidate(
        symbol="QQQ",
        setup=SETUPS[0],
        bias=Bias.BEARISH,
        candle=Candle(
            symbol="QQQ",
            timestamp=datetime(2026, 3, 13, 14, 19, tzinfo=UTC),
            open=600.0,
            high=600.2,
            low=599.8,
            close=599.98,
            volume=5000.0,
        ),
        volume_ratio=1.58,
        score_feature=1.81,
        reason="qqq early",
    )
    iwm_confirmed = PortfolioCandidate(
        symbol="IWM",
        setup=SETUPS[1],
        bias=Bias.BEARISH,
        candle=Candle(
            symbol="IWM",
            timestamp=datetime(2026, 3, 13, 14, 43, tzinfo=UTC),
            open=247.9,
            high=248.0,
            low=247.5,
            close=247.67,
            volume=6000.0,
        ),
        volume_ratio=2.08,
        score_feature=2.76,
        reason="iwm confirmed",
    )

    assert _score_candidate(iwm_confirmed, option_entry_price=0.94) > _score_candidate(
        qqq_early,
        option_entry_price=2.23,
    )


def test_portfolio_service_selects_highest_ranked_candidate(monkeypatch) -> None:
    repository = FakeRepository(saved_runs=[])
    service = StoredPortfolioBacktestService(repository=repository, risk=RiskConfig())
    qqq_candidate = PortfolioCandidate(
        symbol="QQQ",
        setup=SETUPS[0],
        bias=Bias.BEARISH,
        candle=Candle(
            symbol="QQQ",
            timestamp=datetime(2026, 3, 13, 14, 19, tzinfo=UTC),
            open=600.0,
            high=600.2,
            low=599.8,
            close=599.98,
            volume=5000.0,
        ),
        volume_ratio=1.58,
        score_feature=1.81,
        reason="qqq early",
    )
    iwm_candidate = PortfolioCandidate(
        symbol="IWM",
        setup=SETUPS[1],
        bias=Bias.BEARISH,
        candle=Candle(
            symbol="IWM",
            timestamp=datetime(2026, 3, 13, 14, 43, tzinfo=UTC),
            open=247.9,
            high=248.0,
            low=247.5,
            close=247.67,
            volume=6000.0,
        ),
        volume_ratio=2.08,
        score_feature=2.76,
        reason="iwm confirmed",
    )

    def fake_find_candidate(symbol: str, candles: list[Candle], setup):  # noqa: ANN001
        if symbol == "QQQ" and setup.name == "early":
            return qqq_candidate
        if symbol == "IWM" and setup.name == "confirmed":
            return iwm_candidate
        return None

    def fake_select_option_contract(repository, candidate, session_date):  # noqa: ANN001
        price = 2.23 if candidate.symbol == "QQQ" else 0.94
        return (
            f"{candidate.symbol}260313P00000000",
            [
                Candle(
                    symbol=f"{candidate.symbol}260313P00000000",
                    timestamp=candidate.candle.timestamp,
                    open=price,
                    high=price + 0.1,
                    low=price - 0.1,
                    close=price,
                    volume=10.0,
                )
            ],
            price,
        )

    def fake_score_candidate(candidate: PortfolioCandidate, option_entry_price: float) -> float:
        if candidate.symbol == "QQQ":
            return 10.0
        return 25.0

    def fake_replay(self, contract, entry_price, quantity, stop_price, quotes):  # noqa: ANN001
        return ReplayResult(
            symbol=contract.underlying,
            trades=1,
            wins=1,
            losses=0,
            realized_pnl=710.0,
            average_pnl=710.0,
            max_win=710.0,
            max_loss=710.0,
        )

    monkeypatch.setattr(
        "codex_trader.services.portfolio_backtest._find_candidate",
        fake_find_candidate,
    )
    monkeypatch.setattr(
        "codex_trader.services.portfolio_backtest._select_option_contract",
        fake_select_option_contract,
    )
    monkeypatch.setattr(
        "codex_trader.services.portfolio_backtest._score_candidate",
        fake_score_candidate,
    )
    monkeypatch.setattr(
        "codex_trader.services.replay.ReplayService.run_position_replay",
        fake_replay,
    )

    result = service.run_session(
        underlyings=("SPY", "QQQ", "IWM"),
        session_date=date(2026, 3, 13),
    )

    assert result.underlying == "IWM"
    assert result.setup_name == "confirmed"
    assert result.replay.realized_pnl == 710.0
    assert repository.saved_runs[0][0] == "2026-03-13:confirmed:IWM"


def test_portfolio_run_range_skips_weekends() -> None:
    class StubPortfolioService(StoredPortfolioBacktestService):
        def __init__(self) -> None:
            pass

        def run_session(self, underlyings: tuple[str, ...], session_date: date) -> PortfolioRun:
            return PortfolioRun(
                session_date=session_date,
                underlying="QQQ",
                setup_name="early",
                bias="bullish",
                contract_symbol="QQQ260313C00000000",
                replay=ReplayResult(
                    symbol="QQQ",
                    trades=1,
                    wins=1,
                    losses=0,
                    realized_pnl=100.0,
                    average_pnl=100.0,
                    max_win=100.0,
                    max_loss=100.0,
                ),
                entry_time_utc=datetime(2026, 3, 13, 14, 30, tzinfo=UTC),
                entry_price=1.5,
                reason="stub",
                selection_score=10.0,
            )

    results = StubPortfolioService().run_range(
        underlyings=("SPY", "QQQ", "IWM"),
        start_date=date(2026, 3, 13),
        end_date=date(2026, 3, 16),
    )

    assert [item.session_date for item in results] == [date(2026, 3, 13), date(2026, 3, 16)]
    assert render_portfolio_range_summary(results) == (
        "days=2, positive_days=2, negative_days=0, flat_days=0, realized_pnl=$200.00"
    )


def test_portfolio_run_range_skips_missing_holiday_sessions() -> None:
    class StubPortfolioService(StoredPortfolioBacktestService):
        def __init__(self) -> None:
            pass

        def run_session(self, underlyings: tuple[str, ...], session_date: date) -> PortfolioRun:
            if session_date == date(2026, 1, 19):
                raise ValueError("No underlying bars returned for SPY on 2026-01-19.")
            return PortfolioRun(
                session_date=session_date,
                underlying="IWM",
                setup_name="confirmed",
                bias="bearish",
                contract_symbol="IWM260120P00000000",
                replay=ReplayResult(
                    symbol="IWM",
                    trades=1,
                    wins=1,
                    losses=0,
                    realized_pnl=75.0,
                    average_pnl=75.0,
                    max_win=75.0,
                    max_loss=75.0,
                ),
                entry_time_utc=datetime(2026, 1, 20, 15, 30, tzinfo=UTC),
                entry_price=0.95,
                reason="stub",
                selection_score=8.0,
            )

    results = StubPortfolioService().run_range(
        underlyings=("SPY", "QQQ", "IWM"),
        start_date=date(2026, 1, 16),
        end_date=date(2026, 1, 20),
    )

    assert [item.session_date for item in results] == [date(2026, 1, 16), date(2026, 1, 20)]


def test_find_candidate_skips_overextended_early_volume() -> None:
    candles: list[Candle] = []
    start = datetime(2026, 3, 13, 13, 30, tzinfo=UTC)
    for index in range(60):
        close = 100.0 + (index * 0.1)
        volume = 400.0 if index == 48 else 100.0
        candles.append(
            Candle(
                symbol="QQQ",
                timestamp=start + timedelta(minutes=index),
                open=close - 0.05,
                high=close + 0.1,
                low=close - 0.1,
                close=close,
                volume=volume,
            )
        )

    candidate = _find_candidate(symbol="QQQ", candles=candles, setup=SETUPS[0])

    assert candidate is None
