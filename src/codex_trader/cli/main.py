"""CLI entrypoints for codex-trader."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import typer

from codex_trader.adapters.alpaca.client import AlpacaGateway
from codex_trader.config.settings import load_config
from codex_trader.domain.models import Candle, OptionContract, OptionQuote, OptionRight
from codex_trader.reporting.summary import (
    render_daily_backtest_summary,
    render_portfolio_range_summary,
    render_portfolio_run_summary,
    render_range_backtest_summary,
    render_replay_summary,
)
from codex_trader.services.backtest import (
    BacktestConfig,
    DailyBacktestResult,
    RealDataBacktestService,
    StoredDataBacktestService,
)
from codex_trader.services.ingestion import IngestionService
from codex_trader.services.planning import PlanningService
from codex_trader.services.portfolio_backtest import StoredPortfolioBacktestService
from codex_trader.services.replay import ReplayService
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.trend_pullback import StrategyConfig
from codex_trader.utils.time import to_market_time

app = typer.Typer(help="CLI for codex-trader.")


@app.command("doctor")
def doctor() -> None:
    """Validate local configuration and show the active trading mode."""
    config = load_config()
    typer.echo(f"paper={config.alpaca.paper} base_url={config.alpaca.base_url}")
    typer.echo(f"market_timezone={config.market_timezone}")
    typer.echo(f"database={config.storage.database_path}")


@app.command("init-db")
def init_db() -> None:
    """Initialize the local SQLite database."""
    config = load_config()
    initialize_database(config.storage.database_path)
    typer.echo(f"Initialized database at {config.storage.database_path}")


@app.command("alpaca-check")
def alpaca_check() -> None:
    """Validate paper account access against Alpaca."""
    config = load_config()
    overview = AlpacaGateway(config).account_overview()
    for key, value in overview.items():
        typer.echo(f"{key}={value}")


@app.command("seed-underlying")
def seed_underlying(symbol: str = "SPY", lookback_days: int = 5) -> None:
    """Seed recent minute bars for one underlying."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = IngestionService(AlpacaGateway(config), repository)
    inserted = service.seed_underlying_bars(symbol=symbol, lookback_days=lookback_days)
    typer.echo(f"Seeded {inserted} bars for {symbol}")


@app.command("seed-option-chain")
def seed_option_chain(
    underlying: str = "SPY",
    expiration: str | None = None,
) -> None:
    """Seed a same-day option chain snapshot."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = IngestionService(AlpacaGateway(config), repository)
    if expiration:
        target_expiration = date.fromisoformat(expiration)
    else:
        target_expiration = datetime.now(tz=UTC).date()
    inserted = service.seed_option_chain(underlying=underlying, expiration=target_expiration)
    typer.echo(f"Seeded {inserted} option snapshots for {underlying} {target_expiration}")


@app.command("seed-session")
def seed_session(
    underlying: str = "SPY",
    session_date: str = "2026-03-18",
    strike_distance: int = 5,
) -> None:
    """Seed one ET session of underlying and nearby 0DTE option bars."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = IngestionService(AlpacaGateway(config), repository)
    result = service.seed_session_dataset(
        underlying=underlying,
        session_date=date.fromisoformat(session_date),
        strike_distance=strike_distance,
    )
    typer.echo(
        f"session={result.session_date} underlying={result.underlying} "
        f"underlying_bars={result.underlying_bars} "
        f"option_contracts={result.option_contracts} option_bars={result.option_bars}"
    )


@app.command("seed-range")
def seed_range(
    underlying: str = "SPY",
    start_date: str = "2026-03-02",
    end_date: str = "2026-03-18",
    strike_distance: int = 3,
) -> None:
    """Seed all weekdays in a date range for one underlying."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = IngestionService(AlpacaGateway(config), repository)
    result = service.seed_date_range(
        underlying=underlying,
        start_date=date.fromisoformat(start_date),
        end_date=date.fromisoformat(end_date),
        strike_distance=strike_distance,
    )
    typer.echo(
        f"underlying={underlying} sessions={len(result.sessions)} "
        f"underlying_bars={result.underlying_bars} option_contracts={result.option_contracts} "
        f"option_bars={result.option_bars}"
    )


@app.command("seed-multi-range")
def seed_multi_range(
    underlyings: str = "SPY,QQQ,IWM",
    start_date: str = "2026-03-02",
    end_date: str = "2026-03-18",
    strike_distance: int = 3,
) -> None:
    """Seed all weekdays in a date range for multiple underlyings."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = IngestionService(AlpacaGateway(config), repository)
    for underlying_symbol in _parse_underlyings(underlyings):
        result = service.seed_date_range(
            underlying=underlying_symbol,
            start_date=date.fromisoformat(start_date),
            end_date=date.fromisoformat(end_date),
            strike_distance=strike_distance,
        )
        typer.echo(
            f"underlying={underlying_symbol} sessions={len(result.sessions)} "
            f"underlying_bars={result.underlying_bars} "
            f"option_contracts={result.option_contracts} option_bars={result.option_bars}"
        )


