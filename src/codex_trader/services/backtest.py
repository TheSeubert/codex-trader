"""Replay/backtest services powered by stored or live Alpaca market data."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from codex_trader.adapters.alpaca.client import AlpacaGateway, build_option_symbol
from codex_trader.config.settings import (
    DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS,
    RiskConfig,
    historical_level_detection_config,
)
from codex_trader.domain.models import (
    Bias,
    Candle,
    EntrySignal,
    OptionContract,
    OptionQuote,
    OptionRight,
    ReplayResult,
)
from codex_trader.domain.risk import DailyRiskManager
from codex_trader.services.replay import ReplayService
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.levels import (
    LevelDetectionConfig,
    build_level_book,
    levels_near_price,
)
from codex_trader.strategies.trend_pullback import (
    StrategyConfig,
    StrategyEntry,
    TrendPullbackStrategy,
)
from codex_trader.utils.time import session_bounds_utc


@dataclass(frozen=True)
class BacktestConfig:
    """Execution and contract-selection tunables for replay runs."""

    stop_loss_pct: float = 0.20
    target_option_premium: float = 1.75
    min_option_premium: float = 0.80
    max_option_premium: float = 2.80
    cooldown_minutes: int = 20


@dataclass(frozen=True)
class BacktestRun:
    """One executed backtest trade."""

    session_date: date
    contract_symbol: str
    bias: str
    replay: ReplayResult
    entry_time_utc: datetime
    exit_time_utc: datetime
    entry_price: float
    reason: str
    closing_reason: str
    score: float


@dataclass(frozen=True)
class DailyBacktestResult:
    """Aggregated replay result for one symbol on one session."""

    session_date: date
    symbol: str
    trades: tuple[BacktestRun, ...]
    realized_pnl: float
    wins: int
    losses: int


@dataclass(frozen=True)
class PreparedTrade:
    """A selected contract and the replay inputs required to trade it."""

    contract: OptionContract
    entry_time_utc: datetime
    entry_price: float
    stop_price: float
    quantity: int
    quotes: list[OptionQuote]


class RealDataBacktestService:
    """Run single-session backtests with live Alpaca historical queries."""

    def __init__(
        self,
        gateway: AlpacaGateway,
        repository: TradingRepository,
        risk: RiskConfig,
        strategy_config: StrategyConfig | None = None,
        backtest_config: BacktestConfig | None = None,
        historical_lookback_days: int = DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS,
        level_config: LevelDetectionConfig | None = None,
    ) -> None:
        self._gateway = gateway
        self._repository = repository
        self._risk = risk
        self._strategy = TrendPullbackStrategy(strategy_config)
        self._strategy_config = strategy_config or StrategyConfig()
        self._backtest_config = backtest_config or BacktestConfig()
        self._historical_lookback_days = historical_lookback_days
        self._level_config = level_config or historical_level_detection_config()

    def run_session(self, underlying: str, session_date: date) -> BacktestRun:
        """Run the first qualifying trade from live historical data."""
        session_start, session_end = session_bounds_utc(session_date)
        stock_bars = self._gateway.fetch_stock_bars(
            symbol=underlying,
            start=session_start,
            end=session_end,
        )
        historical_levels = self._load_historical_levels(
            underlying=underlying,
            session_date=session_date,
            reference_price=stock_bars[0].open,
        )
        entries = self._strategy.find_entries(
            symbol=underlying,
            candles=stock_bars,
            historical_levels=historical_levels,
        )
        if not entries:
            raise ValueError(
                f"No qualifying entry signal found for {underlying} on {session_date}."
            )
        return _run_candidate_backtest(
            entry=entries[0],
            underlying=underlying,
            session_date=session_date,
            option_bar_loader=self._gateway.fetch_option_bars,
            repository=self._repository,
            risk=self._risk,
            backtest_config=self._backtest_config,
            run_label=session_date.isoformat(),
        )

    def _load_historical_levels(
        self,
        *,
        underlying: str,
        session_date: date,
        reference_price: float,
    ) -> list:
        stored_levels = self._repository.load_historical_levels(
            symbol=underlying,
            as_of_date=session_date,
            lookback_days=self._historical_lookback_days,
            level_config=self._level_config,
        )
        if not stored_levels:
            session_start, _ = session_bounds_utc(session_date)
            historical_bars = self._gateway.fetch_stock_bars(
                symbol=underlying,
                start=session_start - timedelta(days=self._historical_lookback_days),
                end=session_start - timedelta(minutes=1),
            )
            stored_levels = build_level_book(
                historical_bars,
                session_date=session_date,
                lookback_days=self._historical_lookback_days,
                config=self._level_config,
            )
            self._repository.save_historical_levels(
                symbol=underlying,
                as_of_date=session_date,
                levels=stored_levels,
                lookback_days=self._historical_lookback_days,
                level_config=self._level_config,
            )
        return levels_near_price(
            levels=stored_levels,
            reference_price=reference_price,
            percent_band=self._level_config.near_price_band_pct,
        )


class StoredDataBacktestService:
    """Run single or multi-trade session backtests from local SQLite bars."""

    def __init__(
        self,
        repository: TradingRepository,
        risk: RiskConfig,
        strategy_config: StrategyConfig | None = None,
        backtest_config: BacktestConfig | None = None,
        historical_lookback_days: int = DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS,
        level_config: LevelDetectionConfig | None = None,
    ) -> None:
        self._repository = repository
        self._risk = risk
        self._strategy = TrendPullbackStrategy(strategy_config)
        self._strategy_config = strategy_config or StrategyConfig()
        self._backtest_config = backtest_config or BacktestConfig()
        self._historical_lookback_days = historical_lookback_days
        self._level_config = level_config or historical_level_detection_config()

    def run_session(self, underlying: str, session_date: date) -> BacktestRun:
        """Run the first qualifying trade from stored session data."""
        stock_bars = self._load_stock_bars(underlying=underlying, session_date=session_date)
        historical_levels = self._load_historical_levels(
            underlying=underlying,
            session_date=session_date,
            reference_price=stock_bars[0].open,
        )
        entries = self._strategy.find_entries(
            symbol=underlying,
            candles=stock_bars,
            historical_levels=historical_levels,
        )
        if not entries:
            raise ValueError(
                f"No qualifying entry signal found for {underlying} on {session_date}."
            )
        return _run_candidate_backtest(
            entry=entries[0],
            underlying=underlying,
            session_date=session_date,
            option_bar_loader=self._option_bar_loader(session_date),
            repository=self._repository,
            risk=self._risk,
            backtest_config=self._backtest_config,
            run_label=session_date.isoformat(),
        )

    def run_multi_trade_session(self, underlying: str, session_date: date) -> DailyBacktestResult:
        """Run up to the configured trade count for one symbol/session."""
        stock_bars = self._load_stock_bars(underlying=underlying, session_date=session_date)
        historical_levels = self._load_historical_levels(
            underlying=underlying,
            session_date=session_date,
            reference_price=stock_bars[0].open,
        )
        entries = self._strategy.find_entries(
            symbol=underlying,
            candles=stock_bars,
            historical_levels=historical_levels,
        )
        if not entries:
            return DailyBacktestResult(
                session_date=session_date,
                symbol=underlying,
                trades=(),
                realized_pnl=0.0,
                wins=0,
                losses=0,
            )

        daily_risk = DailyRiskManager(self._risk)
        cooldown = timedelta(minutes=self._backtest_config.cooldown_minutes)
        next_allowed_entry = session_bounds_utc(session_date)[0]
        trade_runs: list[BacktestRun] = []
        option_bar_loader = self._option_bar_loader(session_date)

        for entry in entries:
            if entry.candle.timestamp < next_allowed_entry:
                continue
            if daily_risk.state.trades_taken >= self._risk.max_trades_per_day:
                break
            if abs(min(daily_risk.state.realized_pnl, 0.0)) >= self._risk.max_daily_loss:
                break

            trade_run = _run_candidate_backtest(
                entry=entry,
                underlying=underlying,
                session_date=session_date,
                option_bar_loader=option_bar_loader,
                repository=self._repository,
                risk=self._risk,
                backtest_config=self._backtest_config,
                daily_risk=daily_risk,
                run_label=(
                    f"{session_date.isoformat()}:{underlying}:{entry.candle.timestamp.isoformat()}"
                ),
            )
            if trade_run is None:
                continue

            trade_runs.append(trade_run)
            next_allowed_entry = trade_run.exit_time_utc + cooldown

        realized_pnl = round(sum(item.replay.realized_pnl for item in trade_runs), 2)
        wins = sum(1 for item in trade_runs if item.replay.realized_pnl > 0)
        losses = sum(1 for item in trade_runs if item.replay.realized_pnl <= 0)
        return DailyBacktestResult(
            session_date=session_date,
            symbol=underlying,
            trades=tuple(trade_runs),
            realized_pnl=realized_pnl,
            wins=wins,
            losses=losses,
        )

    def _load_stock_bars(self, underlying: str, session_date: date) -> list[Candle]:
        stock_bars = self._repository.load_underlying_bars(
            symbol=underlying,
            session_date=session_date,
        )
        if not stock_bars:
            raise ValueError(f"No underlying bars returned for {underlying} on {session_date}.")
        return stock_bars

    def _option_bar_loader(
        self, session_date: date
    ) -> Callable[[str, datetime, datetime], list[Candle]]:
        return lambda symbol, _start, _end: self._repository.load_option_bars(
            symbol=symbol,
            session_date=session_date,
        )

    def _load_historical_levels(
        self,
        *,
        underlying: str,
        session_date: date,
        reference_price: float,
    ) -> list:
        stored_levels = self._repository.load_historical_levels(
            symbol=underlying,
            as_of_date=session_date,
            lookback_days=self._historical_lookback_days,
            level_config=self._level_config,
        )
        if not stored_levels:
            session_start, _ = session_bounds_utc(session_date)
            historical_bars = self._repository.load_underlying_bars_between(
                symbol=underlying,
                start=session_start - timedelta(days=self._historical_lookback_days),
                end=session_start - timedelta(minutes=1),
            )
            stored_levels = build_level_book(
                historical_bars,
                session_date=session_date,
                lookback_days=self._historical_lookback_days,
                config=self._level_config,
            )
            self._repository.save_historical_levels(
                symbol=underlying,
                as_of_date=session_date,
                levels=stored_levels,
                lookback_days=self._historical_lookback_days,
                level_config=self._level_config,
            )
        return levels_near_price(
            levels=stored_levels,
            reference_price=reference_price,
            percent_band=self._level_config.near_price_band_pct,
        )


def _run_candidate_backtest(
    entry: StrategyEntry,
    underlying: str,
    session_date: date,
    option_bar_loader: Callable[[str, datetime, datetime], list[Candle]],
    repository: TradingRepository,
    risk: RiskConfig,
    backtest_config: BacktestConfig,
    run_label: str,
    daily_risk: DailyRiskManager | None = None,
) -> BacktestRun | None:
    session_start, session_end = session_bounds_utc(session_date)
    prepared_trade = _prepare_trade(
        entry=entry,
        underlying=underlying,
        session_date=session_date,
        option_bar_loader=option_bar_loader,
        risk=risk,
        backtest_config=backtest_config,
        session_start=session_start,
        session_end=session_end,
    )
    if prepared_trade is None:
        return None

    if daily_risk is not None:
        approved, _ = daily_risk.can_open_position(
            signal=EntrySignal(
                contract=prepared_trade.contract,
                generated_at=prepared_trade.entry_time_utc,
                bias=entry.bias,
                confidence=min(entry.score / 20.0, 1.0),
                premium_target=prepared_trade.entry_price,
                reason=entry.reason,
            ),
            quantity=prepared_trade.quantity,
        )
        if not approved:
            return None

    replay_execution = ReplayService(risk).run_position_replay_detailed(
        contract=prepared_trade.contract,
        entry_price=prepared_trade.entry_price,
        quantity=prepared_trade.quantity,
        stop_price=prepared_trade.stop_price,
        quotes=prepared_trade.quotes,
    )
    repository.save_replay_result(
        run_label=run_label,
        result=replay_execution.result,
    )
    if daily_risk is not None:
        daily_risk.register_trade_close(replay_execution.result.realized_pnl)

    return BacktestRun(
        session_date=session_date,
        contract_symbol=prepared_trade.contract.symbol,
        bias=entry.bias.value,
        replay=replay_execution.result,
        entry_time_utc=prepared_trade.entry_time_utc,
        exit_time_utc=replay_execution.closed_at,
        entry_price=prepared_trade.entry_price,
        reason=entry.reason,
        closing_reason=replay_execution.closing_reason,
        score=entry.score,
    )


def _prepare_trade(
    entry: StrategyEntry,
    underlying: str,
    session_date: date,
    option_bar_loader: Callable[[str, datetime, datetime], list[Candle]],
    risk: RiskConfig,
    backtest_config: BacktestConfig,
    session_start: datetime,
    session_end: datetime,
) -> PreparedTrade | None:
    option_right = OptionRight.CALL if entry.bias is Bias.BULLISH else OptionRight.PUT
    contract_symbol, option_bars = _select_contract(
        underlying=underlying,
        session_date=session_date,
        underlying_price=entry.candle.close,
        option_right=option_right,
        start=max(entry.candle.timestamp, session_start),
        end=session_end,
        option_bar_loader=option_bar_loader,
        target_option_premium=backtest_config.target_option_premium,
        min_option_premium=backtest_config.min_option_premium,
        max_option_premium=backtest_config.max_option_premium,
    )
    if not option_bars:
        return None

    entry_bar = option_bars[0]
    entry_price = entry_bar.close
    stop_price = round(entry_price * (1 - backtest_config.stop_loss_pct), 2)
    quantity = _determine_quantity(
        entry_price=entry_price,
        stop_price=stop_price,
        risk=risk,
        risk_budget=_trade_risk_budget(risk),
    )
    return PreparedTrade(
        contract=OptionContract(
            symbol=contract_symbol,
            underlying=underlying,
            expiration=session_date.isoformat(),
            strike=_extract_strike_from_symbol(contract_symbol),
            right=option_right,
        ),
        entry_time_utc=entry_bar.timestamp,
        entry_price=entry_price,
        stop_price=stop_price,
        quantity=quantity,
        quotes=_bars_to_quotes(option_bars),
    )


def _select_contract(
    underlying: str,
    session_date: date,
    underlying_price: float,
    option_right: OptionRight,
    start: datetime,
    end: datetime,
    option_bar_loader: Callable[[str, datetime, datetime], list[Candle]],
    target_option_premium: float,
    min_option_premium: float,
    max_option_premium: float,
) -> tuple[str, list[Candle]]:
    base_strike = round(underlying_price)
    directional_steps = [0, 1, 2, -1, 3, -2]
    if option_right is OptionRight.PUT:
        directional_steps = [0, -1, -2, 1, -3, 2]

    candidate_contracts: list[tuple[float, float, str, list[Candle]]] = []
    for step in directional_steps:
        strike = base_strike + step
        symbol = build_option_symbol(
            underlying=underlying,
            expiration=session_date,
            right=option_right,
            strike=float(strike),
        )
        option_bars = option_bar_loader(symbol, start, end)
        if not option_bars:
            continue

        filtered_bars = [bar for bar in option_bars if start <= bar.timestamp <= end]
        if not filtered_bars:
            continue

        entry_price = filtered_bars[0].close
        premium_distance = abs(entry_price - target_option_premium)
        if min_option_premium <= entry_price <= max_option_premium:
            candidate_contracts.append((0.0, premium_distance, symbol, filtered_bars))
        else:
            candidate_contracts.append((1.0, premium_distance, symbol, filtered_bars))

    if not candidate_contracts:
        raise ValueError(
            f"Unable to find option bars for {underlying} {session_date} {option_right.value}."
        )

    _, _, selected_symbol, selected_bars = min(candidate_contracts)
    return selected_symbol, selected_bars


def _bars_to_quotes(option_bars: list[Candle]) -> list[OptionQuote]:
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


def _trade_risk_budget(risk: RiskConfig) -> float:
    return round(risk.max_daily_loss / max(risk.max_trades_per_day, 1), 2)


def _determine_quantity(
    entry_price: float,
    stop_price: float,
    risk: RiskConfig,
    risk_budget: float | None = None,
) -> int:
    capital_quantity = int(risk.max_position_capital // (entry_price * 100))
    simulated_spread = max(stop_price * 0.01, 0.02)
    expected_stop_fill = max(stop_price - simulated_spread, 0.01)
    per_contract_risk = max((entry_price - expected_stop_fill) * 100, 1.0)
    allowed_risk = risk_budget if risk_budget is not None else risk.max_daily_loss
    risk_quantity = int(allowed_risk // per_contract_risk)
    quantity = min(capital_quantity, risk_quantity)
    if quantity <= 0:
        raise ValueError(
            f"Entry price {entry_price:.2f} exceeds configured risk/capital constraints."
        )
    return quantity
