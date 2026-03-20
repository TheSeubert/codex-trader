"""Daily multi-symbol replay selection for 0DTE options."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from codex_trader.adapters.alpaca.client import build_option_symbol
from codex_trader.config.settings import (
    DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS,
    RiskConfig,
    historical_level_detection_config,
)
from codex_trader.domain.models import Bias, Candle, OptionContract, OptionRight, ReplayResult
from codex_trader.services.backtest import _bars_to_quotes, _determine_quantity
from codex_trader.services.replay import ReplayService
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.indicators import ema, vwap
from codex_trader.strategies.levels import (
    BreakHoldRetestMatch,
    DetectedLevel,
    LevelDetectionConfig,
    build_level_book,
    match_break_hold_retest,
)
from codex_trader.utils.time import EASTERN_TZ, session_bounds_utc, to_market_time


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
    level_price: float | None
    level_strength: float
    level_score: float
    has_qualifying_level_context: bool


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
    quantity: int
    stop_price: float
    position_cost: float
    reason: str
    selection_score: float


IWM_CONFIRMED_BULLISH_NO_CONTEXT_STOP_GRACE_MINUTES = 15


@dataclass(frozen=True)
class PortfolioSelectorConfig:
    """Historical-level and ranking weights for portfolio selection."""

    historical_lookback_days: int = DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS
    level_feature_weight: float = 0.005
    level_score_weight: float = 0.01
    level_strength_weight: float = 0.005
    missing_level_penalty: float = 0.10
    minimum_level_strength: float = 1.0
    minimum_target_room_pct: float = 0.001
    level_detection: LevelDetectionConfig = field(default_factory=historical_level_detection_config)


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
    "iwm_late": 0.0,
    "spy_early": 0.0,
    "qqq_early": 0.0,
    "cheap_confirmed": -1.0,
}

CONFIRMED_STOP_FACTOR = 0.69


class StoredPortfolioBacktestService:
    """Pick one trade per day across SPY, QQQ, and IWM using stored data."""

    def __init__(
        self,
        repository: TradingRepository,
        risk: RiskConfig,
        selector_config: PortfolioSelectorConfig | None = None,
    ) -> None:
        self._repository = repository
        self._risk = risk
        self._selector_config = selector_config or PortfolioSelectorConfig()

    def run_session(self, underlyings: tuple[str, ...], session_date: date) -> PortfolioRun:
        """Select the highest-ranked candidate for one trading day."""
        ranked_candidates: list[tuple[float, PortfolioCandidate, str, list[Candle], float]] = []
        for symbol in underlyings:
            stock_bars = self._repository.load_underlying_bars(
                symbol=symbol,
                session_date=session_date,
            )
            if not stock_bars:
                continue
            historical_levels = self._load_historical_levels(
                symbol=symbol,
                session_date=session_date,
            )
            for setup in SETUPS:
                candidate = _find_candidate(
                    symbol=symbol,
                    candles=stock_bars,
                    setup=setup,
                    historical_levels=historical_levels,
                    config=self._selector_config,
                )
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
                        _score_candidate(
                            candidate=candidate,
                            option_entry_price=entry_price,
                            config=self._selector_config,
                        ),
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
        stop_price = round(entry_price * _effective_stop_factor(candidate), 2)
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
            stop_grace_minutes=_stop_grace_minutes_for_candidate(candidate),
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
            quantity=quantity,
            stop_price=stop_price,
            position_cost=round(entry_price * quantity * 100, 2),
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

    def _load_historical_levels(
        self,
        *,
        symbol: str,
        session_date: date,
    ) -> list[DetectedLevel]:
        if not hasattr(self._repository, "load_historical_levels"):
            return []
        stored_levels = self._repository.load_historical_levels(
            symbol=symbol,
            as_of_date=session_date,
            lookback_days=self._selector_config.historical_lookback_days,
            level_config=self._selector_config.level_detection,
        )
        if not stored_levels:
            session_start, _ = session_bounds_utc(session_date)
            historical_bars = self._repository.load_underlying_bars_between(
                symbol=symbol,
                start=session_start
                - timedelta(days=self._selector_config.historical_lookback_days),
                end=session_start - timedelta(minutes=1),
            )
            stored_levels = build_level_book(
                historical_bars,
                session_date=session_date,
                lookback_days=self._selector_config.historical_lookback_days,
                config=self._selector_config.level_detection,
            )
            self._repository.save_historical_levels(
                symbol=symbol,
                as_of_date=session_date,
                levels=stored_levels,
                lookback_days=self._selector_config.historical_lookback_days,
                level_config=self._selector_config.level_detection,
            )
        return stored_levels


def _find_candidate(
    symbol: str,
    candles: list[Candle],
    setup: PortfolioSetup,
    historical_levels: list[DetectedLevel],
    config: PortfolioSelectorConfig,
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
            if not historical_levels:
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
                    level_price=None,
                    level_strength=0.0,
                    level_score=0.0,
                    has_qualifying_level_context=False,
                )
            level_match = match_break_hold_retest(
                candles=candles,
                index=index,
                bias=Bias.BULLISH,
                levels=historical_levels,
                break_buffer_pct=0.0005,
                retest_tolerance_pct=0.0010,
                max_breakout_bars=4,
            )
            target_label = ""
            room_bonus = 0.0
            has_qualifying_level_context = level_match is not None and _qualifies_level_context(
                level_match=level_match,
                historical_levels=historical_levels,
                candle=candle,
                bias=Bias.BULLISH,
                config=config,
            )
            if has_qualifying_level_context:
                target_level = _next_target_level(
                    levels=historical_levels,
                    current_price=candle.close,
                    bias=Bias.BULLISH,
                    matched_level=level_match.level,
                )
                room_bonus = _target_room_pct(candle.close, target_level.price) * 100
                target_label = f" next_target={target_level.price:.2f}"
            return PortfolioCandidate(
                symbol=symbol,
                setup=setup,
                bias=Bias.BULLISH,
                candle=candle,
                volume_ratio=volume_ratio,
                score_feature=(
                    volume_ratio
                    + abs(candle.close - vwap_series[index]) / candle.close * 100
                    + room_bonus
                    + _level_feature_bonus(level_match, config, has_qualifying_level_context)
                ),
                reason=(
                    f"{symbol} {setup.name} bullish trend with volume_ratio={volume_ratio:.2f}"
                    f"{_level_reason(level_match)}{target_label}"
                ),
                level_price=level_match.level.price if level_match is not None else None,
                level_strength=level_match.level.strength if level_match is not None else 0.0,
                level_score=level_match.score if level_match is not None else 0.0,
                has_qualifying_level_context=has_qualifying_level_context,
            )

        if bearish:
            if not historical_levels:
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
                    level_price=None,
                    level_strength=0.0,
                    level_score=0.0,
                    has_qualifying_level_context=False,
                )
            level_match = match_break_hold_retest(
                candles=candles,
                index=index,
                bias=Bias.BEARISH,
                levels=historical_levels,
                break_buffer_pct=0.0005,
                retest_tolerance_pct=0.0010,
                max_breakout_bars=4,
            )
            target_label = ""
            room_bonus = 0.0
            has_qualifying_level_context = level_match is not None and _qualifies_level_context(
                level_match=level_match,
                historical_levels=historical_levels,
                candle=candle,
                bias=Bias.BEARISH,
                config=config,
            )
            if has_qualifying_level_context:
                target_level = _next_target_level(
                    levels=historical_levels,
                    current_price=candle.close,
                    bias=Bias.BEARISH,
                    matched_level=level_match.level,
                )
                room_bonus = _target_room_pct(candle.close, target_level.price) * 100
                target_label = f" next_target={target_level.price:.2f}"
            return PortfolioCandidate(
                symbol=symbol,
                setup=setup,
                bias=Bias.BEARISH,
                candle=candle,
                volume_ratio=volume_ratio,
                score_feature=(
                    volume_ratio
                    + abs(candle.close - vwap_series[index]) / candle.close * 100
                    + room_bonus
                    + _level_feature_bonus(level_match, config, has_qualifying_level_context)
                ),
                reason=(
                    f"{symbol} {setup.name} bearish trend with volume_ratio={volume_ratio:.2f}"
                    f"{_level_reason(level_match)}{target_label}"
                ),
                level_price=level_match.level.price if level_match is not None else None,
                level_strength=level_match.level.strength if level_match is not None else 0.0,
                level_score=level_match.score if level_match is not None else 0.0,
                has_qualifying_level_context=has_qualifying_level_context,
            )

    return None


def _qualifies_level_context(
    *,
    level_match: BreakHoldRetestMatch | None,
    historical_levels: list[DetectedLevel],
    candle: Candle,
    bias: Bias,
    config: PortfolioSelectorConfig,
) -> bool:
    if level_match is None:
        return False
    if level_match.level.strength < config.minimum_level_strength:
        return False
    target_level = _next_target_level(
        levels=historical_levels,
        current_price=candle.close,
        bias=bias,
        matched_level=level_match.level,
    )
    room_pct = _target_room_pct(candle.close, target_level.price)
    return room_pct >= config.minimum_target_room_pct


def _next_target_level(
    *,
    levels: list[DetectedLevel],
    current_price: float,
    bias: Bias,
    matched_level: DetectedLevel,
) -> DetectedLevel:
    if bias is Bias.BULLISH:
        for level in sorted(levels, key=lambda item: item.price):
            if level.price > max(current_price, matched_level.upper_bound):
                return level
    else:
        for level in sorted(levels, key=lambda item: item.price, reverse=True):
            if level.price < min(current_price, matched_level.lower_bound):
                return level
    return matched_level


def _target_room_pct(current_price: float, target_price: float) -> float:
    return abs(target_price - current_price) / current_price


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


def _effective_stop_factor(candidate: PortfolioCandidate) -> float:
    if candidate.setup.name == "confirmed":
        return min(candidate.setup.stop_factor, CONFIRMED_STOP_FACTOR)
    return candidate.setup.stop_factor


def _score_candidate(
    candidate: PortfolioCandidate,
    option_entry_price: float,
    config: PortfolioSelectorConfig,
) -> float:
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
        + (candidate.level_score * config.level_score_weight)
        + (candidate.level_strength * config.level_strength_weight)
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
    if not candidate.has_qualifying_level_context and _requires_context_penalty(
        setup=candidate.setup, bias=candidate.bias
    ):
        score -= config.missing_level_penalty
    return round(score, 4)


def _level_feature_bonus(  # noqa: ANN001
    level_match,
    config: PortfolioSelectorConfig,
    has_qualifying_level_context: bool,
) -> float:
    if level_match is None or not has_qualifying_level_context:
        return 0.0
    return max(0.0, level_match.score * config.level_feature_weight)


def _level_reason(level_match) -> str:  # noqa: ANN001
    if level_match is None:
        return ""
    return (
        f", level={level_match.level.price:.2f}"
        f", touches={level_match.level.touch_count}"
        f", break_bars={level_match.bars_since_break}"
    )


def _requires_context_penalty(*, setup: PortfolioSetup, bias: Bias) -> bool:
    return setup.name in {"confirmed", "late"} and bias is Bias.BULLISH


def _is_missing_session_error(error: ValueError) -> bool:
    message = str(error)
    return (
        "No stored replay candidates found" in message or "No underlying bars returned" in message
    )


def _stop_grace_minutes_for_candidate(candidate: PortfolioCandidate) -> int:
    if (
        candidate.symbol == "IWM"
        and candidate.setup.name == "confirmed"
        and candidate.bias is Bias.BULLISH
        and not candidate.has_qualifying_level_context
    ):
        return IWM_CONFIRMED_BULLISH_NO_CONTEXT_STOP_GRACE_MINUTES
    return 0