@app.command("sample-plan")
def sample_plan(symbol: str = "SPY") -> None:
    """Build a sample plan from generated candles."""
    config = load_config()
    repository = TradingRepository(config.storage.database_path)
    service = PlanningService(repository)
    plan = service.build_and_store(symbol=symbol, candles=_sample_candles(symbol))
    typer.echo(f"{plan.symbol} {plan.market_date}")
    typer.echo(plan.context_notes)
    for bias, scenario in plan.scenarios.items():
        typer.echo(
            f"{bias}: entry={scenario.entry_level:.2f} stop={scenario.stop_level:.2f} "
            f"targets={scenario.exit_levels}"
        )


@app.command("sample-replay")
def sample_replay(symbol: str = "SPY") -> None:
    """Run a sample replay with generated quotes."""
    config = load_config()
    service = ReplayService(config.risk)
    result = service.run_position_replay(
        contract=OptionContract(
            symbol=f"{symbol}260318C00560000",
            underlying=symbol,
            expiration="2026-03-18",
            strike=560.0,
            right=OptionRight.CALL,
        ),
        entry_price=1.2,
        quantity=3,
        stop_price=0.8,
        quotes=_sample_quotes(symbol),
    )
    typer.echo(render_replay_summary(result))


@app.command("backtest-session")
def backtest_session(
    underlying: str = "SPY",
    session_date: str = "2026-03-18",
) -> None:
    """Run a real-data session replay for one ET trading day."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = RealDataBacktestService(
        gateway=AlpacaGateway(config),
        repository=repository,
        risk=config.risk,
    )
    result = service.run_session(
        underlying=underlying,
        session_date=date.fromisoformat(session_date),
    )
    typer.echo(
        f"session={result.session_date} bias={result.bias} contract={result.contract_symbol} "
        f"entry_time_et={to_market_time(result.entry_time_utc).isoformat()} "
        f"exit_time_et={to_market_time(result.exit_time_utc).isoformat()} "
        f"entry_price={result.entry_price:.2f}"
    )
    typer.echo(result.reason)
    typer.echo(render_replay_summary(result.replay))


@app.command("backtest-stored-session")
def backtest_stored_session(
    underlying: str = "SPY",
    session_date: str = "2026-03-18",
) -> None:
    """Run a stored-data replay for one ET trading day."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = StoredDataBacktestService(
        repository=repository,
        risk=config.risk,
    )
    result = service.run_session(
        underlying=underlying,
        session_date=date.fromisoformat(session_date),
    )
    typer.echo(
        f"session={result.session_date} bias={result.bias} contract={result.contract_symbol} "
        f"entry_time_et={to_market_time(result.entry_time_utc).isoformat()} "
        f"exit_time_et={to_market_time(result.exit_time_utc).isoformat()} "
        f"entry_price={result.entry_price:.2f}"
    )
    typer.echo(result.reason)
    typer.echo(render_replay_summary(result.replay))


