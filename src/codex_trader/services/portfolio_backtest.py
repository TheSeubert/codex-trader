"""Daily multi-symbol replay selection for 0DTE options."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from codex_trader.adapters.alpaca.client import build_option_symbol
from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import Bias, Candle, OptionContract, OptionRight, ReplayResult
from codex_trader.services.backtest import _bars_to_quotes, _determine_quantity
from codex_trader.services.replay import ReplayService
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.indicators import ema, vwap
from codex_trader.utils.time import EASTERN_TZ, to_market_time


@dataclass(frozen=True)
class PortfolioSetup:
    """One intraday entry setup with contract-selection constraints."""

    name: str
    start_time: time
    volume_ratio_min: float
    volume_ratio_max: float | None
    require_opening_range_break: bool
    require_ema200_alignment: bool
    strike_offset: int
    stop_factor: float
    premium_min: float
    premium_max: float


@dataclass(frozen=True)
class PortfolioCandidate:
    """A candidate trade before replay execution."""

    symbol: str
    setup: PortfolioSetup
    bias: Bias
    candle: Candle
    volume_ratio: float
    score_feature: float
    reason: str


@dataclass(frozen=True)
class PortfolioRun:
    """One selected daily trade across multiple underlyings."""

    session_date: date
    underlying: str
    setup_name: str
    bias: str
    contract_symbol: str
    replay: ReplayResult
    entry_time_utc: datetime
    entry_price: float
    reason: str
    selection_score: float


SETUPS = (
    PortfolioSetup(
        name="early",
        start_time=time(10, 18),
        volume_ratio_min=1.05,
        volume_ratio_max=2.5,
        require_opening_range_break=False,
        require_ema200_alignment=False,
        strike_offset=0,
        stop_factor=0.70,
        premium_min=0.0,
        premium_max=99.0,
    ),
    PortfolioSetup(
        name="confirmed",
        start_time=time(10, 30),
        volume_ratio_min=1.20,
        volume_ratio_max=None,
        require_opening_range_break=True,
        require_ema200_alignment=True,
        strike_offset=1,
        stop_factor=0.75,
        premium_min=0.35,
        premium_max=1.20,
    ),
    PortfolioSetup(
        name="late",
        start_time=time(11, 0),
        volume_ratio_min=1.20,
        volume_ratio_max=None,
        require_opening_range_break=True,
        require_ema200_alignment=True,
        strike_offset=1,
        stop_factor=0.75,
        premium_min=0.35,
        premium_max=1.20,
    ),
)

RANKING_WEIGHTS = {
    "const": 1.411606841261893,
    "symbol": {
        "SPY": -2.854090024948183,
        "QQQ": 0.15689527680957527,
        "IWM": -0.16545740123482444,
    },
    "setup": {
        "early": 2.5136954986558857,
        "confirmed": 2.369998628149399,
        "late": 2.052547811119921,
    },
    "bias": {
        Bias.BEARISH: 1.0,
        Bias.BULLISH: 0.9287039115011892,
    },
    "premium": 1.0,
    "score_feature": 1.721626141639041,
    "volume_ratio": -0.8974837552912005,
    "minutes": 0.0,
    "iwm_confirmed": 2.0,
    "iwm_late": -2.0,
    "spy_early": 2.231675397017993,
    "qqq_early": 0.0,
    "cheap_confirmed": -1.0,
}


class StoredPortfolioBacktestService:
    """Pick one trade per day across SPY, QQQ, and IWM using stored data."""

    def __init__(self, repository: TradingRepository, risk: RiskConfig) -> None:
        self._repository = repository
        self._risk = risk

    def run_session(self, underlyings: tuple[str, ...], session_date: date) -> PortfolioRun:
        """Select the highest-ranked candidate for one trading day."""
        ranked_candidates: list[tuple[float, PortfolioCandidate, str, list[Candle], float]] = []
        for symbol in underlyings:
            stock_bars = self._repository.load_underlying_bars(
                symbol=symbol, session_date=session_date
            )
            if not stock_bars:
                continue
            for setup in SETUPS:
                candidate = _find_candidate(symbol=symbol, candles=stock_bars, setup=setup)
                if candidate is None:
                    continue
                contract_data = _select_option_contract(
                    repository=self._repository,
                    candidate=candidate,
                    session_date=session_date,
                )
                if contract_data is None:
                    continue
                contract_symbol, option_bars, entry_price = contract_data
                ranked_candidates.append(
                    (
                        _score_candidate(candidate=candidate, option_entry_price=entry_price),
                        candidate,
                        contract_symbol,
                        option_bars,
                        entry_price,
                    )
                )

        if not ranked_candidates:
            raise ValueError(f"No stored replay candidates found for {session_date}.")

        selection_score, candidate, contract_symbol, option_bars, entry_price = max(
            ranked_candidates,
            key=lambda item: item[0],
        )
        stop_price = round(entry_price * candidate.setup.stop_factor, 2)
        quantity = _determine_quantity(
            entry_price=entry_price,
            stop_price=stop_price,
            risk=self._risk,
        )
        replay = ReplayService(self._risk).run_position_replay(
            contract=OptionContract(
                symbol=contract_symbol,
                underlying=candidate.symbol,
                expiration=session_date.isoformat(),
                strike=int(contract_symbol[-8:]) / 1000.0,
                right=OptionRight.CALL if candidate.bias is Bias.BULLISH else OptionRight.PUT,
            ),
            entry_price=entry_price,
            quantity=quantity,
            stop_price=stop_price,
            quotes=_bars_to_quotes(option_bars),
        )
        self._repository.save_replay_result(
            run_label=f"{session_date.isoformat()}:{candidate.setup.name}:{candidate.symbol}",
            result=replay,
        )
        return PortfolioRun(
            session_date=session_date,
            underlying=candidate.symbol,
            setup_name=candidate.setup.name,
            bias=candidate.bias.value,
            contract_symbol=contract_symbol,
            replay=replay,
            entry_time_utc=candidate.candle.timestamp,
            entry_price=entry_price,
            reason=candidate.reason,
            selection_score=round(selection_score, 4),
        )

    def run_range(
        self,
        underlyings: tuple[str, ...],
        start_date: date,
        end_date: date,
    ) -> list[PortfolioRun]:
        """Run the selector across a date range, skipping weekends."""
        runs: list[PortfolioRun] = []
        current = start_date
        while current <= end_date:
            if current.weekday() < 5:
                try:
                    runs.append(self.run_session(underlyings=underlyings, session_date=current))
                except ValueError as exc:
                    if _is_missing_session_error(exc):
                        current += timedelta(days=1)
                        continue
                    raise
            current += timedelta(days=1)
        return runs


def _find_candidate(
    symbol: str,
    candles: list[Candle],
    setup: PortfolioSetup,
) -> PortfolioCandidate | None:
    closes = [candle.close for candle in candles]
    ema_8 = ema(closes, 8)
    ema_13 = ema(closes, 13)
    ema_48 = ema(closes, 48)
    ema_200 = ema(closes, 200)
    vwap_series = vwap(candles)
    opening_range_high = max(candle.high for candle in candles[:30])
    opening_range_low = min(candle.low for candle in candles[:30])

    for index in range(48, len(candles)):
        candle = candles[index]
        market_time = candle.timestamp.astimezone(EASTERN_TZ)
        if market_time.time() < setup.start_time or market_time.hour >= 14:
            continue

        average_volume = sum(item.volume for item in candles[index - 20 : index]) / 20
        volume_ratio = candle.volume / average_volume if average_volume else 0.0
        if volume_ratio < setup.volume_ratio_min:
            continue
        if setup.volume_ratio_max is not None and volume_ratio > setup.volume_ratio_max:
            continue

        bullish = candle.close > vwap_series[index] and ema_8[index] > ema_13[index] > ema_48[index]
        bearish = candle.close < vwap_series[index] and ema_8[index] < ema_13[index] < ema_48[index]
        if setup.require_ema200_alignment:
            bullish = bullish and candle.close > ema_200[index]
            bearish = bearish and candle.close < ema_200[index]
        if setup.require_opening_range_break:
            bullish = bullish and candle.close > opening_range_high
            bearish = bearish and candle.close < opening_range_low

        if bullish:
            return PortfolioCandidate(
                symbol=symbol,
                setup=setup,
                bias=Bias.BULLISH,
                candle=candle,
                volume_ratio=volume_ratio,
                score_feature=volume_ratio
                + abs(candle.close - vwap_series[index]) / candle.close * 100,
                reason=(
                    f"{symbol} {setup.name} bullish trend with volume_ratio={volume_ratio:.2f}"
                ),
            )

        if bearish:
            return PortfolioCandidate(
                symbol=symbol,
                setup=setup,
                bias=Bias.BEARISH,
                candle=candle,
                volume_ratio=volume_ratio,
                score_feature=volume_ratio
                + abs(candle.close - vwap_series[index]) / candle.close * 100,
                reason=(
                    f"{symbol} {setup.name} bearish trend with volume_ratio={volume_ratio:.2f}"
                ),
            )

    return None


def _select_option_contract(
    repository: TradingRepository,
    candidate: PortfolioCandidate,
    session_date: date,
) -> tuple[str, list[Candle], float] | None:
    right = OptionRight.CALL if candidate.bias is Bias.BULLISH else OptionRight.PUT
    base_strike = round(candidate.candle.close)
    if right is OptionRight.CALL:
        if candidate.setup.strike_offset == 0:
            strike_candidates = [base_strike, base_strike + 1, base_strike - 1]
        else:
            strike_candidates = [
                base_strike + candidate.setup.strike_offset,
                base_strike + candidate.setup.strike_offset + 1,
                base_strike,
                base_strike + candidate.setup.strike_offset + 2,
            ]
    else:
        if candidate.setup.strike_offset == 0:
            strike_candidates = [base_strike, base_strike - 1, base_strike + 1]
        else:
            strike_candidates = [
                base_strike - candidate.setup.strike_offset,
                base_strike - candidate.setup.strike_offset - 1,
                base_strike,
                base_strike - candidate.setup.strike_offset - 2,
            ]

    for strike in strike_candidates:
        option_symbol = build_option_symbol(
            underlying=candidate.symbol,
            expiration=session_date,
            right=right,
            strike=float(strike),
        )
        option_bars = [
            bar
            for bar in repository.load_option_bars(symbol=option_symbol, session_date=session_date)
            if bar.timestamp >= candidate.candle.timestamp
        ]
        if not option_bars:
            continue
        entry_price = option_bars[0].close
        if not candidate.setup.premium_min <= entry_price <= candidate.setup.premium_max:
            continue
        return option_symbol, option_bars, entry_price

    return None


def _score_candidate(candidate: PortfolioCandidate, option_entry_price: float) -> float:
    market_time = to_market_time(candidate.candle.timestamp)
    minutes_after_ten = (market_time.hour * 60 + market_time.minute) - 600
    score = (
        RANKING_WEIGHTS["const"]
        + RANKING_WEIGHTS["symbol"].get(candidate.symbol, 0.0)
        + RANKING_WEIGHTS["setup"][candidate.setup.name]
        + RANKING_WEIGHTS["bias"][candidate.bias]
        + (RANKING_WEIGHTS["premium"] * option_entry_price)
        + (RANKING_WEIGHTS["score_feature"] * candidate.score_feature)
        + (RANKING_WEIGHTS["volume_ratio"] * candidate.volume_ratio)
        + (RANKING_WEIGHTS["minutes"] * (minutes_after_ten / 60.0))
    )
    if candidate.symbol == "IWM" and candidate.setup.name == "confirmed":
        score += RANKING_WEIGHTS["iwm_confirmed"]
    if candidate.symbol == "IWM" and candidate.setup.name == "late":
        score += RANKING_WEIGHTS["iwm_late"]
    if candidate.symbol == "SPY" and candidate.setup.name == "early":
        score += RANKING_WEIGHTS["spy_early"]
    if candidate.symbol == "QQQ" and candidate.setup.name == "early":
        score += RANKING_WEIGHTS["qqq_early"]
    if candidate.setup.name in {"confirmed", "late"} and option_entry_price < 1.0:
        score += RANKING_WEIGHTS["cheap_confirmed"]
    return score


def _is_missing_session_error(error: ValueError) -> bool:
    message = str(error)
    return (
        "No stored replay candidates found" in message or "No underlying bars returned" in message
    )
