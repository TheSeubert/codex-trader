"""CLI entrypoints for codex-trader."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import typer

from codex_trader.adapters.alpaca.client import AlpacaGateway
from codex_trader.config.settings import load_config
from codex_trader.domain.models import Candle, OptionContract, OptionQuote, OptionRight
from codex_trader.reporting.summary import render_replay_summary
from codex_trader.services.backtest import RealDataBacktestService, StoredDataBacktestService
from codex_trader.services.ingestion import IngestionService
from codex_trader.services.planning import PlanningService
from codex_trader.services.replay import ReplayService
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository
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
        f"entry_price={result.entry_price:.2f}"
    )
    typer.echo(result.reason)
    typer.echo(render_replay_summary(result.replay))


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