@app.command("backtest-stored-day")
def backtest_stored_day(
    underlying: str = "SPY",
    session_date: str = "2026-03-18",
    min_volume_ratio: float = 1.2,
    stop_loss_pct: float = 0.2,
    target_option_premium: float = 1.75,
) -> None:
    """Run the multi-trade stored-data replay for one ET trading day."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = StoredDataBacktestService(
        repository=repository,
        risk=config.risk,
        strategy_config=StrategyConfig(min_volume_ratio=min_volume_ratio),
        backtest_config=BacktestConfig(
            stop_loss_pct=stop_loss_pct,
            target_option_premium=target_option_premium,
        ),
    )
    result = service.run_multi_trade_session(
        underlying=underlying,
        session_date=date.fromisoformat(session_date),
    )
    typer.echo(render_daily_backtest_summary(result))
    for trade in result.trades:
        typer.echo(
            f"{trade.bias} contract={trade.contract_symbol} "
            f"entry_time_et={to_market_time(trade.entry_time_utc).isoformat()} "
            f"exit_time_et={to_market_time(trade.exit_time_utc).isoformat()} "
            f"entry_price={trade.entry_price:.2f} pnl={trade.replay.realized_pnl:.2f}"
        )


@app.command("backtest-range")
def backtest_range(
    underlyings: str = "SPY,QQQ,IWM",
    start_date: str = "2026-03-02",
    end_date: str = "2026-03-18",
    min_volume_ratio: float = 1.2,
    stop_loss_pct: float = 0.2,
    target_option_premium: float = 1.75,
) -> None:
    """Run stored-data multi-trade backtests across a date range."""
    config = load_config()
    gateway = AlpacaGateway(config)
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = StoredDataBacktestService(
        repository=repository,
        risk=config.risk,
        strategy_config=StrategyConfig(min_volume_ratio=min_volume_ratio),
        backtest_config=BacktestConfig(
            stop_loss_pct=stop_loss_pct,
            target_option_premium=target_option_premium,
        ),
    )
    results: list[DailyBacktestResult] = []
    for session_day in gateway.list_trading_days(
        start_date=date.fromisoformat(start_date),
        end_date=date.fromisoformat(end_date),
    ):
        day_results: list[DailyBacktestResult] = []
        for underlying_symbol in _parse_underlyings(underlyings):
            try:
                result = service.run_multi_trade_session(
                    underlying=underlying_symbol,
                    session_date=session_day,
                )
            except ValueError as exc:
                if _is_missing_session_error(exc):
                    continue
                raise
            day_results.append(result)
            typer.echo(render_daily_backtest_summary(result))

        if not day_results:
            continue
        results.extend(day_results)
        best_result = max(day_results, key=lambda item: item.realized_pnl)
        typer.echo(
            f"best_of_day session={session_day} symbol={best_result.symbol} "
            f"realized_pnl={best_result.realized_pnl:.2f}"
        )

    typer.echo(render_range_backtest_summary(results))


@app.command("backtest-ranked-range")
def backtest_ranked_range(
    underlyings: str = "SPY,QQQ,IWM",
    start_date: str = "2026-03-02",
    end_date: str = "2026-03-18",
) -> None:
    """Run the tuned one-trade-per-day selector across a date range."""
    config = load_config()
    gateway = AlpacaGateway(config)
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = StoredPortfolioBacktestService(
        repository=repository,
        risk=config.risk,
    )
    results = []
    symbols = tuple(_parse_underlyings(underlyings))
    for session_day in gateway.list_trading_days(
        start_date=date.fromisoformat(start_date),
        end_date=date.fromisoformat(end_date),
    ):
        try:
            results.append(service.run_session(underlyings=symbols, session_date=session_day))
        except ValueError as exc:
            if _is_missing_session_error(exc):
                continue
            raise
    for result in results:
        typer.echo(render_portfolio_run_summary(result))
        typer.echo(
            f"entry_time_et={to_market_time(result.entry_time_utc).isoformat()} "
            f"entry_price={result.entry_price:.2f} reason={result.reason}"
        )

    typer.echo(render_portfolio_range_summary(results))


def _sample_candles(symbol: str) -> list[Candle]:
    start = datetime(2026, 3, 18, 13, 30, tzinfo=UTC)
    candles: list[Candle] = []
    price = 560.0
    for index in range(220):
        timestamp = start + timedelta(minutes=index)
        close = price + (index * 0.02)
        candles.append(
            Candle(
                symbol=symbol,
                timestamp=timestamp,
                open=close - 0.08,
                high=close + 0.15,
                low=close - 0.12,
                close=close,
                volume=1000 + (index * 5),
            )
        )
    return candles


def _sample_quotes(symbol: str) -> list[OptionQuote]:
    start = datetime(2026, 3, 18, 14, 35, tzinfo=UTC)
    prices = [1.20, 1.28, 1.42, 1.55, 1.78, 1.95, 1.62, 1.25]
    quotes: list[OptionQuote] = []
    for index, mid in enumerate(prices):
        quotes.append(
            OptionQuote(
                symbol=f"{symbol}260318C00560000",
                timestamp=start + timedelta(minutes=index),
                bid_price=round(mid - 0.03, 2),
                ask_price=round(mid + 0.03, 2),
                bid_size=10,
                ask_size=12,
            )
        )
    return quotes


def _parse_underlyings(value: str) -> list[str]:
    symbols = [item.strip().upper() for item in value.split(",") if item.strip()]
    return symbols or ["SPY"]


def _is_missing_session_error(error: ValueError) -> bool:
    message = str(error)
    return (
        "No underlying bars returned" in message or "No stored replay candidates found" in message
    )
